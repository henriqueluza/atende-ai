"""As regras da cobrança e a notificação de pagamento (ADR 0012, itens 2, 5 e 6).

Os testes com a fixture `agenda` rodam duas vezes: em memória e no Postgres de verdade.
"""

import dataclasses
import json
import logging
import types
import uuid
from datetime import datetime, timedelta

import httpx
import pytest
from mcp_server.agenda import Agenda, ErroDaAgenda, Limites, Notificado, SituacaoDaCobranca
from mcp_server.catalogo import Catalogo
from mcp_server.cobranca import (
    CABECALHO_ASSINATURA,
    CABECALHO_CARIMBO,
    GRATUITO,
    JA_PASSOU,
    ROTA_DA_NOTIFICACAO,
    SEM_COBRANCA,
    SEM_COBRANCA_AUTOMATICA,
    TAMANHO_MAXIMO_DA_NOTIFICACAO,
    Cobrancas,
    PagamentoFalso,
    assinar,
)
from mcp_server.main import criar_app
from mcp_server.simular_pagamento import main as simular_pagamento
from starlette.testclient import TestClient

from .conftest import FUSO

CLIENTE_A = str(uuid.uuid4())
CLIENTE_B = str(uuid.uuid4())
AMANHA_10H = datetime(2027, 3, 3, 10, 0)


def _marcar(agenda: Agenda, cliente: str = CLIENTE_A, servico: str = "Escova", hora: int = 10):
    return agenda.agendar(cliente, servico, AMANHA_10H.replace(hour=hora))


def _com_precos(agenda: Agenda, **precos: int) -> Agenda:
    """A mesma agenda (mesmo armazém e relógio), com o catálogo trocado: preço novo por nome, ou
    -1 para tirar o serviço do catálogo."""
    servicos = tuple(
        dataclasses.replace(s, preco_centavos=precos.get(s.nome, s.preco_centavos))
        for s in agenda.catalogo.servicos
        if precos.get(s.nome) != -1
    )
    catalogo = Catalogo(servicos, agenda.catalogo.funcionamento)
    return Agenda(catalogo, agenda.provedor, FUSO, Limites(), agenda.agora)


def _cobrancas(agenda: Agenda, segredo: str, **opcoes) -> Cobrancas:
    return Cobrancas(agenda, agenda.provedor, PagamentoFalso(), segredo, **opcoes)


# --- gerar_cobranca --------------------------------------------------------------------------


def test_gera_a_cobranca_pendente_com_o_preco_do_catalogo(agenda, cobrancas):
    marcado = _marcar(agenda)

    resultado = cobrancas.gerar(CLIENTE_A, marcado.id)

    cobranca = resultado.cobranca
    assert resultado.nova is True
    assert cobranca.agendamento == marcado.id
    assert cobranca.cliente == CLIENTE_A
    assert (cobranca.servico, cobranca.valor_centavos) == ("Escova", 5000)
    assert cobranca.situacao is SituacaoDaCobranca.PENDENTE
    assert uuid.UUID(cobranca.id).version == 4


def test_o_pix_falso_e_obviamente_falso_e_sai_do_id_da_cobranca(agenda, cobrancas):
    cobranca = cobrancas.gerar(CLIENTE_A, _marcar(agenda).id).cobranca

    assert cobranca.pix_copia_e_cola == f"PIX-DE-TESTE-NAO-PAGAVEL-{cobranca.id}"
    # Um BR Code de verdade começa com "000201": este nenhum banco aceita.
    assert not cobranca.pix_copia_e_cola.startswith("000201")


def test_pedir_de_novo_devolve_a_mesma_cobranca(agenda, cobrancas):
    marcado = _marcar(agenda)
    primeira = cobrancas.gerar(CLIENTE_A, marcado.id)

    segunda = cobrancas.gerar(CLIENTE_A, marcado.id.upper())  # o id em outra forma, o mesmo

    assert segunda.nova is False
    assert segunda.cobranca == primeira.cobranca
    assert len(cobrancas.do_cliente(CLIENTE_A)) == 1


def test_cliente_b_nao_gera_nem_ve_a_cobranca_do_cliente_a(agenda, cobrancas):
    marcado = _marcar(agenda)
    cobrancas.gerar(CLIENTE_A, marcado.id)

    with pytest.raises(ErroDaAgenda) as erro:
        cobrancas.gerar(CLIENTE_B, marcado.id)

    assert str(erro.value) == SEM_COBRANCA
    assert cobrancas.do_cliente(CLIENTE_B) == []
    assert len(cobrancas.do_cliente(CLIENTE_A)) == 1


