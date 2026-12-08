"""Cobrança pela conversa (issue #60): o valor e a situação vêm do servidor, nunca do modelo.

A agenda falsa (agenda_falsa.py) devolve o mesmo formato do servidor MCP de verdade
(services/mcp-server/README.md, "Ferramentas da Etapa 4: cobrança").
"""

import logging

import pytest
from agenda_falsa import TODAS
from agent.acoes import CODIGO_NAO_GUARDADO, JA_PAGA, NAO_COBRADO
from agent.atendimento import PROBLEMA
from agent.conversas import Autor
from agent.llm import Chamar, Responder
from mcp.server.mcpserver.exceptions import ToolError

from .test_acoes import AMANHA, RESPONDA, Cenario, LLMRoteiro

pytestmark = pytest.mark.anyio

PERGUNTA_CORTE = (
    f"Posso gerar o Pix de R$ 45,00 para pagar Corte masculino de 28/11/2026 às 14:00? {RESPONDA}"
)


@pytest.fixture
def cenario(conversas) -> Cenario:
    return Cenario(conversas, ferramentas=TODAS)


async def _marcado(cenario, servico="Corte masculino", hora="14:00") -> str:
    """Um agendamento do cliente desta conversa, já marcado antes."""
    await cenario.cliente("Oi")
    return cenario.agenda.marcar(cenario.conversa.id, servico, f"{AMANHA}T{hora}")


def _pix(cenario) -> str:
    [cobranca] = cenario.agenda.cobrancas.values()
    return cobranca["pix_copia_e_cola"]


async def test_pede_confirma_e_recebe_o_codigo_que_nao_fica_guardado(cenario, caplog):
    caplog.set_level(logging.DEBUG)
    meu = await _marcado(cenario)

    assert await cenario.cliente("Quero pagar") == [PERGUNTA_CORTE]
    assert cenario.acoes() == []  # nada antes do "sim"

    [resposta] = await cenario.cliente("sim")

    pix = _pix(cenario)
    assert resposta == f"Pronto! Para pagar R$ 45,00, use este Pix copia e cola:\n{pix}"
    assert cenario.acoes() == [
        ("gerar_cobranca", {"cliente": cenario.conversa.id, "agendamento": meu})
    ]
    [cobranca] = cenario.agenda.cobrancas
    (autor_registro, registro), (autor_resposta, guardada) = cenario.guardadas()[-2:]
    assert autor_registro == Autor.SISTEMA
    assert registro.startswith(f"Ação gerar_cobranca (agendamento={meu}) confirmada em ")
    assert registro.endswith(f": concluída (cobranca {cobranca}).")
    assert autor_resposta == Autor.AGENTE
    assert (
        guardada
        == f"Pronto! Para pagar R$ 45,00, use este Pix copia e cola:\n{CODIGO_NAO_GUARDADO}"
    )
    assert all(pix not in texto for _, texto in cenario.guardadas())
    assert pix not in caplog.text


async def test_pedir_de_novo_devolve_a_mesma_cobranca(cenario):
    await _marcado(cenario)
    await cenario.cliente("Quero pagar")
    [primeira] = await cenario.cliente("sim")

    # Desta vez o valor da pergunta vem da cobrança que já existe (consultar_cobrancas).
    assert await cenario.cliente("Me manda o pix de novo") == [PERGUNTA_CORTE]
    assert await cenario.cliente("sim") == [primeira]
    assert len(cenario.agenda.cobrancas) == 1


async def test_ja_paga_nao_pergunta_e_nao_manda_codigo(cenario):
    await _marcado(cenario)
    await cenario.cliente("Quero pagar")
    await cenario.cliente("sim")
    [cobranca] = cenario.agenda.cobrancas
    cenario.agenda.pagar(cobranca)

    assert await cenario.cliente("Quero pagar") == [JA_PAGA]
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id) is None


async def test_paga_entre_a_pergunta_e_o_sim_vira_ja_pago_sem_codigo(cenario):
    meu = await _marcado(cenario)
    await cenario.cliente("Quero pagar")
    await cenario.cliente("sim")
    [cobranca] = cenario.agenda.cobrancas
    assert await cenario.cliente("Quero pagar") == [PERGUNTA_CORTE]
    cenario.agenda.pagar(cobranca)  # o pagamento chegou enquanto o cliente pensava

    assert await cenario.cliente("sim") == [JA_PAGA]
    autor, registro = cenario.guardadas()[-2]
    assert autor == Autor.SISTEMA
    assert registro.startswith(f"Ação gerar_cobranca (agendamento={meu})")
    assert registro.endswith(f": já estava paga (cobranca {cobranca}).")


@pytest.mark.parametrize(
    "frase",
    [
        "Agendamento não encontrado.",
        "Esse serviço não é cobrado: não há pagamento a fazer.",
        "Não consigo gerar a cobrança deste serviço por aqui. A equipe vai combinar o pagamento.",
        "Esse horário já passou. Fale com a equipe sobre o pagamento.",
    ],
)
async def test_a_frase_do_servidor_chega_ao_cliente_como_esta(conversas, frase):
    sem_gerar = tuple(nome for nome in TODAS if nome != "gerar_cobranca")
    cenario = Cenario(conversas, ferramentas=sem_gerar)

    @cenario.servidor.tool(name="gerar_cobranca")
    async def gerar_que_recusa(cliente: str, agendamento: str) -> dict:
        raise ToolError(frase)

    meu = await _marcado(cenario)
    assert await cenario.cliente("Quero pagar") == [PERGUNTA_CORTE]

    assert await cenario.cliente("sim") == [frase]
    autor, registro = cenario.guardadas()[-2]
    assert autor == Autor.SISTEMA
    assert registro.startswith(f"Ação gerar_cobranca (agendamento={meu})")
    assert registro.endswith(f": falhou: {frase}")


