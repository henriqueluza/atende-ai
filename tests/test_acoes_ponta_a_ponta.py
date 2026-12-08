"""Uma ação pela conversa, de ponta a ponta (ADR 0012).

O cliente pergunta o horário, pede para agendar e confirma pelo webhook do WhatsApp. A busca
passa pelo servidor MCP e pelo core-api de verdade; a agenda é a falsa (agenda_falsa.py),
instalada no mesmo servidor MCP. A equipe vê o registro da ação pelo serviço do agente.
"""

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from agenda_falsa import AgendaFalsa
from agent.atendente import ferramentas_por_mcp
from agent.atendimento import Atendimento, Regras
from agent.canal import CanalFalso
from agent.cli import ingerir
from agent.config import WhatsApp
from agent.conversas_memoria import ConversasMemoria
from agent.conversas_postgres import ConversasPostgres
from agent.llm import LLMFalso
from agent.servico import criar_app as criar_servico
from agent.whatsapp import criar_app as criar_webhook
from fastapi.testclient import TestClient

EXEMPLOS = Path(__file__).parent.parent / "exemplos"
WHATSAPP = WhatsApp("106540352242922", "token", "segredo-de-teste", "verificacao-de-teste", "v23.0")
TELEFONE = "5511999994321"


class Relogio:
    """27/11/2026, 9h em São Paulo: "amanhã" é 28/11/2026."""

    def __init__(self) -> None:
        self.agora = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.agora += timedelta(seconds=1)
        return self.agora


class Salao:
    def __init__(self, sistema, conversas, como_equipe) -> None:
        self.canal = CanalFalso()
        self.agenda = AgendaFalsa()
        self.agenda.instalar(sistema.mcp)  # as ferramentas de agenda no servidor MCP de verdade
        atendimento = Atendimento(
            conversas,
            self.canal,
            sistema.buscar,
            LLMFalso(),
            Regras(limite_por_minuto=50),
            Relogio(),
            ferramentas=ferramentas_por_mcp(sistema.mcp),
        )
        self.webhook = TestClient(criar_webhook(atendimento, WHATSAPP))
        self.equipe = TestClient(
            criar_servico(sistema.buscar, LLMFalso(), atendimento),
            base_url="http://localhost",
            headers=como_equipe,
        )
        self._numero = 0

    def cliente(self, texto: str) -> list[str]:
        """Entrega a mensagem como a Meta faz e devolve o que o cliente recebeu de volta."""
        self._numero += 1
        mensagem = {
            "from": TELEFONE,
            "id": f"wamid.{self._numero}",
            "type": "text",
            "text": {"body": texto},
        }
        valor = {"metadata": {"phone_number_id": WHATSAPP.numero_id}, "messages": [mensagem]}
        corpo = json.dumps({"entry": [{"changes": [{"value": valor}]}]}).encode()
        assinatura = hmac.new(WHATSAPP.segredo_do_app.encode(), corpo, hashlib.sha256).hexdigest()
        self.canal.enviadas.clear()
        resposta = self.webhook.post(
            "/webhook", content=corpo, headers={"x-hub-signature-256": f"sha256={assinatura}"}
        )
        assert resposta.status_code == 200
        return [texto for _, texto in self.canal.enviadas]


@pytest.fixture
def salao(sistema, request, como_equipe) -> Salao:
    if "postgres" in request.node.name:
        conversas = ConversasPostgres(request.getfixturevalue("url_postgres_limpo"))
        conversas.preparar()
    else:
        conversas = ConversasMemoria()
    ingerir(EXEMPLOS / "faq-salao.md", "publico", sistema.core_api)
    return Salao(sistema, conversas, como_equipe)


def test_cliente_pergunta_horario_agenda_confirma_e_a_equipe_ve_o_registro(salao):
    _, funcionamento = salao.cliente("Qual o horário de funcionamento?")
    assert "terça a sábado, das 9h às 19h" in funcionamento

    # "corte" não é um nome do catálogo: o atendente pergunta qual e a resposta continua.
    assert salao.cliente("Tem horário livre para corte amanhã?") == [
        "Temos Corte feminino, Corte masculino e Corte infantil. Qual deles?"
    ]
    assert salao.cliente("Corte masculino amanhã") == [
        "Horários livres para Corte masculino em 28/11/2026: 09:00, 10:00, 14:00."
    ]
    assert salao.cliente("Quero agendar um corte masculino amanhã às 14h") == [
        "Confirma Corte masculino em 28/11/2026 às 14:00? "
        "Responda SIM para confirmar ou NÃO para desistir."
    ]
    assert salao.agenda.acoes() == []  # nada acontece antes do "sim"

    assert salao.cliente("Sim") == [
        "Pronto! Seu horário de Corte masculino ficou marcado para 28/11/2026 às 14:00."
    ]

    [conversa] = salao.equipe.get("/conversas").json()["conversas"]
    [(nome, argumentos)] = salao.agenda.acoes()
    assert nome == "agendar" and argumentos["cliente"] == conversa["id"]
    historico = salao.equipe.get(f"/conversas/{conversa['id']}").json()["mensagens"]
    registro = historico[-2]
    assert registro["autor"] == "sistema"
    assert registro["texto"].startswith(
        "Ação agendar (servico=Corte masculino, inicio=2026-11-28T14:00)"
    )
    assert "concluída (agendamento " in registro["texto"]
    assert TELEFONE not in json.dumps(historico)

    assert salao.cliente("Tem horário livre para corte masculino amanhã?") == [
        "Horários livres para Corte masculino em 28/11/2026: 09:00, 10:00."
    ]