@pytest.mark.parametrize("agendamento", [str(uuid.uuid4()), "nao-e-um-uuid", "0" * 36])
def test_agendamento_inexistente_tem_a_mesma_resposta(agenda, cobrancas, agendamento):
    with pytest.raises(ErroDaAgenda, match=f"^{SEM_COBRANCA}$"):
        cobrancas.gerar(CLIENTE_A, agendamento)


def test_agendamento_cancelado_nao_gera_cobranca(agenda, cobrancas):
    marcado = _marcar(agenda)
    agenda.cancelar(CLIENTE_A, marcado.id)

    with pytest.raises(ErroDaAgenda, match=f"^{SEM_COBRANCA}$"):
        cobrancas.gerar(CLIENTE_A, marcado.id)
    assert cobrancas.do_cliente(CLIENTE_A) == []


def test_horario_que_ja_passou_nao_gera_cobranca_nova(agenda, cobrancas, relogio):
    marcado = _marcar(agenda)
    relogio.agora = datetime(2027, 3, 3, 10, 0, tzinfo=FUSO)

    with pytest.raises(ErroDaAgenda, match=f"^{JA_PASSOU}$"):
        cobrancas.gerar(CLIENTE_A, marcado.id)


def test_cobranca_que_ja_existe_continua_valendo_depois_do_horario(agenda, cobrancas, relogio):
    marcado = _marcar(agenda)
    primeira = cobrancas.gerar(CLIENTE_A, marcado.id).cobranca
    relogio.agora = datetime(2027, 3, 3, 12, 0, tzinfo=FUSO)

    assert cobrancas.gerar(CLIENTE_A, marcado.id).cobranca == primeira


def test_servico_gratuito_nao_gera_cobranca(agenda, cobrancas):
    marcado = _marcar(agenda, servico="Avaliação de coloração e química")

    with pytest.raises(ErroDaAgenda, match=f"^{GRATUITO}$"):
        cobrancas.gerar(CLIENTE_A, marcado.id)
    assert cobrancas.do_cliente(CLIENTE_A) == []


def test_acima_do_teto_recusa_com_frase_generica_e_log_sem_dado_pessoal(
    agenda, segredo_do_pagamento, caplog
):
    cobrancas = _cobrancas(agenda, segredo_do_pagamento, maxima_centavos=4999)
    marcado = _marcar(agenda)

    with caplog.at_level(logging.WARNING, logger="mcp_server"):
        with pytest.raises(ErroDaAgenda, match=f"^{SEM_COBRANCA_AUTOMATICA}$"):
            cobrancas.gerar(CLIENTE_A, marcado.id)

    assert cobrancas.do_cliente(CLIENTE_A) == []
    assert "'Escova' custa 5000 centavos, acima de COBRANCA_MAXIMA (4999)" in caplog.text
    assert CLIENTE_A not in caplog.text
    assert marcado.id not in caplog.text


def test_no_teto_exato_a_cobranca_sai(agenda, segredo_do_pagamento):
    cobrancas = _cobrancas(agenda, segredo_do_pagamento, maxima_centavos=5000)

    assert cobrancas.gerar(CLIENTE_A, _marcar(agenda).id).cobranca.valor_centavos == 5000


def test_preco_mudado_no_catalogo_nao_muda_a_cobranca_ja_gerada(agenda, segredo_do_pagamento):
    marcado = _marcar(agenda)
    antes = _cobrancas(agenda, segredo_do_pagamento).gerar(CLIENTE_A, marcado.id).cobranca

    depois = _cobrancas(_com_precos(agenda, Escova=9900), segredo_do_pagamento)

    assert depois.gerar(CLIENTE_A, marcado.id).cobranca == antes
    assert [c.valor_centavos for c in depois.do_cliente(CLIENTE_A)] == [5000]
    # Um agendamento novo do mesmo serviço já sai com o preço novo.
    novo = depois.gerar(CLIENTE_A, _marcar(agenda, hora=14).id).cobranca
    assert novo.valor_centavos == 9900


