"""Arquivos enviados pelo cliente, do webhook até a equipe baixar. Ver ADR 0012, item 8.

Os testes com a fixture `conversas` rodam em memória e no Postgres.
"""

import logging
import os
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from agent.arquivos import (
    ARQUIVO_RECEBIDO,
    MB,
    Arquivo,
    Gravacao,
    Midia,
    Motivo,
    nota_da_recusa,
    texto_da_recusa,
)
from agent.atendimento import DADOS_APAGADOS, SO_TEXTO, Atendimento, Regras
from agent.canal import CanalFalso, Recebida
from agent.conversas import Autor, Situacao
from agent.conversas_memoria import ConversasMemoria
from agent.llm import LLMFalso
from agent.servico import criar_app as criar_servico
from agent.whatsapp import criar_app as criar_webhook
from fastapi.testclient import TestClient

from .test_arquivos import JPG, PDF, PNG, documento
from .test_atendimento import TELEFONE, Cenario
from .test_canal import notificacao
from .test_whatsapp import WHATSAPP, _entregar

pytestmark = pytest.mark.anyio

REGRAS = Regras(limite_por_minuto=50, arquivo_maximo_mb=1, arquivos_por_conversa=3)
NOME_SECRETO = "laudo-de-fulana-hiv.pdf"
LEGENDA_SECRETA = "segue meu exame de sangue"
CONTEUDO_SECRETO = b"%PDF-1.4\nconteudo-sigiloso-do-cliente\n%%EOF"


class ComArquivos(Cenario):
    async def arquivo(
        self, conteudo, tipo="application/pdf", nome="exame.pdf", legenda=None, id=None
    ):
        """O cliente envia um arquivo. O canal falso faz o papel da Meta guardando o conteúdo."""
        self._numero += 1
        id = id or f"wamid.{self._numero}"
        midia_id = f"midia-{id}"
        if conteudo is not None:
            self.canal.midias[midia_id] = conteudo
        self.canal.enviadas.clear()
        midia = Midia(midia_id, tipo, nome, legenda)
        await self.atendimento.receber(Recebida(id, TELEFONE, None, midia))
        return [texto for _, texto in self.canal.enviadas]

    def arquivos(self) -> list[Arquivo]:
        return self.conversas.arquivos(self.conversa.id)


@pytest.fixture
def cenario(conversas) -> ComArquivos:
    return ComArquivos(conversas, REGRAS)


def _recusa(motivo: Motivo) -> str:
    return texto_da_recusa(motivo, REGRAS.arquivo_maximo_mb, REGRAS.arquivos_por_conversa)


# --- Aceitos ---


@pytest.mark.parametrize(
    ("conteudo", "tipo", "nome", "guardado"),
    [
        (PDF, "application/pdf", "Exame de sangue.pdf", "Exame de sangue.pdf"),
        (JPG, "image/jpeg", None, "imagem.jpg"),
        (PNG, "image/png", None, "imagem.png"),
    ],
)
async def test_arquivo_aceito_e_guardado_confirmado_e_vai_para_a_equipe(
    cenario, conteudo, tipo, nome, guardado
):
    await cenario.cliente("Que horas abrem?")

    enviadas = await cenario.arquivo(conteudo, tipo, nome, legenda="segue o pedido")

    assert enviadas == [ARQUIVO_RECEBIDO]
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO
    [arquivo] = cenario.arquivos()
    assert (arquivo.nome, arquivo.tipo, arquivo.tamanho) == (guardado, tipo, len(conteudo))
    assert cenario.conversas.arquivo(cenario.conversa.id, arquivo.id) == (arquivo, conteudo)
    assert cenario.guardadas()[-2:] == [
        (Autor.CLIENTE, f"(enviou um arquivo: {guardado}) segue o pedido"),
        (Autor.SISTEMA, ARQUIVO_RECEBIDO),
    ]
    assert cenario.perguntas == ["Que horas abrem?"]  # o arquivo não vai à busca


