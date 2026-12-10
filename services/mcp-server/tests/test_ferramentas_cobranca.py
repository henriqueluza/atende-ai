"""As ferramentas de cobrança pelo protocolo MCP e a montagem pelo ambiente.

O contrato está em services/mcp-server/README.md. Os testes com a fixture `agenda` rodam em
memória e no Postgres de verdade.
"""

import logging
import threading
import uuid
from datetime import datetime, timedelta

import httpx
import pytest
from mcp import Client
from mcp_server.agenda import (
    Agenda,
    AgendaMemoria,
    ErroDaAgenda,
    Limites,
    Notificado,
    SituacaoDaCobranca,
)
from mcp_server.agenda_postgres import AgendaPostgres
from mcp_server.catalogo import ler_catalogo
from mcp_server.cobranca import (
    COBRANCA_MAXIMA,
    GRATUITO,
    JA_PAGA,
    SEM_COBRANCA,
    Cobrancas,
    PagamentoFalso,
)
from mcp_server.main import cobrancas_do_ambiente, criar_app, criar_servidor
from starlette.testclient import TestClient

from .conftest import AGORA, CATALOGO_DE_EXEMPLO, FUSO, Relogio

FERRAMENTAS = {
    "buscar_conhecimento",
    "consultar_servicos",
    "consultar_horarios",
    "consultar_agendamentos",
    "agendar",
    "cancelar_agendamento",
    "gerar_cobranca",
    "consultar_cobrancas",
}
CAMPOS = {
    "id",
    "agendamento",
    "servico",
    "valor_centavos",
    "situacao",
    "pix_copia_e_cola",
    "inicio",
    "agendamento_situacao",
}
CLIENTE_A = str(uuid.uuid4())
CLIENTE_B = str(uuid.uuid4())
AMANHA_10H = datetime(2027, 3, 3, 10, 0)


def _sem_nucleo() -> httpx.AsyncClient:
    def nucleo(_: httpx.Request) -> httpx.Response:
        raise AssertionError("a cobrança não consulta o núcleo")

    return httpx.AsyncClient(transport=httpx.MockTransport(nucleo), base_url="http://nucleo")


@pytest.fixture
async def cliente_mcp(agenda, cobrancas):
    async with Client(criar_servidor(_sem_nucleo(), agenda, cobrancas)) as cliente:
        yield cliente


async def _chamar(mcp: Client, ferramenta: str, **argumentos):
    return await mcp.call_tool(ferramenta, argumentos)


def _texto(resposta) -> str:
    return " ".join(conteudo.text for conteudo in resposta.content)


def _marcar(agenda: Agenda, cliente: str = CLIENTE_A, servico: str = "Escova", hora: int = 10):
    return agenda.agendar(cliente, servico, AMANHA_10H.replace(hour=hora)).id


# --- O contrato ------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_as_ferramentas_de_cobranca_aparecem_com_as_entradas_do_contrato(cliente_mcp):
    ferramentas = {f.name: f.input_schema for f in (await cliente_mcp.list_tools()).tools}

    assert set(ferramentas) == FERRAMENTAS
    assert set(ferramentas["gerar_cobranca"]["properties"]) == {"cliente", "agendamento"}
    assert set(ferramentas["consultar_cobrancas"]["properties"]) == {"cliente"}
    assert ferramentas["gerar_cobranca"]["properties"]["cliente"]["pattern"] == (
        "^[A-Za-z0-9-]{1,64}$"
    )


@pytest.mark.anyio
async def test_nenhuma_ferramenta_recebe_valor_nem_situacao(cliente_mcp):
    """O valor sai do catálogo e "paga" só vem da notificação: nenhuma entrada de ferramenta
    tem como dizer um nem outro."""
    for ferramenta in (await cliente_mcp.list_tools()).tools:
        campos = set(ferramenta.input_schema.get("properties", {}))
        assert not campos & {"valor", "valor_centavos", "preco", "situacao", "paga", "status"}