def test_servico_que_saiu_do_catalogo_nao_gera_cobranca(agenda, segredo_do_pagamento):
    marcado = _marcar(agenda)
    sem_escova = _cobrancas(_com_precos(agenda, Escova=-1), segredo_do_pagamento)

    with pytest.raises(ErroDaAgenda, match=f"^{SEM_COBRANCA_AUTOMATICA}$"):
        sem_escova.gerar(CLIENTE_A, marcado.id)


def test_cancelar_o_agendamento_cancela_a_cobranca_pendente(agenda, cobrancas):
    marcado = _marcar(agenda)
    cobrancas.gerar(CLIENTE_A, marcado.id)

    agenda.cancelar(CLIENTE_A, marcado.id)

    [cobranca] = cobrancas.do_cliente(CLIENTE_A)
    assert cobranca.situacao is SituacaoDaCobranca.CANCELADA


def test_cancelar_o_agendamento_nao_desfaz_a_cobranca_paga(agenda, cobrancas):
    marcado = _marcar(agenda)
    cobranca = cobrancas.gerar(CLIENTE_A, marcado.id).cobranca
    cobrancas.armazem.registrar_pagamento(cobranca.id, None, agenda.agora())

    agenda.cancelar(CLIENTE_A, marcado.id)

    [depois] = cobrancas.do_cliente(CLIENTE_A)
    assert depois.situacao is SituacaoDaCobranca.PAGA


def test_cobranca_paga_volta_como_paga(agenda, cobrancas):
    marcado = _marcar(agenda)
    cobranca = cobrancas.gerar(CLIENTE_A, marcado.id).cobranca
    cobrancas.armazem.registrar_pagamento(cobranca.id, 5000, agenda.agora())

    resultado = cobrancas.gerar(CLIENTE_A, marcado.id)

    assert resultado.nova is False
    assert (resultado.cobranca.id, resultado.cobranca.situacao) == (
        cobranca.id,
        SituacaoDaCobranca.PAGA,
    )


def test_consulta_traz_as_do_cliente_da_mais_recente_para_a_mais_antiga(agenda, cobrancas, relogio):
    primeira = cobrancas.gerar(CLIENTE_A, _marcar(agenda, hora=10).id).cobranca
    relogio.agora += timedelta(minutes=1)
    segunda = cobrancas.gerar(CLIENTE_A, _marcar(agenda, hora=14).id).cobranca
    cobrancas.gerar(CLIENTE_B, _marcar(agenda, CLIENTE_B, hora=16).id)

    assert [c.id for c in cobrancas.do_cliente(CLIENTE_A)] == [segunda.id, primeira.id]


def test_registrar_pagamento_confere_existencia_valor_e_repeticao(agenda, cobrancas):
    cobranca = cobrancas.gerar(CLIENTE_A, _marcar(agenda).id).cobranca
    pagar = cobrancas.armazem.registrar_pagamento
    agora = agenda.agora()

    assert pagar(str(uuid.uuid4()), None, agora) is Notificado.NAO_ENCONTRADA
    assert pagar(cobranca.id, 4999, agora) is Notificado.VALOR_DIVERGENTE
    assert cobrancas.do_cliente(CLIENTE_A)[0].situacao is SituacaoDaCobranca.PENDENTE
    assert pagar(cobranca.id, 5000, agora) is Notificado.PAGA_AGORA
    assert pagar(cobranca.id, 5000, agora) is Notificado.JA_PAGA
    assert pagar(cobranca.id, None, agora) is Notificado.JA_PAGA


def test_pagamento_que_chega_depois_do_cancelamento_fica_registrado(agenda, cobrancas):
    """O dinheiro entrou: a cobrança aparece como paga para a equipe devolver (não há estorno
    automático)."""
    marcado = _marcar(agenda)
    cobranca = cobrancas.gerar(CLIENTE_A, marcado.id).cobranca
    agenda.cancelar(CLIENTE_A, marcado.id)

    resultado = cobrancas.armazem.registrar_pagamento(cobranca.id, None, agenda.agora())

    assert resultado is Notificado.PAGA_AGORA
    assert cobrancas.do_cliente(CLIENTE_A)[0].situacao is SituacaoDaCobranca.PAGA


# --- POST /pagamentos/notificacao ------------------------------------------------------------


def _sem_nucleo() -> httpx.AsyncClient:
    def nucleo(_: httpx.Request) -> httpx.Response:
        raise AssertionError("a cobrança não consulta o núcleo")

    return httpx.AsyncClient(transport=httpx.MockTransport(nucleo), base_url="http://nucleo")