async def test_arquivo_como_primeira_mensagem_recebe_o_aviso_antes(cenario):
    enviadas = await cenario.arquivo(PDF)

    assert len(enviadas) == 2 and enviadas[1] == ARQUIVO_RECEBIDO
    assert len(cenario.arquivos()) == 1


async def test_arquivo_nao_vai_ao_modelo(conversas):
    class ModeloQueNaoPodeSerChamado(LLMFalso):
        def responder(self, *argumentos, **nomeados):
            raise AssertionError("o modelo não deveria ser chamado")

    cenario = ComArquivos(conversas, REGRAS, llm=ModeloQueNaoPodeSerChamado())

    assert (await cenario.arquivo(PDF))[-1] == ARQUIVO_RECEBIDO
    assert cenario.perguntas == []


# --- Recusas ---


@pytest.mark.parametrize(
    ("conteudo", "tipo", "motivo"),
    [
        (b"PK\x03\x04docx", "application/vnd.openxmlformats", Motivo.TIPO),
        (b"<svg onload=alert(1)>", "image/svg+xml", Motivo.TIPO),
        (b"<html><script>alert(1)</script>", "application/pdf", Motivo.TIPO),
        (PNG, "image/jpeg", Motivo.TIPO),
        (b"%PDF-" + bytes(MB), "application/pdf", Motivo.TAMANHO),
        (None, "application/pdf", Motivo.FALHA),
    ],
)
async def test_arquivo_recusado_recebe_o_texto_fixo_e_nao_transfere(
    cenario, conteudo, tipo, motivo
):
    await cenario.cliente("Que horas abrem?")

    enviadas = await cenario.arquivo(conteudo, tipo)

    assert enviadas == [_recusa(motivo)]
    assert "PDF, JPG ou PNG de até 1 MB" in enviadas[0]
    assert cenario.arquivos() == []
    assert cenario.conversa.situacao == Situacao.COM_AGENTE


async def test_tipo_nao_aceito_nem_e_baixado(cenario):
    class CanalQueNaoPodeBaixar(CanalFalso):
        async def baixar(self, midia, maximo):
            raise AssertionError("não deveria baixar")

    cenario.canal = cenario.atendimento._canal = CanalQueNaoPodeBaixar()
    await cenario.cliente("Que horas abrem?")

    assert await cenario.arquivo(b"MZ", "application/x-msdownload") == [_recusa(Motivo.TIPO)]


async def test_acima_da_quantidade_por_conversa_e_recusado(cenario):
    for _ in range(3):
        await cenario.arquivo(PDF)
    cenario.atendimento.devolver(cenario.conversa.id)

    assert await cenario.arquivo(PDF) == [_recusa(Motivo.QUANTIDADE)]
    assert len(cenario.arquivos()) == 3


async def test_audio_e_figurinha_continuam_com_o_pedido_para_escrever(cenario):
    await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente(None) == [SO_TEXTO]


# --- Regras fixas que continuam valendo ---


async def test_entrega_repetida_nao_guarda_o_arquivo_duas_vezes(cenario):
    await cenario.arquivo(PDF, id="wamid.repetida")

    assert await cenario.arquivo(PDF, id="wamid.repetida") == []
    assert len(cenario.arquivos()) == 1


async def test_com_a_equipe_o_arquivo_e_guardado_e_o_virtual_fica_calado(cenario):
    await cenario.cliente("atendente")

    assert await cenario.arquivo(PDF) == []
    assert await cenario.arquivo(b"<html>", "application/pdf") == []
    assert len(cenario.arquivos()) == 1


async def test_acima_do_limite_por_minuto_o_arquivo_e_ignorado(conversas):
    cenario = ComArquivos(conversas, Regras(limite_por_minuto=1))
    await cenario.cliente("Que horas abrem?")

    assert await cenario.arquivo(PDF) == []
    assert cenario.arquivos() == []


