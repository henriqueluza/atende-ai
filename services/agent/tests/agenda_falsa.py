"""Servidor de ferramentas falso, em memória, no formato do contrato da Etapa 4 (ADR 0012).

Usado pelos testes do agente e pelo de ponta a ponta em tests/. Não é a agenda do servidor
MCP de verdade: só o bastante para o agente ter com quem conversar, sem rede nem banco.
"""

import unicodedata
import uuid
from datetime import datetime, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

TODAS = (
    "consultar_servicos",
    "consultar_horarios",
    "consultar_agendamentos",
    "agendar",
    "cancelar_agendamento",
    "gerar_cobranca",
    "consultar_cobrancas",
)
NAO_ENCONTRADO = "Agendamento não encontrado."


class Saida(BaseModel):
    resultados: list[dict]


# Nomes como os do catálogo real (exemplos/servicos.toml): duração e preço em centavos.
SERVICOS = {
    "Corte feminino": (60, 8000),
    "Corte masculino": (30, 4500),
    "Corte infantil": (30, 3500),
    "Escova": (45, 5000),
    "Manicure": (45, 3500),
    "Manicure e pedicure": (90, 6800),
}


def _normalizar(texto: str) -> str:
    """Como o servidor real compara nomes: sem acento, maiúscula e espaços repetidos."""
    sem_acento = unicodedata.normalize("NFKD", texto)
    sem_acento = "".join(letra for letra in sem_acento if not unicodedata.combining(letra))
    return " ".join(sem_acento.casefold().split())


class AgendaFalsa:
    def __init__(self) -> None:
        self.servicos = dict(SERVICOS)
        self.horarios = ["09:00", "10:00", "14:00"]
        self.agendamentos: dict[str, dict] = {}  # id -> agendamento, com o cliente dono
        self.cobrancas: dict[str, dict] = {}  # id -> cobrança, com o cliente dono, em ordem
        self.chamadas: list[tuple[str, dict]] = []  # tudo que chegou, na ordem

    def pagar(self, cobranca: str) -> None:
        """Atalho dos testes: a notificação do provedor de pagamento chegou."""
        self.cobrancas[cobranca]["situacao"] = "paga"

    def _como_sai(self, cobranca: dict) -> dict:
        """Como o servidor real devolve: o código Pix só enquanto pendente, e o início e a
        situação do horário da cobrança (issue #64)."""
        saida = {chave: valor for chave, valor in cobranca.items() if chave != "cliente"}
        if saida["situacao"] != "pendente":
            saida["pix_copia_e_cola"] = None
        horario = self.agendamentos[cobranca["agendamento"]]
        saida["inicio"] = horario["inicio"]
        saida["agendamento_situacao"] = horario["situacao"]
        return saida

    def _gerar(self, cliente: str, agendamento: str) -> dict:
        achado = self.agendamentos.get(agendamento)
        if not achado or achado["cliente"] != cliente or achado["situacao"] != "marcado":
            raise ToolError(NAO_ENCONTRADO)
        for cobranca in self.cobrancas.values():
            if cobranca["agendamento"] == agendamento and cobranca["situacao"] != "cancelada":
                return cobranca  # uma por agendamento: pedir de novo devolve a mesma
        _, _, preco = self._servico(achado["servico"])
        if preco == 0:
            raise ToolError("Esse serviço não é cobrado: não há pagamento a fazer.")
        codigo = str(uuid.uuid4())
        self.cobrancas[codigo] = {
            "id": codigo,
            "agendamento": agendamento,
            "servico": achado["servico"],
            "valor_centavos": preco,
            "pix_copia_e_cola": f"PIX-DE-TESTE-NAO-PAGAVEL-{codigo}",
            "situacao": "pendente",
            "cliente": cliente,
        }
        return self.cobrancas[codigo]

    def acoes(self) -> list[tuple[str, dict]]:
        """Só as chamadas que mudam alguma coisa."""
        return [(nome, args) for nome, args in self.chamadas if not nome.startswith("consultar")]

    def marcar(self, cliente: str, servico: str, inicio: str) -> str:
        """Atalho dos testes: um agendamento que já existia."""
        return self._agendar(cliente, servico, inicio)["id"]

    def _servico(self, nome: str) -> tuple[str, int, int]:
        """O nome inteiro, como no servidor real: "corte" não acha "Corte masculino"."""
        for catalogo, (duracao, preco) in self.servicos.items():
            if _normalizar(catalogo) == _normalizar(nome):
                return catalogo, duracao, preco
        raise ToolError(f"Serviço não encontrado. Temos: {', '.join(self.servicos)}.")

    def _agendar(self, cliente: str, servico: str, inicio: str) -> dict:
        nome, duracao, _ = self._servico(servico)
        ocupados = {a["inicio"] for a in self.agendamentos.values() if a["situacao"] == "marcado"}
        dia, hora = inicio.split("T")
        if hora not in self.horarios or inicio in ocupados:
            raise ToolError("Esse horário não está mais livre.")
        fim = datetime.fromisoformat(inicio) + timedelta(minutes=duracao)
        agendamento = {
            "id": str(uuid.uuid4()),
            "servico": nome,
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

        async def consultar_servicos() -> dict[str, Any]:
            agenda.chamadas.append(("consultar_servicos", {}))
            servicos = [
                {"nome": nome, "duracao_minutos": duracao, "preco_centavos": preco}
                for nome, (duracao, preco) in agenda.servicos.items()
            ]
            return {"servicos": servicos}

        async def consultar_horarios(servico: str, dia: str) -> dict[str, Any]:
            agenda.chamadas.append(("consultar_horarios", {"servico": servico, "dia": dia}))
            nome, duracao, preco = agenda._servico(servico)
            ocupados = {
                a["inicio"] for a in agenda.agendamentos.values() if a["situacao"] == "marcado"
            }
            livres = [h for h in agenda.horarios if f"{dia}T{h}" not in ocupados]
            achado = {"nome": nome, "duracao_minutos": duracao, "preco_centavos": preco}
            return {"servico": achado, "dia": dia, "horarios": livres}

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
            for cobranca in agenda.cobrancas.values():  # a pendente cai junto; a paga fica
                if cobranca["agendamento"] == agendamento and cobranca["situacao"] == "pendente":
                    cobranca["situacao"] = "cancelada"
            return {"agendamento": {k: v for k, v in achado.items() if k != "cliente"}}

        async def gerar_cobranca(cliente: str, agendamento: str) -> dict[str, Any]:
            argumentos = {"cliente": cliente, "agendamento": agendamento}
            agenda.chamadas.append(("gerar_cobranca", argumentos))
            return {"cobranca": agenda._como_sai(agenda._gerar(cliente, agendamento))}

        async def consultar_cobrancas(cliente: str) -> dict[str, Any]:
            agenda.chamadas.append(("consultar_cobrancas", {"cliente": cliente}))
            minhas = [c for c in agenda.cobrancas.values() if c["cliente"] == cliente]
            return {"cobrancas": [agenda._como_sai(c) for c in reversed(minhas)][:20]}

        funcoes = {
            "consultar_servicos": consultar_servicos,
            "consultar_horarios": consultar_horarios,
            "consultar_agendamentos": consultar_agendamentos,
            "agendar": agendar,
            "cancelar_agendamento": cancelar_agendamento,
            "gerar_cobranca": gerar_cobranca,
            "consultar_cobrancas": consultar_cobrancas,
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