@pytest.fixture
def servidor(agenda, cobrancas):
    app = criar_app(core_api=_sem_nucleo(), agenda=agenda, cobrancas=cobrancas)
    with TestClient(app, base_url="http://localhost") as cliente:
        yield cliente


@pytest.fixture
def pendente(agenda, cobrancas):
    return cobrancas.gerar(CLIENTE_A, _marcar(agenda).id).cobranca


class Provedor:
    """Quem manda a notificação, assinada como o provedor assina."""

    def __init__(self, servidor: TestClient, segredo: str, agora: float) -> None:
        self.servidor = servidor
        self.segredo = segredo.encode()
        self.agora = agora

    def corpo(self, cobranca: str, **extra) -> bytes:
        return json.dumps({"cobranca": cobranca, "situacao": "paga", **extra}).encode()

    def enviar(self, corpo: bytes, carimbo: str | None = None, segredo: bytes | None = None, **c):
        carimbo = str(int(self.agora)) if carimbo is None else carimbo
        assinatura = assinar(segredo or self.segredo, carimbo, corpo)
        cabecalhos = {CABECALHO_CARIMBO: carimbo, CABECALHO_ASSINATURA: assinatura} | c
        return self.servidor.post(ROTA_DA_NOTIFICACAO, content=corpo, headers=cabecalhos)


@pytest.fixture
def provedor_de_pagamento(servidor, segredo_do_pagamento, agenda):
    return Provedor(servidor, segredo_do_pagamento, agenda.agora().timestamp())


def _situacao(cobrancas: Cobrancas) -> SituacaoDaCobranca:
    [cobranca] = cobrancas.do_cliente(CLIENTE_A)
    return cobranca.situacao


def test_notificacao_assinada_marca_a_cobranca_como_paga(
    provedor_de_pagamento, pendente, cobrancas, caplog
):
    with caplog.at_level(logging.INFO, logger="mcp_server"):
        resposta = provedor_de_pagamento.enviar(
            provedor_de_pagamento.corpo(pendente.id, valor_centavos=5000)
        )

    assert (resposta.status_code, resposta.json()) == (200, {"status": "ok"})
    assert _situacao(cobrancas) is SituacaoDaCobranca.PAGA
    assert f"Pagamento da cobrança {pendente.id}: paga_agora." in caplog.text


def test_notificacao_repetida_responde_ok_e_nao_muda_nada(
    provedor_de_pagamento, pendente, cobrancas
):
    corpo = provedor_de_pagamento.corpo(pendente.id)
    provedor_de_pagamento.enviar(corpo)
    paga = cobrancas.do_cliente(CLIENTE_A)

    resposta = provedor_de_pagamento.enviar(corpo)

    assert (resposta.status_code, resposta.json()) == (200, {"status": "ok"})
    assert cobrancas.do_cliente(CLIENTE_A) == paga


def _cabecalhos_assinados(provedor: Provedor, corpo: bytes) -> dict[str, str]:
    carimbo = str(int(provedor.agora))
    return {
        CABECALHO_CARIMBO: carimbo,
        CABECALHO_ASSINATURA: assinar(provedor.segredo, carimbo, corpo),
    }


