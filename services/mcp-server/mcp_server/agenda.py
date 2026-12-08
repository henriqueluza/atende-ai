"""Agenda do negócio: as regras ficam aqui, o armazenamento fica no provedor.

O provedor guarda e devolve agendamentos e é quem garante, de forma atômica, que dois pedidos
não ficam com o mesmo horário e que um cliente não passa do limite. O resto (funcionamento,
horários livres, passado e prazo) é regra deste módulo e vale para qualquer provedor.

Todo horário é do fuso do negócio. "Agora" vem de um relógio passado na criação, para os
testes não dependerem do dia em que rodam.
"""

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum
from typing import Protocol

from mcp_server.catalogo import Catalogo, Servico

DIAS_ADIANTE = 60
MAXIMO_POR_CLIENTE = 3


class Situacao(StrEnum):
    MARCADO = "marcado"
    CANCELADO = "cancelado"


@dataclass(frozen=True)
class Agendamento:
    id: str
    cliente: str
    servico: str
    inicio: datetime
    fim: datetime
    situacao: Situacao


class SituacaoDaCobranca(StrEnum):
    PENDENTE = "pendente"
    PAGA = "paga"
    CANCELADA = "cancelada"


@dataclass(frozen=True)
class Cobranca:
    id: str
    cliente: str
    agendamento: str
    servico: str
    valor_centavos: int  # o preço do catálogo quando a cobrança foi gerada; não muda depois
    pix_copia_e_cola: str
    situacao: SituacaoDaCobranca
    criada_em: datetime
    # Do agendamento, lidos junto com a cobrança (não ficam guardados nela): a equipe vê a
    # cobrança paga de um horário cancelado, que é o caso de devolver dinheiro.
    inicio: datetime
    agendamento_situacao: Situacao


class Notificado(StrEnum):
    """O que uma notificação de pagamento fez. Só PAGA_AGORA muda alguma coisa."""

    PAGA_AGORA = "paga_agora"
    JA_PAGA = "ja_paga"
    NAO_ENCONTRADA = "nao_encontrada"
    VALOR_DIVERGENTE = "valor_divergente"


# Monta a cobrança nova a partir do agendamento (já travado pelo armazém). Pode recusar com
# ErroDaAgenda, e aí nada é gravado.
CriarCobranca = Callable[[Agendamento], Cobranca]


class ErroDaAgenda(Exception):
    """Erro que o cliente pode ler: a mensagem é uma frase pronta, sem detalhe interno."""


class HorarioOcupado(Exception):
    """O provedor recusou: outro agendamento ocupa parte do horário."""


class LimiteAtingido(Exception):
    """O provedor recusou: o cliente já tem o máximo de horários marcados."""


class AgendaIndisponivel(Exception):
    """O provedor falhou (banco fora do ar, por exemplo). Nada disso vai para o cliente."""


class ProvedorDeAgenda(Protocol):
    def ocupados(self, de: datetime, ate: datetime) -> list[tuple[datetime, datetime]]:
        """Início e fim dos horários marcados que tocam o intervalo [de, ate)."""
        ...

    def do_cliente(self, cliente: str, depois_de: datetime) -> list[Agendamento]:
        """Os marcados do cliente que começam depois de `depois_de`, do mais cedo ao mais tarde."""
        ...

    def marcar(
        self,
        cliente: str,
        servico: str,
        inicio: datetime,
        fim: datetime,
        agora: datetime,
        maximo: int,
    ) -> Agendamento:
        """Marca de forma atômica. HorarioOcupado ou LimiteAtingido quando não pode."""
        ...

    def obter(self, cliente: str, id: str) -> Agendamento | None:
        """O agendamento, só se for desse cliente."""
        ...

    def cancelar(self, cliente: str, id: str, agora: datetime) -> Agendamento | None:
        """Cancela, só se for desse cliente e estiver marcado. None quando nada mudou."""
        ...


