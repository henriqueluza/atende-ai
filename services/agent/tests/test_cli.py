import os
import uuid

import httpx
import pytest
from agenda_falsa import AgendaFalsa, servidor_com_agenda
from agent.atendente import Resposta, busca_por_mcp, ferramentas_por_mcp
from agent.cli import ErroDeUso, buscar_no_mcp, carregar_env, escolher_llm, formatar, ingerir, main
from agent.cli import _core_api as cliente_do_core_api
from agent.llm import Fonte, LLMClaude, LLMFalso

ACOES = ("agendar", "cancelar_agendamento", "gerar_cobranca")


def _core_api(responder):
    return httpx.Client(transport=httpx.MockTransport(responder), base_url="http://core-api.test")


def test_ingest_envia_nome_conteudo_e_visibilidade(tmp_path):
    arquivo = tmp_path / "faq.md"
    arquivo.write_text("## Horário\n\nDas 9h às 19h.", encoding="utf-8")
    recebidos = []

    def responder(requisicao: httpx.Request) -> httpx.Response:
        recebidos.append((requisicao.url.path, requisicao.read()))
        return httpx.Response(201, json={"nome": "faq.md", "visibilidade": "interno", "trechos": 1})

    saida = ingerir(arquivo, "interno", _core_api(responder))

    [(caminho, corpo)] = recebidos
    assert caminho == "/documentos"
    assert b'"nome":"faq.md"' in corpo and b'"visibilidade":"interno"' in corpo
    assert saida == "Documento faq.md indexado como interno: 1 trecho(s)."


def test_ingest_explica_arquivo_ilegivel_e_core_api_recusando(tmp_path):
    arquivo = tmp_path / "faq.md"
    arquivo.write_text("texto", encoding="utf-8")

    with pytest.raises(ErroDeUso, match="ler"):
        ingerir(tmp_path / "nao-existe.md", "publico", _core_api(lambda _: httpx.Response(201)))
    recusa = httpx.Response(422, json={"detail": "O documento não tem texto para indexar."})
    with pytest.raises(ErroDeUso, match=r"HTTP 422\): O documento não tem texto"):
        ingerir(arquivo, "publico", _core_api(lambda _: recusa))
    with pytest.raises(ErroDeUso, match=r"HTTP 503\)\."):
        ingerir(arquivo, "publico", _core_api(lambda _: httpx.Response(503, text="fora do ar")))


def test_ingest_sem_visibilidade_e_recusado_pela_linha_de_comando(capsys):
    with pytest.raises(SystemExit):
        main(["ingest", "faq.md"])

    assert "--visibilidade" in capsys.readouterr().err


def test_escolha_do_llm_pelo_ambiente():
    assert isinstance(escolher_llm({}), LLMFalso)
    com_chave = {"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "chave-de-teste"}
    assert isinstance(escolher_llm(com_chave), LLMClaude)
    with pytest.raises(ErroDeUso, match="ANTHROPIC_API_KEY"):
        escolher_llm({"LLM_PROVIDER": "anthropic"})
    with pytest.raises(ErroDeUso, match="desconhecido"):
        escolher_llm({"LLM_PROVIDER": "outro"})


def test_saida_mostra_resposta_trecho_e_nome_do_documento():
    fonte = Fonte("## Horário\n\nDas 9h às 19h.", "faq.md", 0.714)

    saida = formatar(Resposta("Das 9h às 19h. [faq.md]", [fonte]))

    assert saida.splitlines() == [
        "Resposta:",
        "  Das 9h às 19h. [faq.md]",
        "",
        "Fontes:",
        "  [1] faq.md (score 0.71)",
        "      ## Horário",
        "      Das 9h às 19h.",
    ]


def test_env_do_arquivo_nao_sobrescreve_o_que_ja_esta_no_terminal(tmp_path, monkeypatch):
    arquivo = tmp_path / ".env"
    arquivo.write_text(
        '# nota\nLLM_MODEL=do-arquivo\nLLM_PROVIDER="fake"\nHTTPS_PROXY=http://x.test\n'
    )
    monkeypatch.setenv("LLM_MODEL", "do-terminal")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)

    carregar_env(arquivo)

    assert os.environ["LLM_MODEL"] == "do-terminal"
    assert os.environ.pop("LLM_PROVIDER") == "fake"  # aspas removidas
    assert "HTTPS_PROXY" not in os.environ  # variável fora da lista é ignorada


def test_env_do_arquivo_leva_o_fuso_e_o_prazo_da_confirmacao_ao_conversar(tmp_path, monkeypatch):
    # O `conversar` agenda de verdade: "amanhã" tem de sair no fuso do negócio, o mesmo que o
    # docker compose entrega ao servidor MCP a partir do .env.
    from agent.config import ler_regras

    arquivo = tmp_path / ".env"
    arquivo.write_text(
        "NEGOCIO_FUSO=America/Manaus\nCONFIRMACAO_MINUTOS=3\n"
        "ARQUIVO_MAXIMO_MB=5\nARQUIVOS_POR_CONVERSA=7\n"
    )
    for nome in (
        "NEGOCIO_FUSO",
        "CONFIRMACAO_MINUTOS",
        "ARQUIVO_MAXIMO_MB",
        "ARQUIVOS_POR_CONVERSA",
    ):
        monkeypatch.setenv(nome, "x")  # para o monkeypatch desfazer o que carregar_env puser
        monkeypatch.delenv(nome)

    carregar_env(arquivo)
    regras = ler_regras(os.environ)

    assert str(regras.fuso) == "America/Manaus"
    assert regras.confirmacao_minutos == 3
    assert (regras.arquivo_maximo_mb, regras.arquivos_por_conversa) == (5, 7)