# --- Apagamento (LGPD) ---


async def test_apagar_meus_dados_apaga_os_arquivos(cenario):
    await cenario.arquivo(PDF)
    id = cenario.conversa.id
    [arquivo] = cenario.arquivos()

    assert await cenario.cliente("apagar meus dados") == [DADOS_APAGADOS]

    assert cenario.conversas.arquivos(id) == []
    assert cenario.conversas.arquivo(id, arquivo.id) is None


async def test_apagar_a_conversa_pela_equipe_apaga_os_arquivos(cenario):
    await cenario.arquivo(PDF)
    id = cenario.conversa.id

    cenario.atendimento.apagar(id)

    assert cenario.conversas.arquivos(id) == []


async def test_limpeza_por_prazo_apaga_os_arquivos(cenario):
    await cenario.arquivo(PDF)
    id = cenario.conversa.id
    cenario.atendimento.devolver(id)
    cenario.relogio.avancar(days=20)
    await cenario.cliente("Que horas abrem?")  # a conversa continua ativa
    cenario.relogio.avancar(days=15)

    assert cenario.atendimento.limpar() == 0
    assert cenario.conversas.arquivos(id) == []  # passou do prazo, mesmo com a conversa ativa

    cenario.relogio.avancar(days=31)
    assert cenario.atendimento.limpar() == 1


# --- Repositório ---

AGORA = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _arquivo(numero: int, quando=AGORA) -> Arquivo:
    return Arquivo(f"00000000-0000-4000-8000-{numero:012d}", "a.pdf", "application/pdf", 3, quando)


def test_repositorio_guarda_ate_o_limite_e_so_devolve_o_arquivo_da_propria_conversa(conversas):
    uma, _ = conversas.abrir("5511999990001", AGORA)
    outra, _ = conversas.abrir("5511999990002", AGORA)

    inexistente = "00000000-0000-4000-8000-000000000999"
    assert conversas.guardar_arquivo(uma.id, _arquivo(1), b"um", 2) == Gravacao.GUARDADO
    assert conversas.guardar_arquivo(uma.id, _arquivo(2), b"do", 2) == Gravacao.GUARDADO
    assert conversas.guardar_arquivo(uma.id, _arquivo(3), b"tr", 2) == Gravacao.CHEIA
    assert conversas.guardar_arquivo(inexistente, _arquivo(4), b"", 2) == Gravacao.SEM_CONVERSA
    assert conversas.guardar_arquivo("nao-e-uuid", _arquivo(5), b"", 2) == Gravacao.SEM_CONVERSA

    assert [a.id for a in conversas.arquivos(uma.id)] == [_arquivo(1).id, _arquivo(2).id]
    assert conversas.arquivo(uma.id, _arquivo(1).id) == (_arquivo(1), b"um")
    assert conversas.arquivo(outra.id, _arquivo(1).id) is None
    assert conversas.arquivo(uma.id, "nao-e-uuid") is None
    assert conversas.arquivos("nao-e-uuid") == []


def test_repositorio_apaga_os_arquivos_com_a_conversa_e_pelo_prazo(conversas):
    apagada, _ = conversas.abrir("5511999990001", AGORA)
    ativa, _ = conversas.abrir("5511999990002", AGORA)
    conversas.guardar_arquivo(apagada.id, _arquivo(1), b"um", 5)
    conversas.guardar_arquivo(ativa.id, _arquivo(2, AGORA - timedelta(days=40)), b"velho", 5)
    conversas.guardar_arquivo(ativa.id, _arquivo(3), b"novo", 5)

    conversas.apagar(apagada.id)
    conversas.apagar_antigas(AGORA - timedelta(days=30))

    assert conversas.arquivo(apagada.id, _arquivo(1).id) is None
    assert [a.id for a in conversas.arquivos(ativa.id)] == [_arquivo(3).id]


