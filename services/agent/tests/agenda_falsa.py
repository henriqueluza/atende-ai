"""Servidor de ferramentas falso, em memória, no formato do contrato da Etapa 4 (ADR 0012).

Usado pelos testes do agente e pelo de ponta a ponta em tests/. Não é a agenda do servidor
MCP de verdade: só o bastante para o agente ter com quem conversar, sem rede nem banco.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

TODAS = (
    "consultar_horarios",
    "consultar_agendamentos",
    "agendar",
    "cancelar_agendamento",
    "gerar_cobranca",
)


class Saida(BaseModel):
    resultados: list[dict]


class AgendaFalsa:
    def __init__(self) -> None:
        self.servicos = {"corte": (30, 4500), "escova": (45, 6000)}  # duração, preço em centavos
        self.horarios = ["09:00", "10:00", "14:00"]
        self.agendamentos: dict[str, dict] = {}  # id -> agendamento, com o cliente dono
        self.chamadas: list[tuple[str, dict]] = []  # tudo que chegou, na ordem

    def acoes(self) -> list[tuple[str, dict]]:
        """Só as chamadas que mudam alguma coisa."""
        return [(nome, args) for nome, args in self.chamadas if not nome.startswith("consultar")]

    def marcar(self, cliente: str, servico: str, inicio: str) -> str:
        """Atalho dos testes: um agendamento que já existia."""
        return self._agendar(cliente, servico, inicio)["id"]

    def _servico(self, nome: str) -> tuple[int, int]:
        if nome.lower() not in self.servicos:
            raise ToolError(f"Serviço não encontrado. Temos: {', '.join(self.servicos)}.")
        return self.servicos[nome.lower()]

    def _agendar(self, cliente: str, servico: str, inicio: str) -> dict:
        duracao, _ = self._servico(servico)
        ocupados = {a["inicio"] for a in self.agendamentos.values() if a["situacao"] == "marcado"}
        dia, hora = inicio.split("T")
        if hora not in self.horarios or inicio in ocupados:
            raise ToolError("Esse horário não está mais livre.")
        fim = datetime.fromisoformat(inicio) + timedelta(minutes=duracao)
        agendamento = {
            "id": str(uuid.uuid4()),
            "servico": servico.lower(),
            "inicio": inicio,
            "fim": fim.strftime("%Y-%m-%dT%H:%M"),
            "situacao": "marcado",
        }
        self.agendamentos[agendamento["id"]] = {**agendamento, "cliente": cliente}
        return agendamento

    def _do_cliente(self, cliente: str, agendamento: str) -> dict:
        achado = self.agendamentos.get(agendamento)
        if not achado or achado["cliente"] != cliente:
            raise ToolError("Não encontrei esse agendamento.")
        return achado

    def instalar(self, servidor: MCPServer, ferramentas=TODAS) -> MCPServer:
        """Põe as ferramentas da agenda no servidor (pode ser o servidor MCP de verdade)."""
        agenda = self

        async def consultar_horarios(servico: str, dia: str) -> dict[str, Any]:
            agenda.chamadas.append(("consultar_horarios", {"servico": servico, "dia": dia}))
            duracao, preco = agenda._servico(servico)
            ocupados = {
                a["inicio"] for a in agenda.agendamentos.values() if a["situacao"] == "marcado"
            }
            livres = [h for h in agenda.horarios if f"{dia}T{h}" not in ocupados]
            nome = {"nome": servico.lower(), "duracao_minutos": duracao, "preco_centavos": preco}
            return {"servico": nome, "dia": dia, "horarios": livres}

        async def consultar_agendamentos(cliente: str) -> dict[str, Any]:
            agenda.chamadas.append(("consultar_agendamentos", {"cliente": cliente}))
            meus = [
                {chave: valor for chave, valor in a.items() if chave != "cliente"}
                for a in agenda.agendamentos.values()
                if a["cliente"] == cliente and a["situacao"] == "marcado"
            ]
            return {"agendamentos": meus}

        async def agendar(cliente: str, servico: str, inicio: str) -> dict[str, Any]:
            argumentos = {"cliente": cliente, "servico": servico, "inicio": inicio}
            agenda.chamadas.append(("agendar", argumentos))
            return {"agendamento": agenda._agendar(cliente, servico, inicio)}

        async def cancelar_agendamento(cliente: str, agendamento: str) -> dict[str, Any]:
            argumentos = {"cliente": cliente, "agendamento": agendamento}
            agenda.chamadas.append(("cancelar_agendamento", argumentos))
            achado = agenda._do_cliente(cliente, agendamento)
            achado["situacao"] = "cancelado"
            return {"agendamento": {k: v for k, v in achado.items() if k != "cliente"}}

        async def gerar_cobranca(cliente: str, agendamento: str) -> dict[str, Any]:
            argumentos = {"cliente": cliente, "agendamento": agendamento}
            agenda.chamadas.append(("gerar_cobranca", argumentos))
            achado = agenda._do_cliente(cliente, agendamento)
            _, preco = agenda._servico(achado["servico"])
            cobranca = {
                "id": str(uuid.uuid4()),
                "valor_centavos": preco,
                "pix_copia_e_cola": "00020126-pix-de-mentira",
                "situacao": "pendente",
            }
            return {"cobranca": cobranca}

        funcoes = {
            "consultar_horarios": consultar_horarios,
            "consultar_agendamentos": consultar_agendamentos,
            "agendar": agendar,
            "cancelar_agendamento": cancelar_agendamento,
            "gerar_cobranca": gerar_cobranca,
        }
        for nome in ferramentas:
            servidor.tool(name=nome, description=f"{nome} (agenda falsa de teste)")(funcoes[nome])
        return servidor


def servidor_com_agenda(
    agenda: AgendaFalsa, acervo: list[dict] | None = None, ferramentas=TODAS
) -> MCPServer:
    """Um servidor MCP com a busca (devolve `acervo`) e as ferramentas da agenda falsa."""
    servidor = MCPServer("simulado")

    @servidor.tool()
    async def buscar_conhecimento(pergunta: str, k: int = 3) -> Saida:
        return Saida(resultados=acervo or [])

    return agenda.instalar(servidor, ferramentas)