class ArmazemDeCobrancas(Protocol):
    """Onde as cobranças ficam. Hoje é o mesmo provedor da agenda (memória ou Postgres): é ele
    que cancela a cobrança pendente junto com o agendamento, na mesma operação."""

    def cobrar(
        self, cliente: str, agendamento: str, criar: CriarCobranca
    ) -> tuple[Cobranca, bool] | None:
        """A cobrança ativa (pendente ou paga) do agendamento, ou uma nova feita por `criar`.

        O segundo valor diz se ela foi criada agora. None quando o agendamento não existe, é de
        outro cliente ou está cancelado. Atômico: dois pedidos ao mesmo tempo geram uma só.
        """
        ...

    def cobrancas_do_cliente(self, cliente: str, limite: int) -> list[Cobranca]:
        """As cobranças do cliente, da mais recente para a mais antiga."""
        ...

    def registrar_pagamento(
        self, cobranca: str, valor_centavos: int | None, agora: datetime
    ) -> Notificado:
        """Marca como paga. É o único caminho para "paga" e só a notificação o usa."""
        ...


@dataclass(frozen=True)
class Limites:
    dias_adiante: int = DIAS_ADIANTE
    maximo_por_cliente: int = MAXIMO_POR_CLIENTE


class Agenda:
    """As quatro operações das ferramentas, com as regras do negócio."""

    def __init__(
        self,
        catalogo: Catalogo,
        provedor: ProvedorDeAgenda,
        fuso: tzinfo,
        limites: Limites = Limites(),
        relogio: Callable[[], datetime] | None = None,
    ) -> None:
        self.catalogo = catalogo
        self.provedor = provedor
        self.fuso = fuso
        self.limites = limites
        self._relogio = relogio or (lambda: datetime.now(fuso))

    def agora(self) -> datetime:
        return self._relogio().astimezone(self.fuso)

    def servico(self, nome: str) -> Servico:
        servico = self.catalogo.buscar(nome)
        if servico is None:
            raise ErroDaAgenda(f"Serviço não encontrado. Temos: {self.catalogo.nomes()}.")
        return servico

    def horarios_livres(self, nome_do_servico: str, dia: date) -> tuple[Servico, list[datetime]]:
        servico = self.servico(nome_do_servico)
        agora = self.agora()
        # Dia que já passou ou além do prazo não tem horário livre (nem chega a montar a grade).
        if dia < agora.date() or (dia - agora.date()).days > self.limites.dias_adiante:
            return servico, []
        candidatos = [inicio for inicio in self._grade(dia, servico) if inicio > agora]
        if not candidatos:
            return servico, []
        duracao = timedelta(minutes=servico.duracao_minutos)
        ocupados = self.provedor.ocupados(candidatos[0], candidatos[-1] + duracao)
        livres = [
            inicio
            for inicio in candidatos
            if not any(
                ocupado_de < inicio + duracao and inicio < ocupado_ate
                for ocupado_de, ocupado_ate in ocupados
            )
        ]
        return servico, livres

    def agendamentos(self, cliente: str) -> list[Agendamento]:
        return [self._no_fuso(a) for a in self.provedor.do_cliente(cliente, self.agora())]

    def agendar(self, cliente: str, nome_do_servico: str, inicio: datetime) -> Agendamento:
        servico = self.servico(nome_do_servico)
        inicio = inicio.replace(tzinfo=self.fuso)
        agora = self.agora()
        # A ordem importa: datas absurdas param aqui, antes de qualquer conta com elas.
        if inicio <= agora:
            raise ErroDaAgenda("Esse horário já passou.")
        if not self._dentro_do_prazo(inicio, agora):
            raise ErroDaAgenda(
                f"Só marcamos com até {self.limites.dias_adiante} dias de antecedência."
            )
        funcionamento = self.catalogo.funcionamento
        if inicio not in self._grade(inicio.date(), None):
            raise ErroDaAgenda(
                f"Não atendemos nesse horário. Abrimos {funcionamento.descrever()}, com "
                f"horários a cada {funcionamento.intervalo_minutos} minutos."
            )
        fim = inicio + timedelta(minutes=servico.duracao_minutos)
        if fim.time() > funcionamento.fechamento or fim.date() != inicio.date():
            raise ErroDaAgenda(
                f"{servico.nome} leva {servico.duracao_minutos} minutos e não termina antes do "
                f"fechamento, às {funcionamento.fechamento:%H:%M}. Escolha um horário mais cedo."
            )
        try:
            marcado = self.provedor.marcar(
                cliente, servico.nome, inicio, fim, agora, self.limites.maximo_por_cliente
            )
        except HorarioOcupado:
            raise ErroDaAgenda("Esse horário não está mais livre.") from None
        except LimiteAtingido:
            raise ErroDaAgenda(
                f"Você já tem {self.limites.maximo_por_cliente} horários marcados. Para marcar "
                "outro, cancele um deles."
            ) from None
        return self._no_fuso(marcado)

    def cancelar(self, cliente: str, id: str) -> Agendamento:
        # O de outro cliente e o que não existe recebem a mesma resposta: nada revela que ele
        # existe. O id vai ao provedor sempre na forma canônica, seja qual for o provedor.
        try:
            id = str(uuid.UUID(id))
        except ValueError:
            raise ErroDaAgenda("Agendamento não encontrado.") from None
        agendamento = self.provedor.obter(cliente, id)
        if agendamento is None:
            raise ErroDaAgenda("Agendamento não encontrado.")
        if agendamento.situacao is Situacao.CANCELADO:
            return self._no_fuso(agendamento)  # cancelar de novo não muda nada
        agora = self.agora()
        if agendamento.inicio <= agora:
            raise ErroDaAgenda("Esse horário já passou e não pode ser cancelado.")
        cancelado = self.provedor.cancelar(cliente, id, agora)
        # None: outro pedido cancelou entre a leitura e agora. O resultado é o mesmo.
        return self._no_fuso(cancelado or replace(agendamento, situacao=Situacao.CANCELADO))

    def _grade(self, dia: date, servico: Servico | None) -> list[datetime]:
        """Os inícios possíveis do dia. Com o serviço, só os que terminam até o fechamento."""
        funcionamento = self.catalogo.funcionamento
        if dia.weekday() not in funcionamento.dias:
            return []
        inicio = datetime.combine(dia, funcionamento.abertura, tzinfo=self.fuso)
        fechamento = datetime.combine(dia, funcionamento.fechamento, tzinfo=self.fuso)
        passo = timedelta(minutes=funcionamento.intervalo_minutos)
        duracao = timedelta(minutes=servico.duracao_minutos if servico else 0)
        grade = []
        while inicio < fechamento:
            if inicio + duracao <= fechamento:
                grade.append(inicio)
            inicio += passo
        return grade

    def _dentro_do_prazo(self, inicio: datetime, agora: datetime) -> bool:
        return (inicio.date() - agora.date()).days <= self.limites.dias_adiante

    def _no_fuso(self, agendamento: Agendamento) -> Agendamento:
        return replace(
            agendamento,
            inicio=agendamento.inicio.astimezone(self.fuso),
            fim=agendamento.fim.astimezone(self.fuso),
        )