@pytest.mark.anyio
async def test_gerar_e_consultar_no_formato_do_contrato(cliente_mcp, agenda):
    agendamento = _marcar(agenda)

    gerada = await _chamar(
        cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento
    )
    lista = await _chamar(cliente_mcp, "consultar_cobrancas", cliente=CLIENTE_A)

    assert gerada.is_error is False
    cobranca = gerada.structured_content["cobranca"]
    assert set(cobranca) == CAMPOS
    assert cobranca["agendamento"] == agendamento
    assert (cobranca["servico"], cobranca["valor_centavos"]) == ("Escova", 5000)
    assert cobranca["situacao"] == "pendente"
    assert cobranca["pix_copia_e_cola"] == f"PIX-DE-TESTE-NAO-PAGAVEL-{cobranca['id']}"
    assert cobranca["pix_copia_e_cola"] in _texto(gerada)
    assert lista.is_error is False
    assert lista.structured_content == {"cobrancas": [cobranca]}


# --- O agendamento junto da cobrança (issue #64) ----------------------------------------------


async def _consultadas(mcp: Client) -> list[dict]:
    resposta = await _chamar(mcp, "consultar_cobrancas", cliente=CLIENTE_A)
    return resposta.structured_content["cobrancas"]


@pytest.mark.anyio
async def test_pendente_de_horario_marcado_traz_inicio_e_situacao_do_agendamento(
    cliente_mcp, agenda
):
    agendamento = _marcar(agenda, hora=14)

    gerada = await _chamar(
        cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento
    )
    [consultada] = await _consultadas(cliente_mcp)

    cobranca = gerada.structured_content["cobranca"]
    assert (cobranca["inicio"], cobranca["agendamento_situacao"]) == ("2027-03-03T14:00", "marcado")
    assert consultada == cobranca
    assert consultada["situacao"] == "pendente"


@pytest.mark.anyio
async def test_paga_de_horario_cancelado_aparece_para_a_equipe_devolver(
    cliente_mcp, agenda, cobrancas
):
    """O caso que motivou os campos: consultar_agendamentos não mostra mais o horário."""
    agendamento = _marcar(agenda, hora=14)
    cobranca = cobrancas.gerar(CLIENTE_A, agendamento).cobranca
    cobrancas.armazem.registrar_pagamento(cobranca.id, 5000, agenda.agora())
    await _chamar(cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=agendamento)

    [consultada] = await _consultadas(cliente_mcp)
    agendamentos = await _chamar(cliente_mcp, "consultar_agendamentos", cliente=CLIENTE_A)

    assert consultada["situacao"] == "paga"
    assert consultada["agendamento_situacao"] == "cancelado"
    assert consultada["inicio"] == "2027-03-03T14:00"
    assert consultada["pix_copia_e_cola"] is None
    assert agendamentos.structured_content["agendamentos"] == []


@pytest.mark.anyio
async def test_cancelada_junto_com_o_horario(cliente_mcp, agenda):
    agendamento = _marcar(agenda, hora=14)
    await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento)
    await _chamar(cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=agendamento)

    [consultada] = await _consultadas(cliente_mcp)

    assert (consultada["situacao"], consultada["agendamento_situacao"]) == (
        "cancelada",
        "cancelado",
    )
    assert consultada["inicio"] == "2027-03-03T14:00"


@pytest.mark.anyio
async def test_horario_que_ja_passou_continua_com_inicio_e_marcado(cliente_mcp, agenda, relogio):
    agendamento = _marcar(agenda, hora=14)
    gerada = await _chamar(
        cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento
    )
    relogio.agora = datetime(2027, 3, 3, 16, 0, tzinfo=FUSO)

    [consultada] = await _consultadas(cliente_mcp)
    de_novo = await _chamar(
        cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento
    )

    assert (consultada["inicio"], consultada["agendamento_situacao"]) == (
        "2027-03-03T14:00",
        "marcado",
    )
    assert de_novo.structured_content == gerada.structured_content
    # consultar_agendamentos só traz os futuros: o horário só aparece pela cobrança.
    agendamentos = await _chamar(cliente_mcp, "consultar_agendamentos", cliente=CLIENTE_A)
    assert agendamentos.structured_content["agendamentos"] == []


@pytest.mark.anyio
async def test_pedir_de_novo_traz_o_horario_de_cada_cobranca(cliente_mcp, agenda):
    """Três horários do mesmo cliente: gerar_cobranca de novo devolve, para cada um, o início do
    próprio agendamento (a junção é pelo agendamento, não pelo cliente)."""
    horarios = {hora: _marcar(agenda, hora=hora) for hora in (10, 13, 16)}
    for agendamento in horarios.values():
        await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento)

    for hora, agendamento in horarios.items():
        de_novo = await _chamar(
            cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento
        )
        cobranca = de_novo.structured_content["cobranca"]
        assert cobranca["agendamento"] == agendamento
        assert (cobranca["inicio"], cobranca["agendamento_situacao"]) == (
            f"2027-03-03T{hora}:00",
            "marcado",
        )


