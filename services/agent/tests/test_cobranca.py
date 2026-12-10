"""Cobrança pela conversa (issue #60): o valor e a situação vêm do servidor, nunca do modelo.

A agenda falsa (agenda_falsa.py) devolve o mesmo formato do servidor MCP de verdade
(services/mcp-server/README.md, "Ferramentas da Etapa 4: cobrança").
"""

import logging

import pytest
from agenda_falsa import TODAS
from agent.acoes import (
    COBRANCA_GERADA,
    CODIGO_NAO_GUARDADO,
    JA_PAGA,
    NAO_COBRADO,
    SEM_PRECO,
)
from agent.atendimento import PROBLEMA, SEM_CONFIRMACAO
from agent.conversas import Autor, Situacao
from agent.llm import Chamar, Fonte, Responder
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
    assert passo.erro == SEM_PRECO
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


# --- Dúvida sobre pagamento não é pedido de cobrança ---


async def _com_faq_de_pagamento(cenario):
    async def buscar(pergunta: str, k: int) -> list[Fonte]:
        return [Fonte("Aceitamos Pix, dinheiro e cartão.", "faq.md", 0.9)]

    cenario.atendimento._buscar = buscar


@pytest.mark.parametrize("frase", ["Vocês aceitam pix?", "Quais as formas de pagamento?"])
@pytest.mark.parametrize("com_agendamento", [False, True])
async def test_duvida_sobre_pagamento_responde_pelo_acervo(cenario, frase, com_agendamento):
    await _com_faq_de_pagamento(cenario)
    await cenario.cliente("Oi")
    if com_agendamento:
        await _marcado(cenario)

    assert await cenario.cliente(frase) == ["Aceitamos Pix, dinheiro e cartão."]
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id) is None
    assert cenario.acoes() == []


async def test_agendar_e_perguntar_do_cartao_agenda_e_nao_cobra(cenario):
    await _com_faq_de_pagamento(cenario)
    await _marcado(cenario)

    [pergunta] = await cenario.cliente(
        "Quero agendar uma escova amanhã às 9h, posso pagar no cartão?"
    )

    assert pergunta == f"Confirma Escova em 28/11/2026 às 09:00? {RESPONDA}"
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id).ferramenta == "agendar"


# --- O valor da pergunta é o valor cobrado ---


async def test_catalogo_muda_entre_a_pergunta_e_o_sim_nao_manda_codigo(cenario):
    meu = await _marcado(cenario)
    assert await cenario.cliente("Quero pagar") == [PERGUNTA_CORTE]
    cenario.agenda.servicos["Corte masculino"] = (30, 9900)

    [resposta] = await cenario.cliente("sim")

    assert resposta == (
        "O valor mudou: a cobrança ficou em R$ 99,00, e não R$ 45,00 como eu informei. Chamei "
        "uma pessoa da equipe para conferir com você antes do pagamento. Ela responde por aqui "
        "assim que puder."
    )
    [cobranca] = cenario.agenda.cobrancas
    (_, registro), _ = cenario.guardadas()[-2:]
    assert registro.startswith(f"Ação gerar_cobranca (agendamento={meu}) confirmada em ")
    assert registro.endswith(
        ": concluída com valor diferente do informado: cobrado R$ 99,00, informado R$ 45,00 "
        f"(cobranca {cobranca})."
    )
    assert _pix(cenario) not in resposta
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


async def test_cobranca_ativa_fora_das_vinte_mais_recentes_tambem_e_conferida(cenario):
    meu = await _marcado(cenario)
    cenario.agenda._gerar(cenario.conversa.id, meu)  # pendente a R$ 45,00
    cenario.agenda.servicos["Corte masculino"] = (30, 6000)  # o catálogo mudou depois
    cenario.agenda.horarios = [f"{hora:02d}:30" for hora in range(20)]
    for hora in range(20):  # vinte cobranças mais novas, canceladas, escondem a pendente
        outro = cenario.agenda.marcar(cenario.conversa.id, "Escova", f"{AMANHA}T{hora:02d}:30")
        cenario.agenda._gerar(cenario.conversa.id, outro)
        cenario.agenda.agendamentos[outro]["situacao"] = "cancelado"
        for cobranca in cenario.agenda.cobrancas.values():
            if cobranca["agendamento"] == outro:
                cobranca["situacao"] = "cancelada"

    [pergunta] = await cenario.cliente(f"Quero pagar {meu}")
    [resposta] = await cenario.cliente("sim")

    assert pergunta.startswith("Posso gerar o Pix de R$ 60,00 para pagar Corte masculino")
    assert resposta.startswith("O valor mudou: a cobrança ficou em R$ 45,00, e não R$ 60,00")
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


