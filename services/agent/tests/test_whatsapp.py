import json

import pytest
from agent.atendimento import Atendimento, Regras
from agent.canal import CanalFalso
from agent.cli import ErroDeUso
from agent.config import WhatsApp
from agent.conversas_memoria import ConversasMemoria
from agent.llm import Fonte, LLMFalso
from agent.whatsapp import CORPO_MAXIMO, criar_app
from fastapi.testclient import TestClient

from .test_canal import NUMERO_ID, assinar, notificacao, texto

SEGREDO = "segredo-do-app-de-teste"
VERIFICACAO = "token-de-verificacao-de-teste"
WHATSAPP = WhatsApp(NUMERO_ID, "token-de-teste", SEGREDO, VERIFICACAO, "v23.0")


async def _buscar(pergunta, k):
    return [Fonte("## Horário\n\nAbrimos das 9h às 19h.", "faq.md", 0.6)]


@pytest.fixture
def canal() -> CanalFalso:
    return CanalFalso()


@pytest.fixture
def api(canal) -> TestClient:
    atendimento = Atendimento(ConversasMemoria(), canal, _buscar, LLMFalso(), Regras())
    return TestClient(criar_app(atendimento, WHATSAPP))


def _entregar(api: TestClient, dados, segredo=SEGREDO):
    corpo = json.dumps(dados).encode()
    cabecalhos = {"x-hub-signature-256": assinar(segredo, corpo)}
    return api.post("/webhook", content=corpo, headers=cabecalhos)


def test_verificacao_devolve_o_desafio_como_texto_puro(api):
    parametros = {
        "hub.mode": "subscribe",
        "hub.verify_token": VERIFICACAO,
        "hub.challenge": "<b>1158201444</b>",
    }

    resposta = api.get("/webhook", params=parametros)

    assert (resposta.status_code, resposta.text) == (200, "<b>1158201444</b>")
    assert resposta.headers["content-type"].startswith("text/plain")


@pytest.mark.parametrize(
    "parametros",
    [
        {},
        {"hub.mode": "subscribe", "hub.verify_token": "errado", "hub.challenge": "1"},
        {"hub.mode": "outro", "hub.verify_token": VERIFICACAO, "hub.challenge": "1"},
    ],
)
def test_verificacao_com_token_ou_modo_errado_e_recusada(api, parametros):
    assert api.get("/webhook", params=parametros).status_code == 403


def test_mensagem_assinada_e_respondida_pelo_canal(api, canal):
    resposta = _entregar(api, notificacao(texto("Que horas abrem?")))

    assert resposta.status_code == 200
    assert [para for para, _ in canal.enviadas] == ["5511999990001"] * 2
    assert canal.enviadas[-1][1] == "Abrimos das 9h às 19h."


def test_entrega_repetida_da_meta_nao_responde_duas_vezes(api, canal):
    _entregar(api, notificacao(texto("Que horas abrem?")))
    enviadas = len(canal.enviadas)

    assert _entregar(api, notificacao(texto("Que horas abrem?"))).status_code == 200
    assert len(canal.enviadas) == enviadas


def test_sem_assinatura_ou_com_assinatura_errada_nada_e_processado(api, canal):
    corpo = json.dumps(notificacao(texto("Que horas abrem?"))).encode()

    assert api.post("/webhook", content=corpo).status_code == 403
    assert _entregar(api, notificacao(texto("oi")), segredo="outro").status_code == 403
    assert len(canal.enviadas) == 0


def test_corpo_que_nao_e_json_ou_grande_demais_e_recusado(api, canal):
    lixo = b"isto nao e json"
    assinado = {"x-hub-signature-256": assinar(SEGREDO, lixo)}
    enorme = b"x" * (CORPO_MAXIMO + 1)

    assert api.post("/webhook", content=lixo, headers=assinado).status_code == 400
    assert api.post("/webhook", content=enorme).status_code == 413
    assert len(canal.enviadas) == 0


def test_falha_ao_atender_nao_derruba_o_webhook_nem_vaza_no_log(canal, caplog):
    async def busca_que_quebra(pergunta, k):
        raise RuntimeError("falha com o texto: Que horas abrem? de 5511999990001")

    atendimento = Atendimento(ConversasMemoria(), canal, busca_que_quebra, LLMFalso(), Regras())
    api = TestClient(criar_app(atendimento, WHATSAPP))

    assert _entregar(api, notificacao(texto("Que horas abrem?"))).status_code == 200
    assert "RuntimeError" in caplog.text
    assert "5511999990001" not in caplog.text and "Que horas abrem" not in caplog.text


def test_so_o_webhook_fica_exposto(api):
    assert api.get("/health").json() == {"status": "ok"}
    for caminho in ["/docs", "/openapi.json", "/conversas", "/perguntas"]:
        assert api.get(caminho).status_code == 404


def test_sem_credenciais_o_webhook_nao_sobe(monkeypatch):
    monkeypatch.delenv("WHATSAPP_PROVIDER", raising=False)

    with pytest.raises(ErroDeUso, match="WHATSAPP_PROVIDER=meta"):
        criar_app()