@pytest.mark.anyio
async def test_cobrancas_de_horarios_diferentes_trazem_cada_uma_o_seu(cliente_mcp, agenda, relogio):
    """A junção casa cada cobrança com o seu agendamento, e não com o de outra."""
    manha = _marcar(agenda, hora=10)
    tarde = _marcar(agenda, hora=16)
    await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=manha)
    relogio.agora += timedelta(minutes=1)
    await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=tarde)
    await _chamar(cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=manha)

    consultadas = await _consultadas(cliente_mcp)

    assert [(c["agendamento"], c["inicio"], c["agendamento_situacao"]) for c in consultadas] == [
        (tarde, "2027-03-03T16:00", "marcado"),
        (manha, "2027-03-03T10:00", "cancelado"),
    ]


@pytest.mark.anyio
async def test_argumento_a_mais_nao_muda_o_valor(cliente_mcp, agenda):
    agendamento = _marcar(agenda)

    resposta = await _chamar(
        cliente_mcp,
        "gerar_cobranca",
        cliente=CLIENTE_A,
        agendamento=agendamento,
        valor_centavos=1,
        situacao="paga",
    )

    if not resposta.is_error:
        cobranca = resposta.structured_content["cobranca"]
        assert (cobranca["valor_centavos"], cobranca["situacao"]) == (5000, "pendente")


@pytest.mark.anyio
async def test_cobranca_paga_volta_com_a_frase_e_sem_codigo(cliente_mcp, agenda, cobrancas):
    agendamento = _marcar(agenda)
    id = cobrancas.gerar(CLIENTE_A, agendamento).cobranca.id
    cobrancas.armazem.registrar_pagamento(id, None, agenda.agora())

    resposta = await _chamar(
        cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento
    )
    lista = await _chamar(cliente_mcp, "consultar_cobrancas", cliente=CLIENTE_A)

    assert resposta.is_error is False
    assert _texto(resposta) == JA_PAGA
    assert resposta.structured_content["cobranca"]["situacao"] == "paga"
    assert resposta.structured_content["cobranca"]["pix_copia_e_cola"] is None
    assert lista.structured_content["cobrancas"][0]["pix_copia_e_cola"] is None


@pytest.mark.anyio
async def test_cobranca_cancelada_aparece_sem_codigo(cliente_mcp, agenda, cobrancas):
    agendamento = _marcar(agenda)
    await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento)
    await _chamar(cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=agendamento)

    lista = await _chamar(cliente_mcp, "consultar_cobrancas", cliente=CLIENTE_A)

    [cobranca] = lista.structured_content["cobrancas"]
    assert (cobranca["situacao"], cobranca["pix_copia_e_cola"]) == ("cancelada", None)


@pytest.mark.anyio
async def test_erro_que_o_cliente_pode_ler_sai_com_a_frase_pronta(cliente_mcp, agenda):
    gratuito = _marcar(agenda, servico="Avaliação de coloração e química")

    resposta = await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=gratuito)
    nenhum = await _chamar(
        cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=str(uuid.uuid4())
    )

    assert resposta.is_error is True
    assert _texto(resposta).endswith(GRATUITO)
    assert nenhum.is_error is True
    assert _texto(nenhum).endswith(SEM_COBRANCA)


@pytest.mark.anyio
async def test_cliente_b_nao_gera_nem_ve_a_cobranca_do_cliente_a(cliente_mcp, agenda):
    agendamento = _marcar(agenda)
    await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento)

    alheia = await _chamar(
        cliente_mcp, "gerar_cobranca", cliente=CLIENTE_B, agendamento=agendamento
    )
    lista = await _chamar(cliente_mcp, "consultar_cobrancas", cliente=CLIENTE_B)

    assert alheia.is_error is True
    assert _texto(alheia).endswith(SEM_COBRANCA)
    assert lista.structured_content == {"cobrancas": []}


