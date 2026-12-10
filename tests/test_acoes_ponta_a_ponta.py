"""Uma ação pela conversa, de ponta a ponta (ADR 0012).

O cliente pergunta o horário, pede para agendar e confirma pelo webhook do WhatsApp. A busca
passa pelo servidor MCP e pelo core-api de verdade. A agenda é instalada no mesmo servidor MCP:
a falsa (agenda_falsa.py) no primeiro teste e a do servidor MCP de verdade (catálogo de
exemplos/servicos.toml, guardada em memória) nos outros, para que um desencontro de contrato
entre o agente e o servidor quebre aqui. A equipe vê o registro da ação pelo serviço do agente.
"""

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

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
from mcp_server import ferramentas_agenda, ferramentas_cobranca
from mcp_server.agenda import Agenda, AgendaMemoria, Limites
from mcp_server.catalogo import ler_catalogo
from mcp_server.cobranca import Cobrancas, PagamentoFalso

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
    def __init__(
        self,
        sistema,
        conversas,
        como_equipe,
        agenda_real: bool = False,
        cobranca_real: bool = False,
    ) -> None:
        self.canal = CanalFalso()
        relogio = Relogio()
        if agenda_real:
            catalogo = ler_catalogo(EXEMPLOS / "servicos.toml")
            fuso = ZoneInfo("America/Sao_Paulo")
            self.armazem = AgendaMemoria()
            self.agenda = Agenda(catalogo, self.armazem, fuso, Limites(), lambda: relogio.agora)
            ferramentas_agenda.registrar(sistema.mcp, self.agenda)
            if cobranca_real:  # a cobrança do servidor MCP (#59), com o provedor falso
                segredo = secrets.token_urlsafe(32)  # da notificação, que aqui não é usada
                self.cobrancas = Cobrancas(self.agenda, self.armazem, PagamentoFalso(), segredo)
                ferramentas_cobranca.registrar(sistema.mcp, self.cobrancas)
        else:
            self.agenda = AgendaFalsa()
            self.agenda.instalar(sistema.mcp)  # as ferramentas de agenda no servidor MCP
        atendimento = Atendimento(
            conversas,
            self.canal,
            sistema.buscar,
            LLMFalso(),
            Regras(limite_por_minuto=50),
            relogio,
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


def _conversas(request):
    if "postgres" in request.node.name:
        conversas = ConversasPostgres(request.getfixturevalue("url_postgres_limpo"))
        conversas.preparar()
        return conversas
    return ConversasMemoria()


@pytest.fixture
def salao(sistema, request, como_equipe) -> Salao:
    ingerir(EXEMPLOS / "faq-salao.md", "publico", sistema.core_api)
    return Salao(sistema, _conversas(request), como_equipe)


@pytest.fixture
def salao_real(sistema, request, como_equipe) -> Salao:
    """O salão com a agenda do servidor MCP de verdade (a do PR #54), em memória."""
    ingerir(EXEMPLOS / "faq-salao.md", "publico", sistema.core_api)
    return Salao(sistema, _conversas(request), como_equipe, agenda_real=True)


@pytest.fixture
def salao_com_cobranca(sistema, request, como_equipe) -> Salao:
    """A agenda e a cobrança do servidor MCP de verdade (PRs #54 e #59), em memória."""
    ingerir(EXEMPLOS / "faq-salao.md", "publico", sistema.core_api)
    return Salao(sistema, _conversas(request), como_equipe, agenda_real=True, cobranca_real=True)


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


# --- Contra a agenda do servidor MCP de verdade ---

RESPONDA = "Responda SIM para confirmar ou NÃO para desistir."


def _livres(*horas: str) -> str:
    return "Horários livres para Corte masculino em 28/11/2026: " + ", ".join(horas) + "."


# Corte masculino leva 30 minutos e o salão abre às 9h: o LLM falso mostra os 12 primeiros.
MANHA = ("09:00", "09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30")


def test_agenda_real_pergunta_qual_marca_lista_recusa_e_cancela(salao_real):
    salao = salao_real

    # "corte" não é nome do catálogo: o atendente pergunta qual deles (depois do aviso).
    _, pergunta = salao.cliente("Quero agendar um corte amanhã às 14h")
    assert pergunta == "Temos Corte feminino, Corte masculino e Corte infantil. Qual deles?"
    assert salao.cliente("corte masculino amanhã às 14h") == [
        f"Confirma Corte masculino em 28/11/2026 às 14:00? {RESPONDA}"
    ]
    assert salao.cliente("Sim") == [
        "Pronto! Seu horário de Corte masculino ficou marcado para 28/11/2026 às 14:00."
    ]

    [conversa] = salao.equipe.get("/conversas").json()["conversas"]
    [marcado] = salao.agenda.agendamentos(conversa["id"])  # o cliente é o id da conversa
    assert (marcado.cliente, marcado.servico) == (conversa["id"], "Corte masculino")
    historico = salao.equipe.get(f"/conversas/{conversa['id']}").json()["mensagens"]
    registro = historico[-2]
    assert registro["autor"] == "sistema"
    assert registro["texto"].startswith(
        "Ação agendar (servico=Corte masculino, inicio=2026-11-28T14:00) confirmada em "
    )
    assert f"concluída (agendamento {marcado.id})" in registro["texto"]
    assert TELEFONE not in json.dumps(historico)

    assert salao.cliente("Quais são meus agendamentos?") == [
        f"Seus agendamentos: Corte masculino em 28/11/2026 às 14:00 (código {marcado.id})."
    ]
    assert salao.cliente("Tem horário livre para corte masculino amanhã?") == [
        _livres(*MANHA, "14:30", "15:00")
    ]

    # Escova (45 min) às 14h bate no corte: recusa com os livres, sem pergunta nem pendência.
    [recusa] = salao.cliente("Quero agendar uma escova amanhã às 14h")
    assert recusa.startswith("Esse horário não está livre. Livres nesse dia: 09:00, 09:30, ")
    assert "13:30" not in recusa and "14:00" not in recusa and "14:30" in recusa
    assert len(salao.agenda.agendamentos(conversa["id"])) == 1

    # Serviço que não existe: lista o catálogo.
    nomes = [servico.nome for servico in salao.agenda.catalogo.servicos]
    assert salao.cliente("Quero agendar uma massagem amanhã às 14h") == [
        f"Os serviços que agendo por aqui são: {', '.join(nomes[:-1])} e {nomes[-1]}. Qual deles?"
    ]

    assert salao.cliente("Quero cancelar meu agendamento") == [
        f"Confirma o cancelamento de Corte masculino de 28/11/2026 às 14:00? {RESPONDA}"
    ]
    assert salao.agenda.agendamentos(conversa["id"]) != []  # nada antes do "sim"
    assert salao.cliente("Sim") == ["Pronto, o agendamento foi cancelado."]
    assert salao.agenda.agendamentos(conversa["id"]) == []
    assert salao.cliente("Tem horário livre para corte masculino amanhã?") == [
        _livres(*MANHA, "14:00", "14:30")
    ]

    historico = salao.equipe.get(f"/conversas/{conversa['id']}").json()["mensagens"]
    registros = [m["texto"] for m in historico if m["autor"] == "sistema"]
    assert any(
        texto.startswith(f"Ação cancelar_agendamento (agendamento={marcado.id}) confirmada em ")
        and "concluída (agendamento " in texto
        for texto in registros
    )


# --- Dúvida sobre pagamento com as ferramentas de cobrança montadas (#65) ---


@pytest.mark.parametrize("frase", ["Quais as formas de pagamento?", "Vocês aceitam pix?"])
def test_duvida_sobre_pagamento_responde_pela_faq_e_nao_gera_cobranca(salao, frase):
    salao.cliente("Oi")
    [conversa] = salao.equipe.get("/conversas").json()["conversas"]
    salao.agenda.marcar(conversa["id"], "Corte masculino", "2026-11-28T14:00")

    [resposta] = salao.cliente(frase)

    assert "Aceitamos Pix, dinheiro e cartão" in resposta
    assert salao.agenda.acoes() == []
    salao.cliente("sim")  # sem pendência, "sim" não executa nada
    assert salao.agenda.acoes() == []


# --- Cobrança de verdade do servidor MCP (#59) ---


def test_cobranca_real_paga_pelo_pix_e_cancelamento_vai_para_a_equipe(salao_com_cobranca):
    salao = salao_com_cobranca
    _, faq = salao.cliente("Vocês aceitam pix?")
    assert faq.startswith("Aceitamos Pix, dinheiro e cartão")

    assert salao.cliente("Quero agendar um corte masculino amanhã às 14h") == [
        f"Confirma Corte masculino em 28/11/2026 às 14:00? {RESPONDA}"
    ]
    salao.cliente("Sim")
    [conversa] = salao.equipe.get("/conversas").json()["conversas"]

    pergunta = (
        "Posso gerar o Pix de R$ 45,00 para pagar Corte masculino de 28/11/2026 às 14:00? "
        f"{RESPONDA}"
    )
    assert salao.cliente("Quero pagar") == [pergunta]
    assert salao.cobrancas.do_cliente(conversa["id"]) == []  # nada antes do "sim"

    [codigo] = salao.cliente("Sim")
    [cobranca] = salao.cobrancas.do_cliente(conversa["id"])
    pix = cobranca.pix_copia_e_cola
    assert codigo == f"Pronto! Para pagar R$ 45,00, use este Pix copia e cola:\n{pix}"

    # Pedir de novo devolve a mesma cobrança e o mesmo código.
    assert salao.cliente("Quero pagar") == [pergunta]
    assert salao.cliente("Sim") == [codigo]
    assert [c.id for c in salao.cobrancas.do_cliente(conversa["id"])] == [cobranca.id]

    # O código não fica no histórico nem sai pela rota da equipe.
    historico = salao.equipe.get(f"/conversas/{conversa['id']}").json()["mensagens"]
    textos = [mensagem["texto"] for mensagem in historico]
    assert not any(pix in texto for texto in textos)
    assert any("[código Pix enviado ao cliente; não fica guardado]" in t for t in textos)
    agenda = salao.equipe.get(f"/conversas/{conversa['id']}/agenda")
    assert agenda.status_code == 200 and pix not in agenda.text
    [vista] = agenda.json()["cobrancas"]
    assert (vista["valor_centavos"], vista["situacao"]) == (4500, "pendente")

    # A notificação do provedor chega: a cobrança fica paga.
    salao.armazem.registrar_pagamento(cobranca.id, None, salao.agenda.agora())
    assert salao.cliente("Meu pagamento caiu?") == [
        "Suas cobranças: Corte masculino, R$ 45,00: paga."
    ]
    assert salao.cliente("Quero pagar") == ["Este agendamento já está pago."]

    # Cancelar o horário pago avisa da devolução e passa a conversa à equipe.
    assert salao.cliente("Quero cancelar meu agendamento") == [
        "Confirma o cancelamento de Corte masculino de 28/11/2026 às 14:00? Esse horário já "
        f"está pago; a equipe combina a devolução com você. {RESPONDA}"
    ]
    assert salao.cliente("Sim") == [
        "Pronto, o agendamento foi cancelado. Como ele já estava pago (R$ 45,00), chamei uma "
        "pessoa da equipe para combinar a devolução com você. Ela responde por aqui assim que "
        "puder."
    ]
    mensagens = salao.equipe.get(f"/conversas/{conversa['id']}").json()["mensagens"]
    assert mensagens[-2]["autor"] == "sistema"
    assert mensagens[-2]["texto"].endswith(f"; cobrança paga {cobranca.id}: devolução a combinar.")
    [conversa] = salao.equipe.get("/conversas").json()["conversas"]
    assert conversa["situacao"] == "aguardando_humano"

    agenda = salao.equipe.get(f"/conversas/{conversa['id']}/agenda").json()
    assert agenda["agendamentos"] == []
    [vista] = agenda["cobrancas"]
    assert (vista["id"], vista["situacao"]) == (cobranca.id, "paga")
