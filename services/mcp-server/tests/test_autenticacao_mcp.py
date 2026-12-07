"""Quem pode chamar o servidor MCP: sem o token do atendente nada passa (ADR 0011)."""

import logging

import httpx
import pytest
from mcp_server.main import criar_app, token_do_atendente
from starlette.testclient import TestClient

LISTAR = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
ACEITA = {"accept": "application/json, text/event-stream"}


@pytest.fixture
def servidor():
    """O servidor de verdade, com um núcleo que não deveria ser chamado nestes testes."""

    def nucleo(_: httpx.Request) -> httpx.Response:
        raise AssertionError("o núcleo não pode ser consultado por quem não tem token")

    core_api = httpx.AsyncClient(transport=httpx.MockTransport(nucleo), base_url="http://nucleo")
    with TestClient(criar_app(core_api=core_api), base_url="http://localhost") as cliente:
        yield cliente


@pytest.mark.parametrize(
    ("metodo", "caminho"),
    [("POST", "/mcp"), ("GET", "/mcp"), ("DELETE", "/mcp"), ("POST", "/mcp/"), ("GET", "/outra")],
)
def test_sem_token_nenhuma_rota_responde(servidor, metodo, caminho):
    resposta = servidor.request(metodo, caminho, headers=ACEITA)

    assert resposta.status_code == 401
    assert resposta.headers["www-authenticate"] == "Bearer"
    assert resposta.json() == {"detail": "Token ausente ou inválido."}


def test_health_continua_aberto(servidor):
    assert servidor.get("/health").status_code == 200


def test_com_o_token_do_atendente_a_ferramenta_aparece(servidor, como_atendente):
    resposta = servidor.post("/mcp", json=LISTAR, headers=ACEITA | como_atendente)

    assert resposta.status_code == 200
    assert "buscar_conhecimento" in resposta.text


@pytest.mark.parametrize(
    "cabecalho",
    ["Bearer token-errado-token-errado-token-errado", "Bearer ", "Basic YWRtaW46YWRtaW4=", ""],
)
def test_token_errado_ou_mal_formado_e_recusado(servidor, cabecalho):
    resposta = servidor.post("/mcp", json=LISTAR, headers=ACEITA | {"Authorization": cabecalho})

    assert resposta.status_code == 401


def test_token_quase_certo_e_recusado(servidor, tokens_de_teste):
    certo = tokens_de_teste["mcp"]

    for token in (certo[:-1], certo + "x", f" {certo}"):
        cabecalho = ACEITA | {"Authorization": f"Bearer {token}"}
        assert servidor.post("/mcp", json=LISTAR, headers=cabecalho).status_code == 401


def test_tokens_do_nucleo_nao_abrem_o_servidor_mcp(servidor, como_admin, como_busca):
    for cabecalho in (como_admin, como_busca):
        resposta = servidor.post("/mcp", json=LISTAR, headers=ACEITA | cabecalho)
        assert resposta.status_code == 401


def test_log_da_recusa_nao_traz_token_nem_o_que_foi_enviado(servidor, caplog):
    caplog.set_level(logging.WARNING, logger="mcp_server")
    enviado = "token-do-invasor-token-do-invasor-1234"
    chamada = LISTAR | {"params": {"pergunta": "meu cpf é 123.456.789-00"}}

    servidor.post("/mcp", json=chamada, headers=ACEITA | {"Authorization": f"Bearer {enviado}"})

    assert "Recusado sem token válido" in caplog.text
    assert enviado not in caplog.text and "cpf" not in caplog.text


@pytest.mark.parametrize("token", ["", "curto", "t" * 31 + " ", "ç" * 40, "t" * 39 + "\n"])
def test_sem_token_valido_o_servidor_nao_sobe(token, monkeypatch):
    with pytest.raises(RuntimeError, match="MCP_SERVER_TOKEN") as erro:
        token_do_atendente({"MCP_SERVER_TOKEN": token})
    assert token.strip() == "" or token not in str(erro.value)

    monkeypatch.setenv("MCP_SERVER_TOKEN", token)
    with pytest.raises(RuntimeError, match="MCP_SERVER_TOKEN"):
        criar_app()


def test_token_do_atendente_nao_pode_ser_o_mesmo_que_o_servidor_usa_no_nucleo():
    igual = "t" * 40

    with pytest.raises(RuntimeError, match="diferentes"):
        token_do_atendente({"MCP_SERVER_TOKEN": igual, "CORE_API_TOKEN_BUSCA": igual})
