import os

import pytest
from agent.atendente import ErroDeBusca
from agent.llm import SEM_RESPOSTA, ErroDoLLM, Fonte, LLMFalso
from agent.servico import criar_app
from fastapi.testclient import TestClient

FONTES = [
    Fonte("## Horário\n\nAbrimos das 9h às 19h.", "faq.md", 0.6),
    Fonte("## Preços\n\nCorte: R$ 80.", "faq.md", 0.05),
]


def _da_equipe() -> dict[str, str]:
    """O cabeçalho de quem usa as rotas da equipe (o token vem do ambiente de teste)."""
    return {"Authorization": f"Bearer {os.environ['AGENT_TOKEN']}"}


def _api(buscar, llm=None, monkeypatch=None):
    app = criar_app(buscar, llm or LLMFalso())
    return TestClient(app, base_url="http://localhost", headers=_da_equipe())


async def _encontra(pergunta, k):
    return FONTES[:k]


async def _nada(pergunta, k):
    return []


def test_responde_com_o_texto_e_so_as_fontes_acima_do_corte():
    resposta = _api(_encontra).post("/perguntas", json={"pergunta": "Que horas abrem?"})

    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["texto"] == "Abrimos das 9h às 19h. [faq.md]"
    assert corpo["respondeu"] is True
    assert [f["score"] for f in corpo["fontes"]] == [0.6]


def test_sem_trecho_relevante_diz_que_nao_encontrou_sem_chamar_o_modelo():
    class ModeloQueNaoPodeSerChamado:
        def responder(self, pergunta, fontes):
            raise AssertionError("o modelo não deveria ser chamado")

    resposta = _api(_nada, ModeloQueNaoPodeSerChamado()).post("/perguntas", json={"pergunta": "oi"})

    assert resposta.json() == {"texto": SEM_RESPOSTA, "fontes": [], "respondeu": False}


def test_falha_da_busca_ou_do_modelo_vira_503_com_mensagem_para_a_pessoa():
    async def busca_fora(pergunta, k):
        raise ErroDeBusca("Não consegui falar com o servidor MCP (ConnectError). Ele está no ar?")

    class ModeloFora:
        def responder(self, pergunta, fontes):
            raise ErroDoLLM("Chave da Anthropic inválida. Confira ANTHROPIC_API_KEY.")

    sem_busca = _api(busca_fora).post("/perguntas", json={"pergunta": "oi"})
    sem_modelo = _api(_encontra, ModeloFora()).post("/perguntas", json={"pergunta": "oi"})

    assert (sem_busca.status_code, sem_modelo.status_code) == (503, 503)
    assert "servidor MCP" in sem_busca.json()["detail"]
    assert "Chave da Anthropic inválida" in sem_modelo.json()["detail"]


@pytest.mark.parametrize(
    "corpo", [{}, {"pergunta": ""}, {"pergunta": "x" * 501}, {"pergunta": "oi", "k": 99}]
)
def test_entrada_invalida_e_recusada(corpo):
    assert _api(_encontra).post("/perguntas", json=corpo).status_code == 422


def test_host_desconhecido_e_recusado_e_health_responde():
    api = _api(_encontra)

    assert api.get("/health").json() == {"status": "ok"}
    assert api.get("/health", headers={"host": "malicioso.example"}).status_code == 400


# --- Conversas do WhatsApp, para a equipe ---


def _com_conversa(canal=None):
    """Uma API com uma conversa já transferida para a equipe."""
    import anyio
    from agent.atendimento import Atendimento
    from agent.canal import CanalFalso, Recebida
    from agent.conversas_memoria import ConversasMemoria

    canal = canal or CanalFalso()
    atendimento = Atendimento(ConversasMemoria(), canal, _encontra, LLMFalso())
    for numero, texto in enumerate(["Que horas abrem?", "atendente"]):
        recebida = Recebida(f"wamid.{numero}", "5511999991234", texto)
        anyio.run(atendimento.receber, recebida)
    app = criar_app(_encontra, LLMFalso(), atendimento)
    api = TestClient(app, base_url="http://localhost", headers=_da_equipe())
    [conversa] = api.get("/conversas").json()["conversas"]
    return api, conversa, canal