async def test_servico_com_pontuacao_usa_o_preco_dele_e_nao_o_do_parecido(cenario):
    cenario.agenda.servicos = {"Corte Barba": (30, 3000), "Corte + Barba": (60, 8000)}
    await _marcado(cenario, "Corte + Barba")

    [pergunta] = await cenario.cliente("Quero pagar")
    [resposta] = await cenario.cliente("sim")

    assert pergunta.startswith("Posso gerar o Pix de R$ 80,00 para pagar Corte + Barba de ")
    assert resposta == f"Pronto! Para pagar R$ 80,00, use este Pix copia e cola:\n{_pix(cenario)}"


async def test_dois_servicos_de_mesmo_nome_no_catalogo_nao_viram_pergunta(cenario):
    cenario.agenda.servicos = {"Escova": (45, 5000), "ESCOVA ": (45, 9000)}
    await _marcado(cenario, "Escova")

    assert await cenario.cliente("Quero pagar") == [SEM_PRECO]
    assert cenario.conversas.tomar_pendencia(cenario.conversa.id) is None


# --- Resposta de gerar_cobranca fora do contrato ---

_COBRANCA_BOA = {
    "id": "c1",
    "servico": "Corte masculino",
    "valor_centavos": 4500,
    "situacao": "pendente",
    "pix_copia_e_cola": "PIX-DE-TESTE-NAO-PAGAVEL",
}


def _cenario_com_gerar(conversas, responder) -> Cenario:
    sem_gerar = tuple(nome for nome in TODAS if nome != "gerar_cobranca")
    cenario = Cenario(conversas, ferramentas=sem_gerar)

    @cenario.servidor.tool(name="gerar_cobranca")
    async def gerar(cliente: str, agendamento: str) -> dict:
        cenario.agenda.chamadas.append(("gerar_cobranca", {"agendamento": agendamento}))
        return {"cobranca": responder(agendamento)}

    return cenario


@pytest.mark.parametrize(
    "estragar",
    [
        lambda c: {**c, "valor_centavos": -1},
        lambda c: {**c, "valor_centavos": 10**40},
        lambda c: {**c, "valor_centavos": "4500"},
        lambda c: {**c, "situacao": ["pendente"]},
        lambda c: {**c, "situacao": "cancelada"},
        lambda c: {**c, "id": "c" * 5000},
        lambda c: {**c, "pix_copia_e_cola": "P" * 5000},
        lambda c: {**c, "pix_copia_e_cola": "PIX\x00"},
        lambda c: {**c, "situacao": "paga"},  # paga com código
        lambda c: {**c, "agendamento": "outro-agendamento"},
        lambda c: [c],
    ],
)
async def test_gerar_cobranca_fora_do_contrato_vai_para_a_equipe(conversas, estragar):
    cenario = _cenario_com_gerar(
        conversas, lambda agendamento: estragar({**_COBRANCA_BOA, "agendamento": agendamento})
    )
    meu = await _marcado(cenario)
    assert await cenario.cliente("Quero pagar") == [PERGUNTA_CORTE]

    assert await cenario.cliente("sim") == [SEM_CONFIRMACAO]

    (_, registro), (autor, _) = cenario.guardadas()[-2:]
    assert registro.startswith(f"Ação gerar_cobranca (agendamento={meu}) confirmada em ")
    assert registro.endswith(": resultado desconhecido, conferir.")
    assert autor == Autor.SISTEMA
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO
    assert all("PIX" not in texto for _, texto in cenario.guardadas())