@pytest.mark.parametrize(
    "estrago",
    [
        "sem_cabecalhos",
        "sem_assinatura",
        "sem_carimbo",
        "assinatura_errada",
        "outro_segredo",
        "token_do_atendente_no_lugar",
        "corpo_mexido",
        "carimbo_trocado",
        "carimbo_antigo",
        "carimbo_no_futuro",
        "carimbo_nao_numerico",
        "assinatura_sem_prefixo",
    ],
)
def test_notificacao_sem_assinatura_valida_e_recusada_sem_detalhe(
    provedor_de_pagamento, pendente, cobrancas, servidor, estrago, como_atendente, caplog
):
    provedor = provedor_de_pagamento
    corpo = provedor.corpo(pendente.id)
    agora = int(provedor.agora)
    cabecalhos = _cabecalhos_assinados(provedor, corpo)
    match estrago:
        case "sem_cabecalhos":
            cabecalhos = {}
        case "sem_assinatura":
            del cabecalhos[CABECALHO_ASSINATURA]
        case "sem_carimbo":
            del cabecalhos[CABECALHO_CARIMBO]
        case "assinatura_errada":
            cabecalhos[CABECALHO_ASSINATURA] = "sha256=" + "0" * 64
        case "outro_segredo":
            outro = b"x" * 32
            cabecalhos[CABECALHO_ASSINATURA] = assinar(outro, str(agora), corpo)
        case "token_do_atendente_no_lugar":
            cabecalhos = como_atendente
        case "corpo_mexido":
            corpo = provedor.corpo(pendente.id, valor_centavos=1)
        case "carimbo_trocado":
            cabecalhos[CABECALHO_CARIMBO] = str(agora - 1)
        case "carimbo_antigo":
            velho = str(agora - 301)
            cabecalhos = {
                CABECALHO_CARIMBO: velho,
                CABECALHO_ASSINATURA: assinar(provedor.segredo, velho, corpo),
            }
        case "carimbo_no_futuro":
            futuro = str(agora + 301)
            cabecalhos = {
                CABECALHO_CARIMBO: futuro,
                CABECALHO_ASSINATURA: assinar(provedor.segredo, futuro, corpo),
            }
        case "carimbo_nao_numerico":
            texto = f"{agora}.0"
            cabecalhos = {
                CABECALHO_CARIMBO: texto,
                CABECALHO_ASSINATURA: assinar(provedor.segredo, texto, corpo),
            }
        case "assinatura_sem_prefixo":
            cabecalhos[CABECALHO_ASSINATURA] = cabecalhos[CABECALHO_ASSINATURA].removeprefix(
                "sha256="
            )

    with caplog.at_level(logging.INFO, logger="mcp_server"):
        resposta = servidor.post(ROTA_DA_NOTIFICACAO, content=corpo, headers=cabecalhos)

    assert (resposta.status_code, resposta.json()) == (401, {"detail": "Não autorizado."})
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE
    assert "assinatura ou carimbo inválido" in caplog.text
    assert pendente.id not in caplog.text  # nem o id: o corpo não foi aceito


def test_carimbo_dentro_dos_cinco_minutos_vale(provedor_de_pagamento, pendente, cobrancas):
    corpo = provedor_de_pagamento.corpo(pendente.id)

    resposta = provedor_de_pagamento.enviar(
        corpo, carimbo=str(int(provedor_de_pagamento.agora) - 299)
    )

    assert resposta.status_code == 200
    assert _situacao(cobrancas) is SituacaoDaCobranca.PAGA


def test_corpo_grande_e_recusado_antes_de_ler_tudo(provedor_de_pagamento, pendente, cobrancas):
    corpo = provedor_de_pagamento.corpo(pendente.id, sobra="x" * TAMANHO_MAXIMO_DA_NOTIFICACAO)

    resposta = provedor_de_pagamento.enviar(corpo)

    assert (resposta.status_code, resposta.json()) == (413, {"detail": "Notificação recusada."})
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE


# --- Direto pelo ASGI: o que o TestClient esconde (ele lê o corpo inteiro antes de chamar) ---


def _escopo(caminho: str, cabecalhos: list[tuple[bytes, bytes]], metodo: str = "POST") -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": metodo,
        "scheme": "http",
        "path": caminho,
        "raw_path": caminho.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"localhost"), *cabecalhos],
        "client": ("127.0.0.1", 50000),
        "server": ("localhost", 80),
    }


async def _pelo_asgi(app, escopo: dict, recebidos) -> tuple[int | None, bytes]:
    """Chama o app com um `receive` próprio. Devolve o status e o corpo que ele mandou."""
    enviados: list[dict] = []
    partes = iter(recebidos)

    async def receive():
        return next(partes)

    async def send(mensagem):
        enviados.append(mensagem)

    await app(escopo, receive, send)
    status = next((m["status"] for m in enviados if m["type"] == "http.response.start"), None)
    corpo = b"".join(m.get("body", b"") for m in enviados if m["type"] == "http.response.body")
    return status, corpo


@pytest.fixture
def app_com_cobrancas(agenda, cobrancas):
    return criar_app(core_api=_sem_nucleo(), agenda=agenda, cobrancas=cobrancas)