def test_saida_nao_repassa_codigos_de_controle_do_documento_ao_terminal():
    fonte = Fonte("texto\x1b[2Jlimpo\x07", "faq\x1b[31m.md", 0.5)

    saida = formatar(Resposta("resposta\x1b]0;titulo\x07", [fonte]))

    assert "\x1b" not in saida and "\x07" not in saida
    assert "texto[2Jlimpo" in saida


def test_k_fora_de_1_a_10_e_recusado_pela_linha_de_comando(capsys):
    with pytest.raises(SystemExit):
        main(["ask", "oi", "-k", "50"])

    assert "-k" in capsys.readouterr().err


@pytest.mark.anyio
async def test_conversar_simula_o_whatsapp_no_terminal(monkeypatch):
    from agent import cli

    async def buscar(pergunta, k):
        return [Fonte("## Horário\n\nAbrimos das 9h às 19h.", "faq.md", 0.6)]

    monkeypatch.setattr(cli, "buscar_no_mcp", lambda: buscar)
    monkeypatch.setattr(cli, "ferramentas_no_mcp", lambda: None)  # servidor só com a busca
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    falas = iter(["Que horas abrem?", "atendente", "oi?", ""])
    saida: list[str] = []

    await cli.conversar(ler=lambda _: next(falas), escrever=saida.append)

    assert saida[1].startswith("atendente> Olá! Sou um atendente virtual")
    assert saida[2] == "atendente> Abrimos das 9h às 19h."
    assert "pessoa da equipe" in saida[3]
    assert saida[4] == "(sem resposta: a conversa está com a equipe)"


@pytest.mark.anyio
async def test_conversar_no_terminal_agenda_so_depois_do_sim(monkeypatch):
    from agent import cli

    agenda = AgendaFalsa()
    servidor = servidor_com_agenda(agenda)
    monkeypatch.setattr(cli, "buscar_no_mcp", lambda: busca_por_mcp(servidor))
    monkeypatch.setattr(cli, "ferramentas_no_mcp", lambda: ferramentas_por_mcp(servidor))
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    falas = iter(
        ["Quero agendar um corte masculino amanhã às 14h", "sim", "Quero pagar", "sim", ""]
    )
    saida: list[str] = []
    feitas: list[list[str]] = []

    def ler(_):
        feitas.append([nome for nome, _ in agenda.chamadas if nome in ACOES])
        return next(falas)

    await cli.conversar(ler=ler, escrever=saida.append)

    assert saida[2].startswith("atendente> Confirma Corte masculino em ")
    assert saida[3].startswith("atendente> Pronto! Seu horário de Corte masculino ficou marcado")
    assert saida[4].startswith(
        "atendente> Posso gerar o Pix de R$ 45,00 para pagar Corte masculino"
    )
    assert saida[5].startswith("atendente> Pronto! Para pagar R$ 45,00, use este Pix copia e cola:")
    # Antes de cada "sim" nada tinha sido feito: o modelo propõe, o código confirma.
    assert feitas == [[], [], ["agendar"], ["agendar"], ["agendar", "gerar_cobranca"]]
    # O cliente enviado ao servidor é o id da conversa (um UUID sorteado a cada execução do
    # comando), nunca o telefone fixo do terminal: duas execuções não enxergam uma a outra.
    clientes = {args["cliente"] for _, args in agenda.chamadas if "cliente" in args}
    assert len(clientes) == 1 and "5500000000000" not in clientes
    assert uuid.UUID(next(iter(clientes))).version == 4


def test_ingest_e_avaliar_chamam_o_core_api_com_o_token_de_administracao():
    token = "t" * 40

    cliente = cliente_do_core_api({"CORE_API_TOKEN_ADMIN": token})

    assert cliente.headers["authorization"] == f"Bearer {token}"
    assert cliente.base_url == "http://localhost:8000"


def test_sem_token_a_linha_de_comando_explica_como_gerar(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("CORE_API_TOKEN_ADMIN", raising=False)
    monkeypatch.chdir(tmp_path)  # sem .env por perto
    arquivo = tmp_path / "faq.md"
    arquivo.write_text("## Horário\n\nDas 9h às 19h.", encoding="utf-8")

    assert main(["ingest", str(arquivo), "--visibilidade", "publico"]) == 1
    assert "python infra/gerar_tokens.py" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("endereco", "aceito"),
    [
        ("http://localhost:8000", True),
        ("http://127.0.0.1:8000", True),
        ("http://[::1]:8000", True),
        ("https://acervo.exemplo.com.br", True),
        ("http://acervo.exemplo.com.br", False),
        ("http://localhost.exemplo.com.br", False),
        ("ftp://localhost", False),
    ],
)
def test_token_so_sai_desta_maquina_por_https(endereco, aceito):
    ambiente = {"CORE_API_TOKEN_ADMIN": "t" * 40, "CORE_API_URL": endereco}

    if aceito:
        assert cliente_do_core_api(ambiente).base_url == endereco
    else:
        with pytest.raises(ErroDeUso, match="https"):
            cliente_do_core_api(ambiente)


@pytest.mark.parametrize("token", ["", "com espaço no meio do token do servidor mcp", "ç" * 40])
def test_sem_token_do_servidor_mcp_a_busca_nem_e_montada(token):
    with pytest.raises(ErroDeUso, match="MCP_SERVER_TOKEN") as erro:
        buscar_no_mcp({"MCP_SERVER_TOKEN": token})

    assert not token or token not in str(erro.value)


def test_ask_sem_token_explica_como_gerar(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("MCP_SERVER_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)  # sem .env por perto

    assert main(["ask", "Qual o horário?"]) == 1
    assert "python infra/gerar_tokens.py" in capsys.readouterr().err