@pytest.mark.parametrize("pix", [None, "", "   ", "\x00\x01"])
async def test_pendente_sem_codigo_avisa_que_a_equipe_envia_e_transfere(conversas, pix):
    cenario = _cenario_com_gerar(
        conversas,
        lambda agendamento: {**_COBRANCA_BOA, "agendamento": agendamento, "pix_copia_e_cola": pix},
    )
    meu = await _marcado(cenario)
    await cenario.cliente("Quero pagar")

    if pix == "\x00\x01":  # caractere de controle: fora do contrato
        assert await cenario.cliente("sim") == [SEM_CONFIRMACAO]
        return
    assert await cenario.cliente("sim") == [COBRANCA_GERADA]

    (_, registro), _ = cenario.guardadas()[-2:]
    assert registro.endswith(": concluída sem código de pagamento; a equipe envia (cobranca c1).")
    assert registro.startswith(f"Ação gerar_cobranca (agendamento={meu}) ")
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


# --- O que volta ao modelo ---


async def test_so_os_campos_do_contrato_da_cobranca_voltam_ao_modelo(conversas):
    llm = LLMRoteiro()
    sem = tuple(nome for nome in TODAS if nome != "consultar_cobrancas")
    cenario = Cenario(conversas, llm, ferramentas=sem)

    @cenario.servidor.tool()
    async def consultar_cobrancas(cliente: str) -> dict:
        return {
            "cobrancas": [
                {
                    "id": "c1",
                    "agendamento": "a1",
                    "servico": "Escova",
                    "valor_centavos": 5000,
                    "situacao": "pendente",
                    "pix_copia_e_cola": "PIX-DE-TESTE-NAO-PAGAVEL",
                    "inicio": "2026-11-28T09:00",
                    "agendamento_situacao": "marcado",
                    "link_de_pagamento": "https://pagamento.invalid/PIX-DE-TESTE",
                    "qr_code": "PIX-DE-TESTE-NAO-PAGAVEL",
                }
            ],
            "enorme": "x" * 200_000,
        }

    llm.decisoes += [Chamar("consultar_cobrancas", {}, "t1"), Responder("Ok.")]
    await cenario.cliente("Já paguei?")

    [passo] = llm.voltas[-1]["passos"]
    assert passo.resultado == {
        "cobrancas": [
            {
                "id": "c1",
                "agendamento": "a1",
                "servico": "Escova",
                "valor_centavos": 5000,
                "situacao": "pendente",
                "inicio": "2026-11-28T09:00",
                "agendamento_situacao": "marcado",
            }
        ]
    }


def test_as_outras_consultas_tambem_so_mandam_os_campos_do_contrato_ao_modelo():
    from agent.acoes import ITENS_AO_MODELO, TEXTO_AO_MODELO, _para_o_modelo

    servico = {"nome": "Escova", "duracao_minutos": 45, "preco_centavos": 5000, "custo": 1}
    agendamento = {
        "id": "a1",
        "servico": "E" * 200_000,
        "inicio": "2026-11-28T09:00",
        "fim": "2026-11-28T09:45",
        "situacao": "marcado",
        "telefone": "5511900000000",
        "notas": {"interno": True},
    }

    horarios = _para_o_modelo(
        "consultar_horarios",
        {"servico": servico, "dia": "2026-11-28", "horarios": ["09:00"] * 500, "extra": "x"},
    )
    agendamentos = _para_o_modelo("consultar_agendamentos", {"agendamentos": [agendamento]})
    servicos = _para_o_modelo("consultar_servicos", {"servicos": [servico, "texto solto"]})

    assert horarios["servico"] == {"nome": "Escova", "duracao_minutos": 45, "preco_centavos": 5000}
    assert set(horarios) == {"servico", "dia", "horarios"}
    assert len(horarios["horarios"]) == ITENS_AO_MODELO
    [visto] = agendamentos["agendamentos"]
    assert set(visto) == {"id", "servico", "inicio", "fim", "situacao"}
    assert len(visto["servico"]) == TEXTO_AO_MODELO
    assert servicos["servicos"][1] == {}
    assert _para_o_modelo("gerar_cobranca", {"cobranca": {"pix_copia_e_cola": "P"}}) == {}


# --- Cancelar um horário já pago ---