# --- Rotas da equipe ---


def _equipe(atendimento, token=None):
    cabecalhos = {"Authorization": f"Bearer {token or os.environ['AGENT_TOKEN']}"}
    app = criar_servico(_sem_busca, LLMFalso(), atendimento)
    return TestClient(app, base_url="http://localhost", headers=cabecalhos)


async def _sem_busca(pergunta, k):
    return []


async def test_equipe_ve_a_lista_e_baixa_o_arquivo_como_anexo(cenario):
    await cenario.arquivo(PDF, nome='../../"exame"\r\nX-Injetado: 1.pdf')
    api = _equipe(cenario.atendimento)
    id = cenario.conversa.id

    corpo = api.get(f"/conversas/{id}").json()

    [arquivo] = corpo["arquivos"]
    assert set(arquivo) == {"id", "nome", "tipo", "tamanho", "criado_em"}
    assert (arquivo["nome"], arquivo["tipo"], arquivo["tamanho"]) == (
        "exame_X-Injetado_1.pdf",
        "application/pdf",
        len(PDF),
    )

    baixado = api.get(f"/conversas/{id}/arquivos/{arquivo['id']}")

    assert baixado.status_code == 200
    assert baixado.content == PDF
    assert baixado.headers["content-type"] == "application/pdf"
    assert baixado.headers["content-disposition"] == 'attachment; filename="exame_X-Injetado_1.pdf"'
    assert baixado.headers["x-content-type-options"] == "nosniff"
    assert baixado.headers["cache-control"] == "no-store"
    assert baixado.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert "x-injetado" not in baixado.headers


async def test_sem_token_a_lista_e_o_download_sao_401(cenario):
    await cenario.arquivo(PDF)
    id = cenario.conversa.id
    [arquivo] = cenario.arquivos()
    api = _equipe(cenario.atendimento)

    for cabecalhos in [{"Authorization": ""}, {"Authorization": "Bearer errado"}]:
        assert api.get(f"/conversas/{id}", headers=cabecalhos).status_code == 401
        resposta = api.get(f"/conversas/{id}/arquivos/{arquivo.id}", headers=cabecalhos)
        assert resposta.status_code == 401
        assert PDF not in resposta.content


async def test_arquivo_de_outra_conversa_ou_inexistente_e_404(conversas):
    canal = CanalFalso()
    atendimento = Atendimento(conversas, canal, _sem_busca, LLMFalso(), REGRAS)
    for numero, telefone in enumerate(["5511999990001", "5511999990002"]):
        canal.midias[f"m{numero}"] = PDF
        midia = Midia(f"m{numero}", "application/pdf", "a.pdf", None)
        await atendimento.receber(Recebida(f"wamid.{numero}", telefone, None, midia))
    api = _equipe(atendimento)
    uma, outra = (resumo.conversa.id for resumo in atendimento.listar())
    [da_outra] = atendimento.arquivos(outra)

    for caminho in [
        f"/conversas/{uma}/arquivos/{da_outra.id}",
        f"/conversas/{uma}/arquivos/00000000-0000-4000-8000-000000000000",
        f"/conversas/{uma}/arquivos/nao-e-uuid",
    ]:
        resposta = api.get(caminho)
        assert (resposta.status_code, resposta.json()["detail"]) == (404, "Arquivo não encontrado.")
    inexistente = "00000000-0000-4000-8000-000000000000"
    resposta = api.get(f"/conversas/{inexistente}/arquivos/{da_outra.id}")
    assert (resposta.status_code, resposta.json()["detail"]) == (404, "Conversa não encontrada.")


# --- Pelo webhook, como a Meta entrega ---


