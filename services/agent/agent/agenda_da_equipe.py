"""Os horários e as cobranças de uma conversa, para a equipe (GET /conversas/{id}/agenda).

O servidor MCP é consultado com o mesmo cliente de ferramentas do atendimento, e o `cliente`
é sempre o id da conversa, já conferido como UUID. O código de pagamento (Pix copia e cola)
não sai daqui: a equipe vê o valor e a situação, não o código. Ver ADR 0012.
"""

import logging
import re
import uuid

import anyio

from agent.acoes import cobranca_no_contrato
from agent.atendente import ErroDeBusca, ErroDeFerramenta, Ferramentas

log = logging.getLogger("agent")

# Segundos para a rota inteira (listar e até duas consultas): a tela espera por ela.
LIMITE_DA_EQUIPE = 10

_HORA = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
SITUACOES_DO_AGENDAMENTO = {"marcado", "cancelado"}
# Itens por lista. Acima disso a resposta está fora do contrato (503), em vez de uma tela
# enorme. O teto de valor é o do aplicativo (VALOR_MAXIMO, em agent.acoes).
MAXIMO_DE_ITENS = 50


class AgendaIndisponivel(Exception):
    """O servidor de ferramentas falhou ou respondeu fora do contrato. O detalhe fica no log."""


class _ForaDoContrato(Exception):
    pass


def e_uuid(valor: str) -> bool:
    try:
        uuid.UUID(valor)
    except ValueError:
        return False
    return True


def sem_agenda() -> dict:
    return {"disponivel": False, "agendamentos": [], "cobrancas": []}


async def agenda_da_conversa(ferramentas: Ferramentas | None, conversa_id: str) -> dict:
    """Os agendamentos e as cobranças do cliente desta conversa, no formato da rota.

    Sem ferramentas, ou com um servidor que não oferece agenda: `disponivel` false. Com agenda e
    sem cobrança: `cobrancas` vazia. `conversa_id` precisa ser um UUID (quem chama confere).
    """
    if not e_uuid(conversa_id):  # defesa: o id vai como `cliente` ao servidor
        raise ValueError("id de conversa inválido")
    if ferramentas is None:
        return sem_agenda()
    cliente = {"cliente": conversa_id}
    try:
        with anyio.fail_after(LIMITE_DA_EQUIPE):
            nomes = {ferramenta.nome for ferramenta in await ferramentas.listar()}
            if "consultar_agendamentos" not in nomes:
                return sem_agenda()
            consulta = await ferramentas.chamar("consultar_agendamentos", cliente, LIMITE_DA_EQUIPE)
            agendamentos = _agendamentos(consulta)
            cobrancas = []
            if "consultar_cobrancas" in nomes:
                consulta = await ferramentas.chamar(
                    "consultar_cobrancas", cliente, LIMITE_DA_EQUIPE
                )
                cobrancas = _cobrancas(consulta)
    except (ErroDeBusca, ErroDeFerramenta, _ForaDoContrato, TimeoutError) as erro:
        log.error("Agenda da conversa %s indisponível: %s", conversa_id, type(erro).__name__)
        raise AgendaIndisponivel from None
    return {"disponivel": True, "agendamentos": agendamentos, "cobrancas": cobrancas}


def _texto(valor: object, tamanho: int = 120) -> str:
    if not isinstance(valor, str) or not 0 < len(valor) <= tamanho or not valor.isprintable():
        raise _ForaDoContrato
    return valor


def _agendamentos(consulta: dict) -> list[dict]:
    lista = consulta.get("agendamentos")
    if not isinstance(lista, list) or len(lista) > MAXIMO_DE_ITENS:
        raise _ForaDoContrato
    saida = []
    for item in lista:
        if not isinstance(item, dict) or _situacao_ou_nada(item.get("situacao")) is None:
            raise _ForaDoContrato
        inicio, fim = _texto(item.get("inicio"), 16), _texto(item.get("fim"), 16)
        if not (_HORA.fullmatch(inicio) and _HORA.fullmatch(fim)):
            raise _ForaDoContrato
        saida.append(
            {
                "id": _texto(item.get("id"), 64),
                "servico": _texto(item.get("servico")),
                "inicio": inicio,
                "fim": fim,
                "situacao": item["situacao"],
            }
        )
    return saida


def _cobrancas(consulta: dict) -> list[dict]:
    lista = consulta.get("cobrancas")
    if not isinstance(lista, list) or len(lista) > MAXIMO_DE_ITENS:
        raise _ForaDoContrato
    # cobranca_no_contrato também recusa valor acima de VALOR_MAXIMO.
    if not all(cobranca_no_contrato(c) for c in lista):
        raise _ForaDoContrato
    # Só os campos do contrato da rota: o código de pagamento fica de fora.
    campos = ("id", "agendamento", "servico", "valor_centavos", "situacao")
    return [
        {
            **{campo: cobranca[campo] for campo in campos},
            # Do horário da cobrança (issue #64): o servidor pode ainda não mandar. Ausente ou
            # fora do contrato vira null, sem derrubar a rota.
            "inicio": _hora_ou_nada(cobranca.get("inicio")),
            "agendamento_situacao": _situacao_ou_nada(cobranca.get("agendamento_situacao")),
        }
        for cobranca in lista
    ]


def _hora_ou_nada(valor: object) -> str | None:
    return valor if isinstance(valor, str) and _HORA.fullmatch(valor) else None


def _situacao_ou_nada(valor: object) -> str | None:
    return valor if isinstance(valor, str) and valor in SITUACOES_DO_AGENDAMENTO else None
