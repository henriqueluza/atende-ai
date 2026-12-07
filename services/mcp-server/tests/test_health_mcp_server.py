import pytest
from mcp_server.main import cliente_do_core_api, criar_app
from starlette.testclient import TestClient


def test_health_responde_ok():
    with TestClient(criar_app()) as cliente:
        resposta = cliente.get("/health")

    assert resposta.status_code == 200
    assert resposta.json() == {"status": "ok"}


def test_so_atende_host_conhecido(como_atendente):
    chamada = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    cabecalhos = {"accept": "application/json, text/event-stream"} | como_atendente

    with TestClient(criar_app(), base_url="http://mcp-server:8001") as do_compose:
        aceito = do_compose.post("/mcp", json=chamada, headers=cabecalhos)
    with TestClient(criar_app(), base_url="http://malicioso.example") as de_fora:
        recusado = de_fora.post("/mcp", json=chamada, headers=cabecalhos)

    assert aceito.status_code == 200
    assert recusado.status_code == 421


def test_chama_o_core_api_com_o_token_de_busca():
    token = "t" * 40

    cliente = cliente_do_core_api({"CORE_API_TOKEN_BUSCA": token, "CORE_API_URL": "http://nucleo"})

    assert cliente.headers["authorization"] == f"Bearer {token}"
    assert cliente.base_url == "http://nucleo"


@pytest.mark.parametrize("token", ["", "curto", "t" * 31 + " ", "ç" * 40, "t" * 39 + "\n"])
def test_sem_token_de_busca_valido_o_servidor_nao_sobe(token, monkeypatch):
    with pytest.raises(RuntimeError) as erro:
        cliente_do_core_api({"CORE_API_TOKEN_BUSCA": token})
    assert token.strip() == "" or token not in str(erro.value)

    monkeypatch.setenv("CORE_API_TOKEN_BUSCA", token)
    with pytest.raises(RuntimeError, match="CORE_API_TOKEN_BUSCA"):
        criar_app()