def test_lista_de_conversas_traz_resumo_com_o_telefone_mascarado():
    api, conversa, _ = _com_conversa()

    assert conversa["telefone"] == "•••••••••1234"
    assert conversa["situacao"] == "aguardando_humano"
    assert conversa["mensagens"] == 5
    assert conversa["ultima_mensagem"]["autor"] == "sistema"
    assert "5511999991234" not in api.get("/conversas").text


def test_conversa_inteira_traz_as_mensagens_em_ordem_com_as_fontes():
    api, conversa, _ = _com_conversa()

    corpo = api.get(f"/conversas/{conversa['id']}").json()

    assert [m["autor"] for m in corpo["mensagens"]] == [
        "cliente",
        "sistema",
        "agente",
        "cliente",
        "sistema",
    ]
    assert corpo["mensagens"][2]["fontes"][0]["documento"] == "faq.md"
    assert "5511999991234" not in str(corpo)


def test_equipe_responde_e_depois_devolve_ao_atendente_virtual():
    api, conversa, canal = _com_conversa()
    id = conversa["id"]

    resposta = api.post(f"/conversas/{id}/mensagens", json={"texto": "  Oi, aqui é a Ana.  "})

    assert resposta.status_code == 201
    assert (resposta.json()["autor"], resposta.json()["texto"]) == ("humano", "Oi, aqui é a Ana.")
    assert canal.enviadas[-1] == ("5511999991234", "Oi, aqui é a Ana.")
    assert api.get(f"/conversas/{id}").json()["situacao"] == "com_humano"

    devolvida = api.post(f"/conversas/{id}/devolver")

    assert (devolvida.status_code, devolvida.json()["situacao"]) == (200, "com_agente")


def test_recusa_do_whatsapp_ao_enviar_vira_502_com_a_explicacao():
    from agent.canal import CanalFalso, ErroDeCanal

    class CanalQueRecusa(CanalFalso):
        recusar = False

        async def enviar(self, telefone, texto):
            if self.recusar:
                raise ErroDeCanal("Essa conversa passou do prazo.")
            await super().enviar(telefone, texto)

    api, conversa, canal = _com_conversa(CanalQueRecusa())
    canal.recusar = True

    resposta = api.post(f"/conversas/{conversa['id']}/mensagens", json={"texto": "Oi"})

    assert (resposta.status_code, resposta.json()["detail"]) == (
        502,
        "Essa conversa passou do prazo.",
    )


def test_apagar_conversa_elimina_tudo():
    api, conversa, _ = _com_conversa()

    assert api.delete(f"/conversas/{conversa['id']}").status_code == 204
    assert api.get("/conversas").json() == {"conversas": []}
    assert api.delete(f"/conversas/{conversa['id']}").status_code == 404


def test_conversa_inexistente_e_404_com_mensagem_e_resposta_vazia_e_422():
    api, conversa, _ = _com_conversa()
    inexistente = "00000000-0000-4000-8000-000000000000"

    for resposta in [
        api.get(f"/conversas/{inexistente}"),
        api.post(f"/conversas/{inexistente}/mensagens", json={"texto": "oi"}),
        api.post(f"/conversas/{inexistente}/devolver"),
        api.get("/conversas/nao-e-uuid"),
    ]:
        assert (resposta.status_code, resposta.json()["detail"]) == (
            404,
            "Conversa não encontrada.",
        )
    for corpo in [{}, {"texto": ""}, {"texto": "   "}, {"texto": "x" * 4097}]:
        assert api.post(f"/conversas/{conversa['id']}/mensagens", json=corpo).status_code == 422
