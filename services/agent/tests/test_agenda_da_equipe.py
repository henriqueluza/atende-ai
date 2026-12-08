"""GET /conversas/{id}/agenda: os horários e as cobranças da conversa, para a equipe (#60).

O contrato foi combinado com o aplicativo: não mude sem combinar com quem faz a tela.
"""

import json
import logging
import os
import uuid

import anyio
import pytest
from agenda_falsa import TODAS
from agent import agenda_da_equipe, servico
from agent.atendente import ferramentas_por_mcp
from agent.llm import LLMFalso
from agent.servico import criar_app as criar_servico
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from .test_acoes import AMANHA, Cenario

pytestmark = pytest.mark.anyio

INDISPONIVEL = {"detail": "Agenda indisponível no momento."}


def _equipe(atendimento, token=None) -> TestClient:
    cabecalhos = {"Authorization": f"Bearer {token or os.environ['AGENT_TOKEN']}"}
    app = criar_servico(_sem_busca, LLMFalso(), atendimento)
    return TestClient(app, base_url="http://localhost", headers=cabecalhos)


async def _sem_busca(pergunta, k):
    return []


@pytest.fixture
def cenario(conversas) -> Cenario:
    return Cenario(conversas, ferramentas=TODAS)


async def _com_horario_e_cobranca(cenario) -> tuple[str, str]:
    await cenario.cliente("Oi")
    meu = cenario.agenda.marcar(cenario.conversa.id, "Corte masculino", f"{AMANHA}T14:00")
    cobranca = cenario.agenda._gerar(cenario.conversa.id, meu)["id"]
    return meu, cobranca


async def test_equipe_ve_horarios_e_cobrancas_sem_o_codigo_de_pagamento(cenario):
    meu, cobranca = await _com_horario_e_cobranca(cenario)
    cenario.agenda.chamadas.clear()

    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert resposta.status_code == 200
    assert resposta.json() == {
        "disponivel": True,
        "agendamentos": [
            {
                "id": meu,
                "servico": "Corte masculino",
                "inicio": f"{AMANHA}T14:00",
                "fim": f"{AMANHA}T14:30",
                "situacao": "marcado",
            }
        ],
        "cobrancas": [
            {
                "id": cobranca,
                "agendamento": meu,
                "servico": "Corte masculino",
                "valor_centavos": 4500,
                "situacao": "pendente",
                "inicio": f"{AMANHA}T14:00",
                "agendamento_situacao": "marcado",
            }
        ],
    }
    assert "PIX" not in resposta.text and "pix" not in resposta.text
    # O único cliente consultado é o id da URL.
    cliente = {"cliente": cenario.conversa.id}
    assert cenario.agenda.chamadas == [
        ("consultar_agendamentos", cliente),
        ("consultar_cobrancas", cliente),
    ]


async def test_sem_token_ou_com_token_errado_e_401(cenario):
    await _com_horario_e_cobranca(cenario)
    cenario.agenda.chamadas.clear()
    caminho = f"/conversas/{cenario.conversa.id}/agenda"

    sem_token = TestClient(criar_servico(_sem_busca, LLMFalso(), cenario.atendimento))
    assert sem_token.get(caminho, headers={"Host": "localhost"}).status_code == 401
    assert _equipe(cenario.atendimento, token="x" * 43).get(caminho).status_code == 401
    assert cenario.agenda.chamadas == []


@pytest.mark.parametrize("id", [str(uuid.uuid4()), "nao-e-uuid", "' OR 1=1 --"])
async def test_conversa_que_nao_existe_e_404_sem_chamar_o_servidor(cenario, id):
    await _com_horario_e_cobranca(cenario)
    cenario.agenda.chamadas.clear()

    resposta = _equipe(cenario.atendimento).get(f"/conversas/{id}/agenda")

    assert resposta.status_code == 404
    assert resposta.json() == {"detail": "Conversa não encontrada."}
    assert cenario.agenda.chamadas == []


async def test_nao_mostra_horario_nem_cobranca_de_outra_conversa(conversas):
    minha = Cenario(conversas, ferramentas=TODAS, telefone="5511900000021")
    outra = Cenario(conversas, ferramentas=TODAS, telefone="5511900000022")
    outra.agenda = minha.agenda  # o mesmo servidor de ferramentas para as duas
    outra.servidor, outra.ferramentas = minha.servidor, minha.ferramentas
    outra.atendimento = outra.montar(outra.ferramentas)
    meu, _ = await _com_horario_e_cobranca(minha)
    await outra.cliente("Oi")
    alheio = minha.agenda.marcar(outra.conversa.id, "Escova", f"{AMANHA}T09:00")
    minha.agenda._gerar(outra.conversa.id, alheio)

    dados = _equipe(minha.atendimento).get(f"/conversas/{minha.conversa.id}/agenda").json()

    assert [a["id"] for a in dados["agendamentos"]] == [meu]
    assert [c["agendamento"] for c in dados["cobrancas"]] == [meu]
    assert alheio not in json.dumps(dados)