class AgendaMemoria:
    """Provedor em memória, para os testes. Some quando o processo termina."""

    def __init__(self) -> None:
        self._agendamentos: dict[str, Agendamento] = {}
        self._cobrancas: dict[str, Cobranca] = {}
        self._trava = threading.Lock()

    def ocupados(self, de: datetime, ate: datetime) -> list[tuple[datetime, datetime]]:
        with self._trava:
            return [
                (a.inicio, a.fim)
                for a in self._agendamentos.values()
                if a.situacao is Situacao.MARCADO and a.inicio < ate and de < a.fim
            ]

    def do_cliente(self, cliente: str, depois_de: datetime) -> list[Agendamento]:
        with self._trava:
            return sorted(
                (
                    a
                    for a in self._agendamentos.values()
                    if a.cliente == cliente
                    and a.situacao is Situacao.MARCADO
                    and a.inicio > depois_de
                ),
                key=lambda a: a.inicio,
            )

    def marcar(
        self,
        cliente: str,
        servico: str,
        inicio: datetime,
        fim: datetime,
        agora: datetime,
        maximo: int,
    ) -> Agendamento:
        with self._trava:
            marcados = [a for a in self._agendamentos.values() if a.situacao is Situacao.MARCADO]
            if sum(1 for a in marcados if a.cliente == cliente and a.inicio > agora) >= maximo:
                raise LimiteAtingido
            if any(a.inicio < fim and inicio < a.fim for a in marcados):
                raise HorarioOcupado
            agendamento = Agendamento(
                str(uuid.uuid4()), cliente, servico, inicio, fim, Situacao.MARCADO
            )
            self._agendamentos[agendamento.id] = agendamento
            return agendamento

    def obter(self, cliente: str, id: str) -> Agendamento | None:
        with self._trava:
            agendamento = self._agendamentos.get(id)
        return agendamento if agendamento and agendamento.cliente == cliente else None

    def cancelar(self, cliente: str, id: str, agora: datetime) -> Agendamento | None:
        with self._trava:
            agendamento = self._agendamentos.get(id)
            if (
                agendamento is None
                or agendamento.cliente != cliente
                or agendamento.situacao is not Situacao.MARCADO
            ):
                return None
            cancelado = replace(agendamento, situacao=Situacao.CANCELADO)
            self._agendamentos[id] = cancelado
            # A cobrança pendente cai junto. A paga continua paga: o estorno é com a equipe.
            for cobranca in list(self._cobrancas.values()):
                if cobranca.agendamento == id and cobranca.situacao is SituacaoDaCobranca.PENDENTE:
                    self._cobrancas[cobranca.id] = replace(
                        cobranca, situacao=SituacaoDaCobranca.CANCELADA
                    )
            return cancelado

    def cobrar(
        self, cliente: str, agendamento: str, criar: CriarCobranca
    ) -> tuple[Cobranca, bool] | None:
        with self._trava:
            encontrado = self._agendamentos.get(agendamento)
            if (
                encontrado is None
                or encontrado.cliente != cliente
                or encontrado.situacao is not Situacao.MARCADO
            ):
                return None
            ativa = next(
                (
                    c
                    for c in self._cobrancas.values()
                    if c.agendamento == agendamento
                    and c.situacao is not SituacaoDaCobranca.CANCELADA
                ),
                None,
            )
            if ativa is not None:
                return self._com_agendamento(ativa), False
            nova = criar(encontrado)
            self._cobrancas[nova.id] = nova
            return self._com_agendamento(nova), True

    def cobrancas_do_cliente(self, cliente: str, limite: int) -> list[Cobranca]:
        with self._trava:
            do_cliente = [
                self._com_agendamento(c) for c in self._cobrancas.values() if c.cliente == cliente
            ]
        return sorted(do_cliente, key=lambda c: c.criada_em, reverse=True)[:limite]

    def _com_agendamento(self, cobranca: Cobranca) -> Cobranca:
        """A cobrança com o início e a situação atuais do agendamento (como a junção no banco).

        Chamada com a trava já tomada.
        """
        agendamento = self._agendamentos[cobranca.agendamento]
        return replace(
            cobranca, inicio=agendamento.inicio, agendamento_situacao=agendamento.situacao
        )

    def registrar_pagamento(
        self, cobranca: str, valor_centavos: int | None, agora: datetime
    ) -> Notificado:
        with self._trava:
            encontrada = self._cobrancas.get(cobranca)
            if encontrada is None:
                return Notificado.NAO_ENCONTRADA
            if valor_centavos is not None and valor_centavos != encontrada.valor_centavos:
                return Notificado.VALOR_DIVERGENTE
            if encontrada.situacao is SituacaoDaCobranca.PAGA:
                return Notificado.JA_PAGA
            self._cobrancas[cobranca] = replace(encontrada, situacao=SituacaoDaCobranca.PAGA)
            return Notificado.PAGA_AGORA