@pytest.mark.anyio
async def test_conexao_fechada_no_meio_do_corpo_vira_uma_linha_de_aviso(
    app_com_cobrancas, pendente, cobrancas, caplog
):
    escopo = _escopo(ROTA_DA_NOTIFICACAO, [(b"content-length", b"100")])
    recebidos = [
        {"type": "http.request", "body": b"abc", "more_body": True},
        {"type": "http.disconnect"},
    ]

    with caplog.at_level(logging.DEBUG):
        status, _ = await _pelo_asgi(app_com_cobrancas, escopo, recebidos)

    assert status == 400
    avisos = [r for r in caplog.records if r.name == "mcp_server"]
    assert [r.getMessage() for r in avisos] == [
        "Notificação de pagamento interrompida: conexão fechada no meio do corpo."
    ]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE


@pytest.mark.anyio
async def test_corpo_sem_tamanho_declarado_para_de_ser_lido_assim_que_passa_do_limite(
    app_com_cobrancas, pendente, cobrancas
):
    """Um remetente que nunca termina: a leitura para no primeiro pedaço que passa do limite."""
    pedaco = 1024
    lidos = 0

    def sem_fim():
        nonlocal lidos
        while True:
            lidos += 1
            # Só para o teste não ficar preso se a leitura não parar: falha em vez de travar.
            assert lidos <= 50, "continuou lendo depois de passar do limite"
            yield {"type": "http.request", "body": b"x" * pedaco, "more_body": True}

    escopo = _escopo(ROTA_DA_NOTIFICACAO, [])
    status, corpo = await _pelo_asgi(app_com_cobrancas, escopo, sem_fim())

    assert (status, json.loads(corpo)) == (413, {"detail": "Notificação recusada."})
    assert lidos == TAMANHO_MAXIMO_DA_NOTIFICACAO // pedaco + 1
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE


@pytest.mark.anyio
@pytest.mark.parametrize("declarado", [b"5000", b"-1", b"abc", "\u00b9\u00b2".encode("latin-1")])
async def test_tamanho_declarado_grande_ou_invalido_nem_comeca_a_ler(
    app_com_cobrancas, pendente, declarado
):
    def nada():
        raise AssertionError("não devia ler o corpo")
        yield

    escopo = _escopo(ROTA_DA_NOTIFICACAO, [(b"content-length", declarado)])
    status, _ = await _pelo_asgi(app_com_cobrancas, escopo, nada())

    assert status == 413


@pytest.mark.anyio
@pytest.mark.parametrize(
    "caminho",
    [
        ROTA_DA_NOTIFICACAO + "/",
        "/" + ROTA_DA_NOTIFICACAO,
        ROTA_DA_NOTIFICACAO.upper(),
        "/Pagamentos/Notificacao",
        "/pagamentos//notificacao",
        ROTA_DA_NOTIFICACAO + ";a=b",
        "/../mcp",
        "/mcp/.." + ROTA_DA_NOTIFICACAO,
        ROTA_DA_NOTIFICACAO + "/../../mcp",
    ],
)
async def test_variantes_do_caminho_isento_continuam_pedindo_o_token(
    app_com_cobrancas, provedor_de_pagamento, pendente, cobrancas, caminho
):
    """Só o caminho exato dispensa o token, mesmo com a notificação assinada certinha."""
    corpo = provedor_de_pagamento.corpo(pendente.id)
    assinados = _cabecalhos_assinados(provedor_de_pagamento, corpo)
    cabecalhos = [(k.lower().encode(), v.encode()) for k, v in assinados.items()]
    escopo = _escopo(caminho, [*cabecalhos, (b"content-length", str(len(corpo)).encode())])

    status, resposta = await _pelo_asgi(
        app_com_cobrancas, escopo, [{"type": "http.request", "body": corpo}]
    )

    assert (status, json.loads(resposta)) == (401, {"detail": "Token ausente ou inválido."})
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE


@pytest.mark.anyio
async def test_carimbo_com_digitos_que_nao_sao_ascii_e_recusado_pela_rota(
    app_com_cobrancas, provedor_de_pagamento, pendente, cobrancas
):
    corpo = provedor_de_pagamento.corpo(pendente.id)
    carimbo = "\u00b9\u00b2\u00b3"  # ¹²³: isdigit() diz que sim
    assinatura = assinar(provedor_de_pagamento.segredo, carimbo, corpo)
    escopo = _escopo(
        ROTA_DA_NOTIFICACAO,
        [
            (CABECALHO_CARIMBO.lower().encode(), carimbo.encode("latin-1")),
            (CABECALHO_ASSINATURA.lower().encode(), assinatura.encode()),
        ],
    )

    status, _ = await _pelo_asgi(
        app_com_cobrancas, escopo, [{"type": "http.request", "body": corpo}]
    )

    assert status == 401
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE


@pytest.mark.parametrize(
    ("carimbo", "vale"),
    [
        ("{agora}", True),
        ("00{agora}", True),  # 12 dígitos: o limite
        ("000{agora}", False),  # 13 dígitos, mesmo valendo o mesmo instante
        ("\u00b9\u00b2\u00b3", False),
        ("\u0661\u0662\u0663", False),  # dígitos arábicos
        ("+{agora}", False),
        (" {agora}", False),
        ("", False),
    ],
)
def test_formato_do_carimbo(cobrancas, provedor_de_pagamento, carimbo, vale):
    carimbo = carimbo.format(agora=int(provedor_de_pagamento.agora))
    corpo = b"{}"
    assinatura = assinar(provedor_de_pagamento.segredo, carimbo, corpo)

    assert cobrancas.assinatura_confere(carimbo, assinatura, corpo) is vale


def test_cobranca_cancelada_vira_paga_pela_notificacao(
    provedor_de_pagamento, agenda, pendente, cobrancas
):
    """O dinheiro entrou depois do cancelamento: fica registrado, para a equipe devolver."""
    agenda.cancelar(CLIENTE_A, pendente.agendamento)
    assert _situacao(cobrancas) is SituacaoDaCobranca.CANCELADA

    resposta = provedor_de_pagamento.enviar(provedor_de_pagamento.corpo(pendente.id))

    assert (resposta.status_code, resposta.json()) == (200, {"status": "ok"})
    assert _situacao(cobrancas) is SituacaoDaCobranca.PAGA


@pytest.mark.parametrize(
    "corpo",
    [
        b"nao e json",
        b"",
        b"[]",
        b'{"cobranca": "%s"}',
        b'{"cobranca": "%s", "situacao": "cancelada"}',
        b'{"cobranca": "%s", "situacao": "PAGA"}',
        b'{"cobranca": "%s", "situacao": "paga", "valor_centavos": "5000"}',
        b'{"cobranca": "%s", "situacao": "paga", "valor_centavos": 50.0}',
        b'{"cobranca": "%s", "situacao": "paga", "valor_centavos": 0}',
        b'{"cobranca": "%s", "situacao": "paga", "cliente": "outro"}',
        b'{"cobranca": "nao-e-uuid", "situacao": "paga"}',
        b'{"cobranca": 1, "situacao": "paga"}',
    ],
    ids=lambda c: c.decode()[:40],
)
def test_corpo_fora_do_esquema_e_recusado(provedor_de_pagamento, pendente, cobrancas, corpo):
    corpo = corpo.replace(b"%s", pendente.id.encode())

    resposta = provedor_de_pagamento.enviar(corpo)

    assert (resposta.status_code, resposta.json()) == (400, {"detail": "Notificação recusada."})
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE


def test_inexistente_e_valor_divergente_tem_a_mesma_resposta(
    provedor_de_pagamento, pendente, cobrancas, caplog
):
    inexistente = str(uuid.uuid4())
    with caplog.at_level(logging.INFO, logger="mcp_server"):
        nenhuma = provedor_de_pagamento.enviar(provedor_de_pagamento.corpo(inexistente))
        divergente = provedor_de_pagamento.enviar(
            provedor_de_pagamento.corpo(pendente.id, valor_centavos=4999)
        )

    assert nenhuma.status_code == divergente.status_code == 400
    assert nenhuma.content == divergente.content
    assert _situacao(cobrancas) is SituacaoDaCobranca.PENDENTE
    # No log, só o tipo e o id da cobrança.
    assert f"Notificação da cobrança {inexistente} recusada: nao_encontrada." in caplog.text
    assert f"Notificação da cobrança {pendente.id} recusada: valor_divergente." in caplog.text
    assert CLIENTE_A not in caplog.text


def test_falha_do_armazem_vira_resposta_generica(
    provedor_de_pagamento, pendente, cobrancas, monkeypatch, caplog
):
    def quebrado(*_):
        raise RuntimeError("detalhe interno que não pode sair")

    monkeypatch.setattr(cobrancas.armazem, "registrar_pagamento", quebrado)

    with caplog.at_level(logging.INFO, logger="mcp_server"):
        resposta = provedor_de_pagamento.enviar(provedor_de_pagamento.corpo(pendente.id))

    assert (resposta.status_code, resposta.json()) == (
        503,
        {"detail": "Tente novamente mais tarde."},
    )
    assert "detalhe interno" not in caplog.text
    assert f"cobrança {pendente.id}: RuntimeError" in caplog.text