def test_documento_pelo_webhook_e_guardado_uma_vez_mesmo_entregue_de_novo():
    canal = CanalFalso()
    conversas = ConversasMemoria()
    atendimento = Atendimento(conversas, canal, _sem_busca, LLMFalso(), REGRAS)
    webhook = TestClient(criar_webhook(atendimento, WHATSAPP))
    mensagem = documento(nome="pedido.pdf")
    canal.midias[mensagem["document"]["id"]] = PDF

    for _ in range(2):
        assert _entregar(webhook, notificacao(mensagem)).status_code == 200

    [resumo] = conversas.listar()
    assert len(conversas.arquivos(resumo.conversa.id)) == 1
    assert canal.enviadas[-1][1] == ARQUIVO_RECEBIDO


# --- Nada do arquivo no log ---


async def test_nome_legenda_e_conteudo_do_arquivo_nao_aparecem_no_log(cenario, caplog):
    caplog.set_level(logging.DEBUG)
    await cenario.arquivo(CONTEUDO_SECRETO, nome=NOME_SECRETO, legenda=LEGENDA_SECRETA)
    await cenario.arquivo(b"<html>" + CONTEUDO_SECRETO, nome=NOME_SECRETO, legenda=LEGENDA_SECRETA)
    await cenario.arquivo(None, nome=NOME_SECRETO, legenda=LEGENDA_SECRETA)
    [arquivo] = cenario.arquivos()
    _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/arquivos/{arquivo.id}")

    assert "guardado" in caplog.text and "recusado" in caplog.text  # o log foi escrito
    for segredo in ["laudo-de-fulana", "fulana", LEGENDA_SECRETA, "conteudo-sigiloso", TELEFONE]:
        assert segredo not in caplog.text


# --- Configuração e terminal ---


def test_limites_de_arquivo_vem_do_ambiente_com_padroes_e_intervalo():
    from agent.cli import ErroDeUso
    from agent.config import ler_regras

    padrao = ler_regras({})
    regras = ler_regras({"ARQUIVO_MAXIMO_MB": "5", "ARQUIVOS_POR_CONVERSA": "3"})

    assert (padrao.arquivo_maximo_mb, padrao.arquivos_por_conversa) == (10, 20)
    assert (regras.arquivo_maximo_mb, regras.arquivos_por_conversa) == (5, 3)
    for ambiente in [{"ARQUIVO_MAXIMO_MB": "0"}, {"ARQUIVOS_POR_CONVERSA": "abc"}]:
        with pytest.raises(ErroDeUso):
            ler_regras(ambiente)


async def test_conversar_no_terminal_envia_arquivo_pelo_canal_falso(monkeypatch, tmp_path):
    from agent import cli

    monkeypatch.setattr(cli, "buscar_no_mcp", lambda: _sem_busca)
    monkeypatch.setattr(cli, "ferramentas_no_mcp", lambda: None)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    (tmp_path / "pedido.pdf").write_bytes(PDF)
    (tmp_path / "pagina.html").write_bytes(b"<html>")
    falas = iter(
        [
            f"/arquivo {tmp_path / 'pagina.html'}",
            f"/arquivo {tmp_path / 'nao-existe.pdf'}",
            f"/arquivo {tmp_path / 'pedido.pdf'} meu pedido",
            "",
        ]
    )
    saida: list[str] = []

    await cli.conversar(ler=lambda _: next(falas), escrever=saida.append)

    assert saida[2].startswith("atendente> Não consegui receber esse arquivo.")
    assert saida[3] == "(não encontrei esse arquivo)"
    assert saida[4] == f"atendente> {ARQUIVO_RECEBIDO}"


async def test_erro_inesperado_no_download_vira_recusa_educada(cenario, caplog):
    class CanalQueQuebra(CanalFalso):
        async def baixar(self, midia, maximo):
            raise RuntimeError(f"quebrou com {NOME_SECRETO}")

    cenario.canal = cenario.atendimento._canal = CanalQueQuebra()
    await cenario.cliente("Que horas abrem?")

    assert await cenario.arquivo(PDF, nome=NOME_SECRETO) == [_recusa(Motivo.FALHA)]
    assert "RuntimeError" in caplog.text and "fulana" not in caplog.text