PERGUNTA_CANCELAR = f"Confirma o cancelamento de Corte masculino de 28/11/2026 às 14:00? {RESPONDA}"
PERGUNTA_CANCELAR_PAGO = (
    "Confirma o cancelamento de Corte masculino de 28/11/2026 às 14:00? Esse horário já está "
    f"pago; a equipe combina a devolução com você. {RESPONDA}"
)
CANCELADO_PAGO = (
    "Pronto, o agendamento foi cancelado. Como ele já estava pago (R$ 45,00), chamei uma pessoa "
    "da equipe para combinar a devolução com você. Ela responde por aqui assim que puder."
)


def _pago(cenario, meu) -> str:
    cobranca = cenario.agenda._gerar(cenario.conversa.id, meu)["id"]
    cenario.agenda.pagar(cobranca)
    return cobranca


async def test_cancelar_horario_pago_avisa_da_devolucao_e_passa_a_equipe(cenario):
    meu = await _marcado(cenario)
    cobranca = _pago(cenario, meu)

    assert await cenario.cliente("Quero cancelar") == [PERGUNTA_CANCELAR_PAGO]
    assert await cenario.cliente("sim") == [CANCELADO_PAGO]

    assert cenario.agenda.agendamentos[meu]["situacao"] == "cancelado"
    (_, registro), _ = cenario.guardadas()[-2:]
    assert registro.startswith(f"Ação cancelar_agendamento (agendamento={meu}) confirmada em ")
    assert registro.endswith(
        f": concluída (agendamento {meu}); cobrança paga {cobranca}: devolução a combinar."
    )
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


async def test_cancelar_horario_com_cobranca_pendente_e_como_antes(cenario):
    meu = await _marcado(cenario)
    cenario.agenda._gerar(cenario.conversa.id, meu)

    assert await cenario.cliente("Quero cancelar") == [PERGUNTA_CANCELAR]
    assert await cenario.cliente("sim") == ["Pronto, o agendamento foi cancelado."]

    (_, registro), _ = cenario.guardadas()[-2:]
    assert registro.endswith(f": concluída (agendamento {meu}).")
    assert cenario.conversa.situacao != Situacao.AGUARDANDO_HUMANO


async def test_pagamento_entre_a_pergunta_e_o_sim_tambem_vai_para_a_equipe(cenario):
    meu = await _marcado(cenario)
    cobranca = cenario.agenda._gerar(cenario.conversa.id, meu)["id"]

    assert await cenario.cliente("Quero cancelar") == [PERGUNTA_CANCELAR]
    cenario.agenda.pagar(cobranca)  # a notificação chegou antes do "sim"

    assert await cenario.cliente("sim") == [CANCELADO_PAGO]
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


@pytest.mark.parametrize("falha", ["recusa", "fora do contrato"])
async def test_consulta_de_cobrancas_falha_cancela_e_pede_conferencia(conversas, falha):
    sem = tuple(nome for nome in TODAS if nome != "consultar_cobrancas")
    cenario = Cenario(conversas, ferramentas=sem)

    @cenario.servidor.tool()
    async def consultar_cobrancas(cliente: str) -> dict:
        if falha == "recusa":
            raise ToolError("Serviço de cobrança indisponível.")
        return {"cobrancas": [{"id": "c1", "valor_centavos": -1}]}

    meu = await _marcado(cenario)

    assert await cenario.cliente("Quero cancelar") == [PERGUNTA_CANCELAR]
    assert await cenario.cliente("sim") == ["Pronto, o agendamento foi cancelado."]

    assert cenario.agenda.agendamentos[meu]["situacao"] == "cancelado"
    (_, registro), _ = cenario.guardadas()[-2:]
    assert registro.endswith(f": concluída (agendamento {meu}); conferir se havia pagamento.")
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


async def test_sem_ferramenta_de_cobranca_cancelar_e_como_antes(conversas):
    sem = tuple(nome for nome in TODAS if nome not in {"consultar_cobrancas", "gerar_cobranca"})
    cenario = Cenario(conversas, ferramentas=sem)
    meu = await _marcado(cenario)

    assert await cenario.cliente("Quero cancelar") == [PERGUNTA_CANCELAR]
    assert await cenario.cliente("sim") == ["Pronto, o agendamento foi cancelado."]

    (_, registro), _ = cenario.guardadas()[-2:]
    assert registro.endswith(f": concluída (agendamento {meu}).")
    assert cenario.conversa.situacao != Situacao.AGUARDANDO_HUMANO
