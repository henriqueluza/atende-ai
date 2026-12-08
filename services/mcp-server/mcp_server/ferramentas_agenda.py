"""As ferramentas de agenda do servidor MCP. O contrato está em services/mcp-server/README.md.

Toda entrada é conferida pelo pydantic antes de chegar à agenda. O erro que o cliente pode ler
sai como ToolError com uma frase pronta; qualquer outra falha vira uma mensagem genérica, e o
log leva só o tipo do erro (nada do cliente, do horário ou do pedido).
"""

import functools
import logging
from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AfterValidator, BaseModel, Field

from mcp_server.agenda import Agenda, Agendamento, ErroDaAgenda, Servico

log = logging.getLogger("mcp_server")

INDISPONIVEL = "A agenda está indisponível no momento."
_FORMATO_DO_HORARIO = "%Y-%m-%dT%H:%M"


def _data_que_existe(texto: str) -> str:
    date.fromisoformat(texto)  # ValueError (31 de fevereiro, mês 13) vira erro de validação
    return texto


def _data_e_hora_que_existem(texto: str) -> str:
    datetime.strptime(texto, _FORMATO_DO_HORARIO)
    return texto


# [0-9] e não \d: \d aceitaria dígitos de outros alfabetos.
Cliente = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9-]{1,64}$",
        description=(
            "Identificador do cliente. Preenchido pelo código do atendente, nunca a partir do "
            "que foi escrito na conversa."
        ),
    ),
]
NomeDoServico = Annotated[
    str, Field(min_length=1, max_length=80, description="Nome do serviço, como no catálogo")
]
Dia = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", description="Dia no formato AAAA-MM-DD"),
    AfterValidator(_data_que_existe),
]
Inicio = Annotated[
    str,
    Field(
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}$",
        description="Início no formato AAAA-MM-DDTHH:MM, no fuso do negócio",
    ),
    AfterValidator(_data_e_hora_que_existem),
]
IdDoAgendamento = Annotated[
    str,
    Field(pattern=r"^[A-Za-z0-9-]{1,64}$", description="O id devolvido por agendar"),
]


class ServicoDoCatalogo(BaseModel):
    nome: str
    duracao_minutos: int
    preco_centavos: int


class RespostaServicos(BaseModel):
    servicos: list[ServicoDoCatalogo] = Field(description="Os serviços, na ordem do catálogo")


class RespostaHorarios(BaseModel):
    servico: ServicoDoCatalogo
    dia: str = Field(description="AAAA-MM-DD")
    horarios: list[str] = Field(description="Inícios livres no formato HH:MM, em ordem")


class AgendamentoDoCliente(BaseModel):
    id: str
    servico: str
    inicio: str = Field(description="AAAA-MM-DDTHH:MM, no fuso do negócio")
    fim: str = Field(description="AAAA-MM-DDTHH:MM, no fuso do negócio")
    situacao: str = Field(description="marcado ou cancelado")


class RespostaAgendamentos(BaseModel):
    agendamentos: list[AgendamentoDoCliente]


class RespostaAgendamento(BaseModel):
    agendamento: AgendamentoDoCliente


def registrar(servidor: MCPServer, agenda: Agenda) -> None:
    """Acrescenta as ferramentas de agenda ao servidor."""

    @servidor.tool(
        description=(
            "Lista os serviços do catálogo, com duração e preço. Os nomes devolvidos são os que "
            "consultar_horarios e agendar aceitam no campo servico. Só consulta."
        )
    )
    async def consultar_servicos() -> RespostaServicos:
        # Só lê o catálogo, que já está na memória: não passa pelo banco.
        return RespostaServicos(servicos=[_servico(s) for s in agenda.catalogo.servicos])

    @servidor.tool(
        description=(
            "Lista os horários livres de um serviço num dia, já sem os ocupados e sem os que "
            "passaram. Só consulta, não marca nada."
        )
    )
    async def consultar_horarios(servico: NomeDoServico, dia: Dia) -> RespostaHorarios:
        encontrado, livres = await _executar(
            "consultar_horarios", agenda.horarios_livres, servico, date.fromisoformat(dia)
        )
        return RespostaHorarios(
            servico=_servico(encontrado),
            dia=dia,
            horarios=[inicio.strftime("%H:%M") for inicio in livres],
        )

    @servidor.tool(description="Lista os horários futuros marcados por este cliente. Só consulta.")
    async def consultar_agendamentos(cliente: Cliente) -> RespostaAgendamentos:
        encontrados = await _executar("consultar_agendamentos", agenda.agendamentos, cliente)
        return RespostaAgendamentos(agendamentos=[_agendamento(a) for a in encontrados])

    @servidor.tool(
        description=(
            "Marca um horário para o cliente. Muda a agenda: o atendente só chama depois que o "
            "cliente confirmou."
        )
    )
    async def agendar(
        cliente: Cliente, servico: NomeDoServico, inicio: Inicio
    ) -> RespostaAgendamento:
        quando = datetime.strptime(inicio, _FORMATO_DO_HORARIO)
        marcado = await _executar("agendar", agenda.agendar, cliente, servico, quando)
        return RespostaAgendamento(agendamento=_agendamento(marcado))

    @servidor.tool(
        description=(
            "Cancela um horário do próprio cliente. Muda a agenda: o atendente só chama depois "
            "que o cliente confirmou."
        )
    )
    async def cancelar_agendamento(
        cliente: Cliente, agendamento: IdDoAgendamento
    ) -> RespostaAgendamento:
        cancelado = await _executar("cancelar_agendamento", agenda.cancelar, cliente, agendamento)
        return RespostaAgendamento(agendamento=_agendamento(cancelado))


async def _executar[T](ferramenta: str, funcao: Callable[..., T], *argumentos: object) -> T:
    """Roda a operação fora do laço de eventos (o banco é síncrono) e traduz os erros."""
    try:
        return await anyio.to_thread.run_sync(functools.partial(funcao, *argumentos))
    except ErroDaAgenda as erro:
        raise ToolError(str(erro)) from None
    except Exception as erro:
        # Só os tipos: a mensagem de um erro do banco pode trazer os valores do pedido.
        causa = type(erro.__cause__).__name__ if erro.__cause__ else "-"
        log.error("Falha na agenda em %s: %s (causa: %s)", ferramenta, type(erro).__name__, causa)
        raise ToolError(INDISPONIVEL) from None


def _servico(servico: Servico) -> ServicoDoCatalogo:
    return ServicoDoCatalogo(
        nome=servico.nome,
        duracao_minutos=servico.duracao_minutos,
        preco_centavos=servico.preco_centavos,
    )


def _agendamento(agendamento: Agendamento) -> AgendamentoDoCliente:
    return AgendamentoDoCliente(
        id=agendamento.id,
        servico=agendamento.servico,
        inicio=agendamento.inicio.strftime(_FORMATO_DO_HORARIO),
        fim=agendamento.fim.strftime(_FORMATO_DO_HORARIO),
        situacao=agendamento.situacao.value,
    )
