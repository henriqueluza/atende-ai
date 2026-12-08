"""As ferramentas de cobrança do servidor MCP. O contrato está em services/mcp-server/README.md.

Nenhuma delas marca uma cobrança como paga: isso só acontece pela notificação assinada do
provedor de pagamento (cobranca.py).
"""

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, Field

from mcp_server.agenda import Cobranca, SituacaoDaCobranca
from mcp_server.cobranca import JA_PAGA, Cobrancas
from mcp_server.ferramentas_agenda import (
    FORMATO_DO_HORARIO,
    Cliente,
    IdDoAgendamento,
    executar,
)


class CobrancaDoCliente(BaseModel):
    id: str
    agendamento: str
    servico: str
    valor_centavos: int = Field(description="Preço do serviço no catálogo quando foi gerada")
    situacao: str = Field(description="pendente, paga ou cancelada")
    pix_copia_e_cola: str | None = Field(description="Código Pix; só enquanto pendente")
    inicio: str = Field(description="Início do agendamento, AAAA-MM-DDTHH:MM no fuso do negócio")
    agendamento_situacao: str = Field(description="Situação do agendamento: marcado ou cancelado")


class RespostaCobranca(BaseModel):
    cobranca: CobrancaDoCliente


class RespostaCobrancas(BaseModel):
    cobrancas: list[CobrancaDoCliente]


def registrar(servidor: MCPServer, cobrancas: Cobrancas) -> None:
    """Acrescenta as ferramentas de cobrança ao servidor."""

    @servidor.tool(
        description=(
            "Gera a cobrança Pix de um agendamento do cliente. O valor é o preço do serviço no "
            "catálogo, nunca informado por quem chama. Pedir de novo devolve a mesma cobrança. "
            "O atendente só chama depois que o cliente confirmou. Não marca nada como pago."
        )
    )
    async def gerar_cobranca(
        cliente: Cliente, agendamento: IdDoAgendamento
    ) -> Annotated[CallToolResult, RespostaCobranca]:
        resultado = await executar("gerar_cobranca", cobrancas.gerar, cliente, agendamento)
        saida = RespostaCobranca(cobranca=_cobranca(resultado.cobranca))
        estruturado = saida.model_dump(mode="json")
        if resultado.cobranca.situacao is SituacaoDaCobranca.PAGA:
            # A mesma cobrança, sem código, com a frase pronta para o cliente.
            texto = JA_PAGA
        else:
            texto = saida.model_dump_json()
        return CallToolResult(
            content=[TextContent(type="text", text=texto)], structured_content=estruturado
        )

    @servidor.tool(
        description=(
            "Lista as cobranças do cliente, da mais recente para a mais antiga (até 20), com a "
            "situação de cada uma. Só consulta."
        )
    )
    async def consultar_cobrancas(cliente: Cliente) -> RespostaCobrancas:
        encontradas = await executar("consultar_cobrancas", cobrancas.do_cliente, cliente)
        return RespostaCobrancas(cobrancas=[_cobranca(c) for c in encontradas])


def _cobranca(cobranca: Cobranca) -> CobrancaDoCliente:
    pendente = cobranca.situacao is SituacaoDaCobranca.PENDENTE
    return CobrancaDoCliente(
        id=cobranca.id,
        agendamento=cobranca.agendamento,
        servico=cobranca.servico,
        valor_centavos=cobranca.valor_centavos,
        situacao=cobranca.situacao.value,
        pix_copia_e_cola=cobranca.pix_copia_e_cola if pendente else None,
        inicio=cobranca.inicio.strftime(FORMATO_DO_HORARIO),
        agendamento_situacao=cobranca.agendamento_situacao.value,
    )