# --- Ajustes da revisão ---


async def test_com_a_equipe_a_recusa_fica_registrada_para_a_equipe_sem_ir_ao_cliente(cenario):
    await cenario.cliente("atendente")

    assert await cenario.arquivo(b"<html>", "application/pdf", nome="Receita médica.pdf") == []

    nota = nota_da_recusa(Midia("x", "application/pdf", "Receita médica.pdf", None), Motivo.TIPO)
    assert cenario.guardadas()[-2:] == [
        (Autor.CLIENTE, "(enviou um arquivo: Receita medica.pdf)"),
        (Autor.SISTEMA, nota),
    ]
    assert "Receita medica.pdf" in nota and "tipo não aceito" in nota
    assert cenario.arquivos() == []
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


async def test_conversa_apagada_durante_o_download_nao_recebe_aviso(cenario):
    class CanalQueApagaNoMeio(CanalFalso):
        async def baixar(self, midia, maximo):
            cenario.conversas.apagar(cenario.conversa.id)  # "apagar meus dados" chegou antes
            return PDF

    cenario.canal = cenario.atendimento._canal = CanalQueApagaNoMeio()
    await cenario.cliente("Que horas abrem?")

    assert await cenario.arquivo(PDF) == []
    assert cenario.conversas.listar() == []


async def test_varios_arquivos_ao_mesmo_tempo_confirmam_e_transferem_uma_vez(cenario):
    # As mensagens de um mesmo telefone passam uma de cada vez (a trava por conversa em
    # receber): os downloads não se sobrepõem, e só o primeiro arquivo transfere.
    baixando, pico = 0, 0

    class CanalLento(CanalFalso):
        async def baixar(self, midia, maximo):
            nonlocal baixando, pico
            baixando += 1
            pico = max(pico, baixando)
            try:
                await anyio.sleep(0.01)
                return await super().baixar(midia, maximo)
            finally:
                baixando -= 1

    cenario.canal = cenario.atendimento._canal = CanalLento()
    await cenario.cliente("Que horas abrem?")
    cenario.canal.enviadas.clear()

    async def enviar(numero):
        cenario.canal.midias[f"m{numero}"] = PDF
        midia = Midia(f"m{numero}", "application/pdf", f"{numero}.pdf", None)
        await cenario.atendimento.receber(Recebida(f"wamid.junto.{numero}", TELEFONE, None, midia))

    async with anyio.create_task_group() as grupo:
        for numero in range(3):
            grupo.start_soon(enviar, numero)

    assert [texto for _, texto in cenario.canal.enviadas] == [ARQUIVO_RECEBIDO]
    assert len(cenario.arquivos()) == 3
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO
    assert pico == 1


async def test_conversa_cheia_nem_baixa_o_arquivo(cenario):
    for _ in range(3):
        await cenario.arquivo(PDF)
    cenario.atendimento.devolver(cenario.conversa.id)
    baixados = []

    class CanalQueConta(CanalFalso):
        async def baixar(self, midia, maximo):
            baixados.append(midia.id)
            return await super().baixar(midia, maximo)

    cenario.canal = cenario.atendimento._canal = CanalQueConta()

    assert await cenario.arquivo(PDF) == [_recusa(Motivo.QUANTIDADE)]
    assert baixados == []


async def test_nome_longo_sai_igual_na_lista_e_no_download(cenario):
    await cenario.arquivo(PDF, nome="a" * 79 + " .resto do nome.pdf")
    [arquivo] = cenario.arquivos()

    baixado = _equipe(cenario.atendimento).get(
        f"/conversas/{cenario.conversa.id}/arquivos/{arquivo.id}"
    )

    assert arquivo.nome == "a" * 79 + ".pdf"
    assert baixado.headers["content-disposition"] == f'attachment; filename="{arquivo.nome}"'