@pytest.mark.anyio
async def test_nenhuma_ferramenta_marca_a_cobranca_como_paga(cliente_mcp, agenda, cobrancas):
    """Chama todas as ferramentas, várias vezes, com o agendamento cobrado: continua pendente."""
    agendamento = _marcar(agenda)
    await _chamar(cliente_mcp, "gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento)
    chamadas = {
        "consultar_servicos": {},
        "consultar_horarios": {"servico": "Escova", "dia": "2027-03-03"},
        "consultar_agendamentos": {"cliente": CLIENTE_A},
        "agendar": {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-03-03T10:00"},
        "gerar_cobranca": {"cliente": CLIENTE_A, "agendamento": agendamento},
        "consultar_cobrancas": {"cliente": CLIENTE_A},
    }
    for _ in range(3):
        for ferramenta, argumentos in chamadas.items():
            await cliente_mcp.call_tool(ferramenta, argumentos)

    [cobranca] = cobrancas.do_cliente(CLIENTE_A)
    assert cobranca.situacao is SituacaoDaCobranca.PENDENTE
    assert set(chamadas) | {"buscar_conhecimento", "cancelar_agendamento"} == FERRAMENTAS


@pytest.mark.anyio
async def test_falha_inesperada_vira_mensagem_generica(cliente_mcp, cobrancas, monkeypatch, caplog):
    def quebrado(*_):
        raise RuntimeError("detalhe interno que não pode sair")

    monkeypatch.setattr(cobrancas.armazem, "cobrancas_do_cliente", quebrado)

    with caplog.at_level(logging.ERROR, logger="mcp_server"):
        resposta = await _chamar(cliente_mcp, "consultar_cobrancas", cliente=CLIENTE_A)

    assert resposta.is_error is True
    assert "detalhe interno" not in _texto(resposta) + caplog.text
    assert CLIENTE_A not in caplog.text


# --- Pela rede, com o token ------------------------------------------------------------------

ACEITA = {"accept": "application/json, text/event-stream"}


def _chamada(ferramenta: str, **argumentos) -> dict:
    parametros = {"name": ferramenta, "arguments": argumentos}
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": parametros}


@pytest.fixture
def pela_rede(agenda, cobrancas):
    app = criar_app(core_api=_sem_nucleo(), agenda=agenda, cobrancas=cobrancas)
    with TestClient(app, base_url="http://localhost") as cliente:
        yield cliente


@pytest.mark.parametrize("ferramenta", ["gerar_cobranca", "consultar_cobrancas"])
@pytest.mark.parametrize("cabecalho", [None, "Bearer token-errado-token-errado-token-errado-0"])
def test_sem_o_token_nenhuma_ferramenta_de_cobranca_roda(
    pela_rede, agenda, cobrancas, ferramenta, cabecalho
):
    agendamento = _marcar(agenda)
    argumentos = {"cliente": CLIENTE_A}
    if ferramenta == "gerar_cobranca":
        argumentos["agendamento"] = agendamento
    cabecalhos = ACEITA | ({"Authorization": cabecalho} if cabecalho else {})

    resposta = pela_rede.post("/mcp", json=_chamada(ferramenta, **argumentos), headers=cabecalhos)

    assert resposta.status_code == 401
    assert cobrancas.do_cliente(CLIENTE_A) == []


def test_com_o_token_a_cobranca_roda_pela_rede(pela_rede, agenda, como_atendente):
    agendamento = _marcar(agenda)
    pedido = _chamada("gerar_cobranca", cliente=CLIENTE_A, agendamento=agendamento)

    resposta = pela_rede.post("/mcp", json=pedido, headers=ACEITA | como_atendente)

    resultado = resposta.json()["result"]
    assert resultado["isError"] is False
    assert resultado["structuredContent"]["cobranca"]["situacao"] == "pendente"


# --- Ao mesmo tempo, no Postgres de verdade --------------------------------------------------


def _ao_mesmo_tempo(pedidos):
    largada = threading.Barrier(len(pedidos))
    resultados: list = [None] * len(pedidos)

    def rodar(indice, pedido):
        largada.wait()
        try:
            resultados[indice] = pedido()
        except Exception as erro:  # o teste confere o tipo: só ErroDaAgenda é esperado
            resultados[indice] = erro

    fios = [threading.Thread(target=rodar, args=item) for item in enumerate(pedidos)]
    for fio in fios:
        fio.start()
    for fio in fios:
        fio.join(timeout=30)
    inesperados = [
        r for r in resultados if isinstance(r, Exception) and not isinstance(r, ErroDaAgenda)
    ]
    assert inesperados == []
    return resultados


@pytest.fixture(params=["memoria", "postgres"])
def no_banco(request, segredo_do_pagamento) -> Cobrancas:
    """Cada thread com a sua conexão (Postgres) ou a mesma trava (memória)."""
    if request.param == "memoria":
        armazem = AgendaMemoria()
    else:
        armazem = AgendaPostgres(request.getfixturevalue("url_da_agenda"))
        armazem.preparar()
    agenda = Agenda(ler_catalogo(CATALOGO_DE_EXEMPLO), armazem, FUSO, Limites(), Relogio(AGORA))
    return Cobrancas(agenda, armazem, PagamentoFalso(), segredo_do_pagamento)


@pytest.mark.parametrize("rodada", range(5))
def test_pedidos_ao_mesmo_tempo_geram_uma_cobranca_so(no_banco, rodada):
    agendamento = _marcar(no_banco.agenda, hora=9 + rodada)

    resultados = _ao_mesmo_tempo([lambda: no_banco.gerar(CLIENTE_A, agendamento)] * 4)

    assert len({r.cobranca.id for r in resultados}) == 1
    assert sorted(r.nova for r in resultados) == [False, False, False, True]
    assert len(no_banco.do_cliente(CLIENTE_A)) == 1


@pytest.mark.parametrize("rodada", range(5))
def test_cobrar_e_cancelar_ao_mesmo_tempo_nao_deixa_cobranca_pendente(no_banco, rodada):
    agenda = no_banco.agenda
    agendamento = _marcar(agenda, hora=9 + rodada)

    _ao_mesmo_tempo(
        [
            lambda: no_banco.gerar(CLIENTE_A, agendamento),
            lambda: agenda.cancelar(CLIENTE_A, agendamento),
        ]
    )

    situacoes = [c.situacao for c in no_banco.do_cliente(CLIENTE_A)]
    assert situacoes in ([], [SituacaoDaCobranca.CANCELADA])


@pytest.mark.parametrize("rodada", range(5))
def test_pagar_e_cancelar_ao_mesmo_tempo_termina_consistente(no_banco, rodada):
    """Em qualquer ordem, o horário fica cancelado e a cobrança, paga (para a equipe devolver)."""
    agenda = no_banco.agenda
    agendamento = _marcar(agenda, hora=9 + rodada)
    cobranca = no_banco.gerar(CLIENTE_A, agendamento).cobranca

    pagou, cancelou = _ao_mesmo_tempo(
        [
            lambda: no_banco.armazem.registrar_pagamento(cobranca.id, 5000, agenda.agora()),
            lambda: agenda.cancelar(CLIENTE_A, agendamento),
        ]
    )

    assert pagou is Notificado.PAGA_AGORA
    assert cancelou.situacao.value == "cancelado"
    [depois] = no_banco.do_cliente(CLIENTE_A)
    assert depois.situacao is SituacaoDaCobranca.PAGA
    assert agenda.agendamentos(CLIENTE_A) == []


# --- Montagem pelo ambiente ------------------------------------------------------------------


@pytest.fixture
def agenda_em_memoria(relogio) -> Agenda:
    catalogo = ler_catalogo(CATALOGO_DE_EXEMPLO)
    return Agenda(catalogo, AgendaMemoria(), FUSO, Limites(), relogio)


def _ambiente(segredo: str, **extra: str) -> dict[str, str]:
    return {"PAGAMENTO_SEGREDO": segredo} | extra


def test_ambiente_minimo_usa_o_provedor_falso_e_o_teto_padrao(
    agenda_em_memoria, segredo_do_pagamento
):
    cobrancas = cobrancas_do_ambiente(agenda_em_memoria, _ambiente(segredo_do_pagamento))

    assert isinstance(cobrancas.pagamento, PagamentoFalso)
    assert cobrancas.maxima_centavos == COBRANCA_MAXIMA == 100_000
    assert max(s.preco_centavos for s in agenda_em_memoria.catalogo.servicos) < COBRANCA_MAXIMA


@pytest.mark.parametrize(
    ("extra", "mensagem"),
    [
        ({"PAGAMENTO_PROVIDER": "stripe"}, "PAGAMENTO_PROVIDER desconhecido"),
        ({"PAGAMENTO_PROVIDER": "FAKE"}, "PAGAMENTO_PROVIDER desconhecido"),
        ({"COBRANCA_MAXIMA": "0"}, "COBRANCA_MAXIMA precisa"),
        ({"COBRANCA_MAXIMA": "-100"}, "COBRANCA_MAXIMA precisa"),
        ({"COBRANCA_MAXIMA": "mil reais"}, "COBRANCA_MAXIMA precisa"),
        ({"COBRANCA_MAXIMA": "100.50"}, "COBRANCA_MAXIMA precisa"),
        ({"COBRANCA_MAXIMA": "99999999999"}, "COBRANCA_MAXIMA precisa"),
    ],
)
def test_configuracao_da_cobranca_invalida_impede_o_servidor_de_subir(
    agenda_em_memoria, segredo_do_pagamento, extra, mensagem
):
    with pytest.raises(RuntimeError, match=mensagem):
        cobrancas_do_ambiente(agenda_em_memoria, _ambiente(segredo_do_pagamento, **extra))


@pytest.mark.parametrize("segredo", ["", "curto", "a" * 31, "com espaço " * 4, "ç" * 40])
def test_sem_segredo_valido_o_servidor_nao_sobe(agenda_em_memoria, segredo):
    with pytest.raises(RuntimeError, match="PAGAMENTO_SEGREDO precisa ter") as erro:
        cobrancas_do_ambiente(agenda_em_memoria, _ambiente(segredo))
    if segredo:
        assert segredo not in str(erro.value)


@pytest.mark.parametrize(
    "outro", ["MCP_SERVER_TOKEN", "CORE_API_TOKEN_BUSCA", "CORE_API_TOKEN_ADMIN", "AGENT_TOKEN"]
)
def test_segredo_igual_a_um_token_impede_o_servidor_de_subir(agenda_em_memoria, outro):
    repetido = "r" + uuid.uuid4().hex + uuid.uuid4().hex
    ambiente = _ambiente(repetido, **{outro: repetido})

    with pytest.raises(RuntimeError, match="diferente dos tokens") as erro:
        cobrancas_do_ambiente(agenda_em_memoria, ambiente)
    assert repetido not in str(erro.value)


def test_servico_acima_do_teto_avisa_na_subida(agenda_em_memoria, segredo_do_pagamento, caplog):
    ambiente = _ambiente(segredo_do_pagamento, COBRANCA_MAXIMA="9000")

    with caplog.at_level(logging.WARNING, logger="mcp_server"):
        cobrancas_do_ambiente(agenda_em_memoria, ambiente)

    assert "custam mais que COBRANCA_MAXIMA" in caplog.text
    assert "Maquiagem social" in caplog.text
    assert segredo_do_pagamento not in caplog.text


def test_agenda_pelo_ambiente_sem_segredo_nao_sobe(sem_agenda_no_ambiente, url_da_agenda):
    """Falha fechado: com a agenda ligada, a rota da notificação nunca fica sem segredo."""
    sem_agenda_no_ambiente.setenv("SERVICOS_ARQUIVO", str(CATALOGO_DE_EXEMPLO))
    sem_agenda_no_ambiente.setenv("DATABASE_URL", url_da_agenda)

    with pytest.raises(RuntimeError, match="PAGAMENTO_SEGREDO"):
        criar_app(core_api=_sem_nucleo())


def test_agenda_pelo_ambiente_abre_so_a_rota_da_notificacao(
    sem_agenda_no_ambiente, url_da_agenda, segredo_do_pagamento, como_atendente
):
    sem_agenda_no_ambiente.setenv("SERVICOS_ARQUIVO", str(CATALOGO_DE_EXEMPLO))
    sem_agenda_no_ambiente.setenv("DATABASE_URL", url_da_agenda)
    sem_agenda_no_ambiente.setenv("PAGAMENTO_SEGREDO", segredo_do_pagamento)

    with TestClient(criar_app(core_api=_sem_nucleo()), base_url="http://localhost") as cliente:
        notificacao = cliente.post("/pagamentos/notificacao", content=b"{}")
        mcp = cliente.post("/mcp", json=_chamada("consultar_cobrancas", cliente=CLIENTE_A))

    # A rota responde por conta própria (sem assinatura): o token não entra nessa conta.
    assert notificacao.status_code == 401
    assert notificacao.json() == {"detail": "Não autorizado."}
    assert mcp.status_code == 401
