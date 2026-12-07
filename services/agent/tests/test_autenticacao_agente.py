"""Rotas da equipe: sem o token nada passa, nem chega ao atendimento (ADR 0011)."""

import logging
from uuid import uuid4

import pytest
from agent.autenticacao import token_da_equipe
from agent.config import WhatsApp
from agent.llm import LLMFalso
from agent.servico import criar_app
from agent.whatsapp import criar_app as criar_webhook
from fastapi.testclient import TestClient

CONVERSA = f"/conversas/{uuid4()}"
ROTAS = [
    ("POST", "/perguntas"),
    ("GET", "/conversas"),
    ("GET", CONVERSA),
    ("POST", f"{CONVERSA}/mensagens"),
    ("POST", f"{CONVERSA}/devolver"),
    ("DELETE", CONVERSA),
    ("GET", "/docs"),
    ("GET", "/openapi.json"),
    ("GET", "/rota-que-nao-existe"),
]


class NadaPodeSerChamado:
    """Atendimento, busca e modelo ao mesmo tempo: qualquer uso é falha do teste."""

    def __getattr__(self, nome):
        raise AssertionError(f"quem não tem token não pode chegar a {nome}")

    async def __call__(self, *_, **__):
        raise AssertionError("quem não tem token não pode chegar à busca")


@pytest.fixture
def servico():
    """O serviço de verdade, com tudo atrás dele proibido de ser chamado."""
    fechado = NadaPodeSerChamado()
    return TestClient(criar_app(fechado, LLMFalso(), fechado), base_url="http://localhost")


@pytest.mark.parametrize(("metodo", "caminho"), ROTAS)
def test_sem_token_nenhuma_rota_responde(servico, metodo, caminho):
    resposta = servico.request(metodo, caminho, json={"pergunta": "oi", "texto": "oi"})

    assert resposta.status_code == 401
    assert resposta.headers["www-authenticate"] == "Bearer"
    assert resposta.json() == {"detail": "Token ausente ou inválido."}


def test_health_continua_aberto(servico):
    assert servico.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize(
    "cabecalho",
    ["Bearer token-errado-token-errado-token-errado", "Bearer ", "Basic YWRtaW46YWRtaW4=", ""],
)
def test_token_errado_ou_mal_formado_e_recusado(servico, cabecalho):
    assert servico.get("/conversas", headers={"Authorization": cabecalho}).status_code == 401


def test_token_quase_certo_e_recusado(servico, tokens_de_teste):
    certo = tokens_de_teste["equipe"]

    for token in (certo[:-1], certo + "x", f" {certo}"):
        cabecalho = {"Authorization": f"Bearer {token}"}
        assert servico.get("/conversas", headers=cabecalho).status_code == 401


def test_tokens_dos_outros_servicos_nao_abrem_as_rotas_da_equipe(
    servico, como_admin, como_busca, como_atendente
):
    for cabecalho in (como_admin, como_busca, como_atendente):
        assert servico.get("/conversas", headers=cabecalho).status_code == 401


def test_host_e_conferido_antes_do_token(servico, como_equipe):
    resposta = servico.get("/conversas", headers=como_equipe | {"host": "malicioso.example"})

    assert resposta.status_code == 400


def test_log_da_recusa_nao_traz_token_nem_a_mensagem(servico, caplog):
    caplog.set_level(logging.WARNING, logger="agent")
    enviado = "token-do-invasor-token-do-invasor-1234"

    servico.post(
        "/perguntas",
        json={"pergunta": "meu cpf é 123.456.789-00"},
        headers={"Authorization": f"Bearer {enviado}"},
    )

    assert "Recusado sem token válido" in caplog.text
    assert enviado not in caplog.text and "cpf" not in caplog.text


@pytest.mark.parametrize("token", ["", "curto", "t" * 31 + " ", "ç" * 40, "t" * 39 + "\n"])
def test_sem_token_valido_o_servico_nao_sobe(token, monkeypatch):
    with pytest.raises(RuntimeError, match="AGENT_TOKEN") as erro:
        token_da_equipe({"AGENT_TOKEN": token})
    assert token.strip() == "" or token not in str(erro.value)

    monkeypatch.setenv("AGENT_TOKEN", token)
    with pytest.raises(RuntimeError, match="AGENT_TOKEN"):
        criar_app(NadaPodeSerChamado(), LLMFalso(), NadaPodeSerChamado())


def test_token_igual_ao_do_servidor_mcp_e_recusado(tokens_de_teste):
    """O webhook, exposto à internet, conhece o token do servidor MCP: ele não abre conversas."""
    mcp = tokens_de_teste["mcp"]

    with pytest.raises(RuntimeError, match="não pode ser igual") as erro:
        token_da_equipe({"AGENT_TOKEN": mcp, "MCP_SERVER_TOKEN": mcp})
    assert mcp not in str(erro.value)


def test_webhook_sobe_sem_o_token_da_equipe(monkeypatch):
    """O contêiner do webhook não recebe o AGENT_TOKEN, e não pode depender dele."""
    monkeypatch.delenv("AGENT_TOKEN")
    whatsapp = WhatsApp("106540352242922", "token", "segredo", "verificacao-de-teste", "v23.0")

    webhook = TestClient(criar_webhook(NadaPodeSerChamado(), whatsapp))

    assert webhook.get("/health").json() == {"status": "ok"}