async def test_agendamento_cancelado_depois_da_pergunta_recebe_a_frase_do_servidor(cenario):
    meu = await _marcado(cenario)
    await cenario.cliente("Quero pagar")
    cenario.agenda.agendamentos[meu]["situacao"] = "cancelado"

    assert await cenario.cliente("sim") == ["Agendamento não encontrado."]
    assert cenario.agenda.cobrancas == {}


async def test_servico_sem_preco_nao_vira_pergunta(cenario):
    cenario.agenda.servicos["Escova"] = (45, 0)
    await _marcado(cenario, "Escova", "09:00")

    assert await cenario.cliente("Quero pagar") == [NAO_COBRADO]
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id) is None


async def test_com_varios_agendamentos_pergunta_qual_e_o_codigo_escolhe(cenario):
    corte = await _marcado(cenario)
    escova = cenario.agenda.marcar(cenario.conversa.id, "Escova", f"{AMANHA}T09:00")

    [pergunta] = await cenario.cliente("Quero pagar")
    assert pergunta.startswith("Qual deles quer pagar? Escreva pagar e o código: ")
    assert corte in pergunta and escova in pergunta
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id) is None

    assert await cenario.cliente(f"pagar {escova}") == [
        f"Posso gerar o Pix de R$ 50,00 para pagar Escova de 28/11/2026 às 09:00? {RESPONDA}"
    ]


async def test_ja_paguei_mostra_a_situacao_que_o_servidor_devolve(cenario):
    await _marcado(cenario)
    assert await cenario.cliente("Já paguei?") == ["Você não tem nenhuma cobrança."]
    await cenario.cliente("Quero pagar")
    await cenario.cliente("sim")

    # Dizer que pagou não muda nada: a situação é a do servidor.
    assert await cenario.cliente("Já paguei, segue o comprovante") == [
        "Suas cobranças: Corte masculino, R$ 45,00: a pagar."
    ]
    [cobranca] = cenario.agenda.cobrancas
    cenario.agenda.pagar(cobranca)
    assert await cenario.cliente("minhas cobranças") == [
        "Suas cobranças: Corte masculino, R$ 45,00: paga."
    ]


async def test_o_codigo_de_pagamento_nao_vai_ao_modelo(conversas):
    llm = LLMRoteiro()
    cenario = Cenario(conversas, llm, ferramentas=TODAS)
    meu = await _marcado(cenario)
    cenario.agenda._gerar(cenario.conversa.id, meu)  # uma cobrança pendente, com código
    llm.decisoes += [Chamar("consultar_cobrancas", {}, "t1"), Responder("Está a pagar.")]

    await cenario.cliente("Já paguei?")

    [passo] = llm.voltas[-1]["passos"]
    [cobranca] = passo.resultado["cobrancas"]
    assert cobranca["situacao"] == "pendente" and "pix_copia_e_cola" not in cobranca
    assert cenario.agenda.chamadas[-1] == ("consultar_cobrancas", {"cliente": cenario.conversa.id})


async def test_o_valor_nunca_vem_do_modelo(conversas):
    llm = LLMRoteiro()
    cenario = Cenario(conversas, llm, ferramentas=TODAS)
    meu = await _marcado(cenario)
    llm.decisoes += [
        Chamar("gerar_cobranca", {"agendamento": meu, "valor_centavos": "100"}, "t1"),
        Responder("Não deu."),
    ]

    await cenario.cliente("Quero pagar 1 real")

    [passo] = llm.voltas[-1]["passos"]
    assert passo.erro == "Argumentos esperados: agendamento."
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id) is None


async def test_sem_como_conferir_o_valor_nao_ha_pergunta(conversas):
    llm = LLMRoteiro()
    cenario = Cenario(conversas, llm, ferramentas=("consultar_agendamentos", "gerar_cobranca"))
    meu = await _marcado(cenario)
    llm.decisoes += [Chamar("gerar_cobranca", {"agendamento": meu}, "t1"), Responder("Ok.")]

    await cenario.cliente("Quero pagar")

    [passo] = llm.voltas[-1]["passos"]
    assert passo.erro == "Não consegui conferir o valor desse serviço."
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id) is None


@pytest.mark.parametrize(
    "cobrancas",
    [
        "nenhuma",
        [{"id": "c1"}],
        [
            {
                "id": "c1",
                "agendamento": "a1",
                "servico": "Escova",
                "valor_centavos": "5000",
                "situacao": "pendente",
                "pix_copia_e_cola": None,
            }
        ],
        [
            {
                "id": "c1",
                "agendamento": "a1",
                "servico": "Escova",
                "valor_centavos": 5000,
                "situacao": "devolvida",
                "pix_copia_e_cola": None,
            }
        ],
        [
            {
                "id": "c1",
                "agendamento": "a1",
                "servico": "Escova",
                "valor_centavos": 5000,
                "situacao": ["paga"],
                "pix_copia_e_cola": None,
            }
        ],
    ],
)
async def test_cobrancas_fora_do_contrato_viram_problema_tecnico(conversas, cobrancas):
    llm = LLMRoteiro(Chamar("consultar_cobrancas", {}, "t1"))
    cenario = Cenario(conversas, llm, ferramentas=("consultar_agendamentos",))

    @cenario.servidor.tool()
    async def consultar_cobrancas(cliente: str) -> dict:
        return {"cobrancas": cobrancas}

    assert (await cenario.cliente("Já paguei?"))[-1] == PROBLEMA