async def test_servidor_sem_agenda_responde_indisponivel_false(conversas):
    cenario = Cenario(conversas, ferramentas=())  # só a busca
    await cenario.cliente("Oi")

    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert resposta.status_code == 200
    assert resposta.json() == {"disponivel": False, "agendamentos": [], "cobrancas": []}


async def test_sem_ferramentas_montadas_responde_disponivel_false(cenario):
    await cenario.cliente("Oi")
    atendimento = cenario.montar(None)

    resposta = _equipe(atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert resposta.json() == {"disponivel": False, "agendamentos": [], "cobrancas": []}


async def test_servidor_com_agenda_e_sem_cobranca(conversas):
    sem_cobranca = tuple(n for n in TODAS if n not in {"gerar_cobranca", "consultar_cobrancas"})
    cenario = Cenario(conversas, ferramentas=sem_cobranca)
    await cenario.cliente("Oi")
    cenario.agenda.marcar(cenario.conversa.id, "Escova", f"{AMANHA}T09:00")

    dados = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda").json()

    assert dados["disponivel"] is True
    assert len(dados["agendamentos"]) == 1
    assert dados["cobrancas"] == []


async def test_horario_cancelado_leva_a_cobranca_pendente_junto(cenario):
    meu, _ = await _com_horario_e_cobranca(cenario)
    await cenario.cliente("Quero cancelar meu horário")
    await cenario.cliente("sim")

    dados = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda").json()

    assert [c["situacao"] for c in dados["cobrancas"]] == ["cancelada"]
    assert dados["agendamentos"] == []  # o servidor só devolve os futuros e marcados
    [cobranca] = dados["cobrancas"]
    assert (cobranca["agendamento"], cobranca["agendamento_situacao"]) == (meu, "cancelado")


async def test_cobranca_paga_de_horario_cancelado_aparece_para_a_equipe(cenario):
    meu, cobranca = await _com_horario_e_cobranca(cenario)
    cenario.agenda.pagar(cobranca)
    await cenario.cliente("Quero cancelar meu horário")
    await cenario.cliente("sim")

    dados = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda").json()

    [vista] = dados["cobrancas"]
    assert (vista["situacao"], vista["agendamento_situacao"]) == ("paga", "cancelado")
    assert vista["inicio"] == f"{AMANHA}T14:00"


COBRANCA_SEM_HORARIO = {
    "id": "c1",
    "agendamento": "a1",
    "servico": "Escova",
    "valor_centavos": 5000,
    "situacao": "paga",
    "pix_copia_e_cola": None,
}


@pytest.mark.parametrize(
    "extra",
    [
        {},  # o servidor ainda não manda (antes da issue #64)
        {"inicio": "amanhã", "agendamento_situacao": "talvez"},
        {"inicio": "2026-11-28T09:00:00-03:00", "agendamento_situacao": None},
        {"inicio": 20261128, "agendamento_situacao": ["marcado"]},
    ],
)
async def test_inicio_e_situacao_do_horario_ausentes_ou_fora_do_contrato_viram_null(
    conversas, extra
):
    cenario = Cenario(conversas, ferramentas=("consultar_agendamentos",))

    @cenario.servidor.tool()
    async def consultar_cobrancas(cliente: str) -> dict:
        return {"cobrancas": [{**COBRANCA_SEM_HORARIO, **extra}]}

    await cenario.cliente("Oi")
    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert resposta.status_code == 200
    [vista] = resposta.json()["cobrancas"]
    assert (vista["inicio"], vista["agendamento_situacao"]) == (None, None)
    assert vista["situacao"] == "paga"


async def test_servidor_fora_do_ar_e_503_generico(cenario, caplog):
    await cenario.cliente("Oi")
    fora = ferramentas_por_mcp("http://127.0.0.1:9/mcp", "x" * 40)
    atendimento = cenario.montar(fora)

    resposta = _equipe(atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert (resposta.status_code, resposta.json()) == (503, INDISPONIVEL)
    assert "127.0.0.1" not in resposta.text
    assert cenario.telefone not in caplog.text


ERRADOS = [
    {"agendamentos": "nenhum"},
    {"agendamentos": [{"id": "a1"}]},
    {
        "agendamentos": [
            {
                "id": "a1",
                "servico": "Escova",
                "inicio": "amanhã",
                "fim": "2026-11-28T10:00",
                "situacao": "marcado",
            }
        ]
    },
    {
        "agendamentos": [
            {
                "id": "a1",
                "servico": "Escova",
                "inicio": "2026-11-28T09:00",
                "fim": "2026-11-28T10:00",
                "situacao": "talvez",
            }
        ]
    },
    {
        "agendamentos": [
            {
                "id": "a1",
                "servico": "Escova",
                "inicio": "2026-11-28T09:00",
                "fim": "2026-11-28T10:00",
                "situacao": ["marcado"],
            }
        ]
    },
]


@pytest.mark.parametrize("devolvido", ERRADOS)
async def test_agendamentos_fora_do_contrato_e_503(conversas, devolvido):
    cenario = Cenario(conversas, ferramentas=("consultar_cobrancas",))

    @cenario.servidor.tool()
    async def consultar_agendamentos(cliente: str) -> dict:
        return devolvido

    await cenario.cliente("Oi")
    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert (resposta.status_code, resposta.json()) == (503, INDISPONIVEL)


async def test_cobrancas_fora_do_contrato_e_503(conversas):
    cenario = Cenario(conversas, ferramentas=("consultar_agendamentos",))

    @cenario.servidor.tool()
    async def consultar_cobrancas(cliente: str) -> dict:
        return {"cobrancas": [{"id": "c1", "valor_centavos": -1}]}

    await cenario.cliente("Oi")
    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert (resposta.status_code, resposta.json()) == (503, INDISPONIVEL)


def _cobranca(numero: int, valor: int = 5000) -> dict:
    return {
        "id": f"c{numero}",
        "agendamento": f"a{numero}",
        "servico": "Escova",
        "valor_centavos": valor,
        "situacao": "pendente",
        "pix_copia_e_cola": None,
    }


def _agendamento(numero: int) -> dict:
    return {
        "id": f"a{numero}",
        "servico": "Escova",
        "inicio": "2026-11-28T09:00",
        "fim": "2026-11-28T09:45",
        "situacao": "marcado",
    }


def _com_respostas(conversas, agendamentos: list, cobrancas: list) -> Cenario:
    cenario = Cenario(conversas, ferramentas=())

    @cenario.servidor.tool()
    async def consultar_agendamentos(cliente: str) -> dict:
        return {"agendamentos": agendamentos}

    @cenario.servidor.tool()
    async def consultar_cobrancas(cliente: str) -> dict:
        return {"cobrancas": cobrancas}

    return cenario


async def test_no_limite_de_itens_e_de_valor_a_agenda_sai_inteira(conversas):
    limite = agenda_da_equipe.MAXIMO_DE_ITENS
    cenario = _com_respostas(
        conversas,
        [_agendamento(n) for n in range(limite)],
        [_cobranca(n, 100_000_000) for n in range(limite)],
    )
    await cenario.cliente("Oi")

    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert resposta.status_code == 200
    corpo = resposta.json()
    assert len(corpo["agendamentos"]) == len(corpo["cobrancas"]) == limite
    assert {c["valor_centavos"] for c in corpo["cobrancas"]} == {100_000_000}


@pytest.mark.parametrize(
    ("agendamentos", "cobrancas"),
    [
        ([_agendamento(n) for n in range(51)], []),
        ([], [_cobranca(n) for n in range(51)]),
        ([], [_cobranca(1, 100_000_001)]),
        ([], [_cobranca(1, 10**40)]),
    ],
    ids=["agendamentos-demais", "cobrancas-demais", "acima-de-1-milhao", "valor-enorme"],
)
async def test_itens_ou_valor_acima_do_teto_e_503(conversas, agendamentos, cobrancas):
    cenario = _com_respostas(conversas, agendamentos, cobrancas)
    await cenario.cliente("Oi")

    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert (resposta.status_code, resposta.json()) == (503, INDISPONIVEL)


async def test_recusa_do_servidor_e_503_sem_a_frase(conversas, caplog):
    caplog.set_level(logging.INFO)
    cenario = Cenario(conversas, ferramentas=())

    @cenario.servidor.tool()
    async def consultar_agendamentos(cliente: str) -> dict:
        raise ToolError("detalhe interno do banco")

    await cenario.cliente("Oi")
    resposta = _equipe(cenario.atendimento).get(f"/conversas/{cenario.conversa.id}/agenda")

    assert (resposta.status_code, resposta.json()) == (503, INDISPONIVEL)
    assert "detalhe interno" not in resposta.text
    # O log do agente leva só o tipo do erro (a linha do servidor MCP em memória não conta).
    do_agente = [r.getMessage() for r in caplog.records if r.name == "agent"]
    assert do_agente and not any("detalhe interno" in linha for linha in do_agente)


async def test_servidor_lento_e_503_dentro_do_limite(conversas, monkeypatch):
    monkeypatch.setattr(agenda_da_equipe, "LIMITE_DA_EQUIPE", 0.3)
    cenario = Cenario(conversas, ferramentas=())

    @cenario.servidor.tool()
    async def consultar_agendamentos(cliente: str) -> dict:
        await anyio.sleep(5)
        return {"agendamentos": []}

    await cenario.cliente("Oi")
    with anyio.fail_after(3):  # o teste não espera os 5 s da ferramenta
        resposta = await anyio.to_thread.run_sync(
            _equipe(cenario.atendimento).get, f"/conversas/{cenario.conversa.id}/agenda"
        )

    assert (resposta.status_code, resposta.json()) == (503, INDISPONIVEL)


def test_o_servico_monta_o_atendimento_com_as_ferramentas_do_servidor_mcp(monkeypatch):
    """Sem isso a rota responderia sempre disponivel false (achado na conferência ao vivo)."""
    ferramentas, recebido = object(), {}
    monkeypatch.setattr(servico, "ferramentas_no_mcp", lambda: ferramentas)
    monkeypatch.setattr(servico, "montar_atendimento", lambda **kw: recebido.update(kw))

    servico.criar_app(_sem_busca, LLMFalso())

    assert recebido["ferramentas"] is ferramentas