def test_o_segredo_nunca_aparece_no_log(
    provedor_de_pagamento, pendente, segredo_do_pagamento, caplog
):
    with caplog.at_level(logging.DEBUG):
        provedor_de_pagamento.enviar(provedor_de_pagamento.corpo(pendente.id))
        provedor_de_pagamento.enviar(provedor_de_pagamento.corpo(pendente.id), carimbo="1")

    assert segredo_do_pagamento not in caplog.text


@pytest.mark.parametrize("metodo", ["GET", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_a_rota_so_aceita_post(servidor, metodo):
    assert servidor.request(metodo, ROTA_DA_NOTIFICACAO).status_code == 405


def test_o_token_do_atendente_continua_exigido_no_mcp(servidor, como_atendente):
    """Abrir a rota da notificação não abre o resto: /mcp continua pedindo o token."""
    pedido = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    aceita = {"accept": "application/json, text/event-stream"}

    sem_token = servidor.post("/mcp", json=pedido, headers=aceita)
    parecido = servidor.post(ROTA_DA_NOTIFICACAO + "/", json=pedido, headers=aceita)
    com_token = servidor.post("/mcp", json=pedido, headers=aceita | como_atendente)

    assert sem_token.status_code == 401
    assert parecido.status_code == 401  # só o caminho exato fica sem token
    assert com_token.status_code == 200
    assert servidor.get("/health").json() == {"status": "ok"}


def test_sem_cobrancas_a_rota_nem_existe(agenda, como_atendente):
    app = criar_app(core_api=_sem_nucleo(), agenda=agenda)
    with TestClient(app, base_url="http://localhost") as cliente:
        resposta = cliente.post(ROTA_DA_NOTIFICACAO, content=b"{}")

    # Nem chega à rota: sem cobranças, o caminho pede o token como qualquer outro.
    assert resposta.status_code == 401
    assert resposta.json() == {"detail": "Token ausente ou inválido."}


# --- python -m mcp_server.simular_pagamento --------------------------------------------------


def test_simular_pagamento_assina_com_o_segredo_e_nao_o_mostra(
    servidor, pendente, cobrancas, segredo_do_pagamento, monkeypatch, capsys
):
    monkeypatch.setenv("PAGAMENTO_SEGREDO", segredo_do_pagamento)
    # O relógio da notificação está parado em 2027: o simulador assina com o mesmo instante.
    instante = cobrancas.agenda.agora().timestamp()
    monkeypatch.setattr(
        "mcp_server.simular_pagamento.time", types.SimpleNamespace(time=lambda: instante)
    )

    saida = simular_pagamento(
        [pendente.id, "--valor", "5000", "--url", "http://localhost"], servidor
    )

    impresso = capsys.readouterr()
    assert saida == 0
    assert _situacao(cobrancas) is SituacaoDaCobranca.PAGA
    assert impresso.out.startswith("200 ")
    assert segredo_do_pagamento not in impresso.out + impresso.err


@pytest.mark.parametrize(
    ("ambiente", "argumentos"),
    [
        ({"PAGAMENTO_PROVIDER": "outro"}, None),
        ({"PAGAMENTO_SEGREDO": "curto"}, None),
        ({}, ["nao-e-uuid"]),
        ({}, ["--url", "file:///etc/passwd"]),
    ],
)
def test_simular_pagamento_recusa_sem_mandar_nada(
    pendente, segredo_do_pagamento, monkeypatch, capsys, ambiente, argumentos
):
    monkeypatch.setenv("PAGAMENTO_SEGREDO", segredo_do_pagamento)
    for variavel, valor in ambiente.items():
        monkeypatch.setenv(variavel, valor)

    def nada(_: httpx.Request) -> httpx.Response:
        raise AssertionError("não devia mandar a notificação")

    cliente = httpx.Client(transport=httpx.MockTransport(nada))
    if argumentos is None:
        argumentos = [pendente.id]
    elif argumentos[0] == "--url":
        argumentos = [pendente.id, *argumentos]
    try:
        saida = simular_pagamento(argumentos, cliente)
    except SystemExit as fim:  # argparse recusa o argumento
        saida = fim.code

    assert saida == 2
    assert segredo_do_pagamento not in "".join(capsys.readouterr())
