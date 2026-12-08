"""Provedor falso da agenda, no Postgres (AGENDA_PROVIDER=fake). Ver ADR 0012.

"Falso" porque não fala com agenda de verdade nenhuma (Google Calendar, Cal.com): os horários
ficam numa tabela própria, no mesmo banco do resto do sistema. Mas é ele que garante, no banco,
que dois pedidos não ficam com o mesmo horário.

A tabela fica no esquema `agenda`. Em produção o servidor entra no banco como o papel
`mcp_agenda`, dono só desse esquema e sem acesso ao acervo nem às conversas; o papel e o
esquema são criados pelo preparo do banco (infra/banco/papel_da_agenda.sql), não por aqui.
"""

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg import errors

from mcp_server.agenda import (
    AgendaIndisponivel,
    Agendamento,
    HorarioOcupado,
    LimiteAtingido,
    Situacao,
)

log = logging.getLogger("mcp_server")

# Cada comando pode ser repetido: o servidor chama a cada início.
_ESQUEMA = [
    # A restrição de exclusão é a trava contra dois horários sobrepostos: dois pedidos ao mesmo
    # tempo chegam ao banco e só um entra, seja qual for o código que chamou. Intervalo
    # semiaberto [inicio, fim): um serviço pode começar no minuto em que o anterior termina.
    """CREATE TABLE IF NOT EXISTS agenda.agendamentos (
        id uuid PRIMARY KEY,
        cliente text NOT NULL CHECK (cliente ~ '^[A-Za-z0-9-]{1,64}$'),
        servico text NOT NULL,
        inicio timestamptz NOT NULL,
        fim timestamptz NOT NULL CHECK (fim > inicio),
        situacao text NOT NULL CHECK (situacao IN ('marcado', 'cancelado')),
        criado_em timestamptz NOT NULL,
        cancelado_em timestamptz,
        CONSTRAINT agendamentos_sem_sobreposicao
            EXCLUDE USING gist (tstzrange(inicio, fim, '[)') WITH &&)
            WHERE (situacao = 'marcado')
    )""",
    "CREATE INDEX IF NOT EXISTS agendamentos_cliente ON agenda.agendamentos (cliente, inicio)",
]

# As consultas são escritas por extenso, sem montar texto de SQL em tempo de execução.
_OCUPADOS = """
SELECT inicio, fim FROM agenda.agendamentos
WHERE situacao = 'marcado' AND inicio < %s AND fim > %s
"""

_DO_CLIENTE = """
SELECT id::text, cliente, servico, inicio, fim, situacao FROM agenda.agendamentos
WHERE cliente = %s AND situacao = 'marcado' AND inicio > %s
ORDER BY inicio
"""

# Uma trava só para a agenda inteira, que dura até o fim da transação: as marcações entram em
# fila. Assim a contagem do limite por cliente não deixa dois pedidos passarem juntos, e dois
# pedidos para o mesmo horário não chegam juntos à restrição de exclusão (inserções sobrepostas
# simultâneas podem terminar em deadlock em vez de violação). Para um negócio pequeno, a fila é
# imperceptível. Os dois números separam esta trava das de qualquer outro uso do banco.
_TRAVA_DA_AGENDA = "SELECT pg_advisory_xact_lock(5012, 1)"

_ATIVOS_DO_CLIENTE = """
SELECT count(*) FROM agenda.agendamentos
WHERE cliente = %s AND situacao = 'marcado' AND inicio > %s
"""

_MARCAR = """
INSERT INTO agenda.agendamentos (id, cliente, servico, inicio, fim, situacao, criado_em)
VALUES (%s, %s, %s, %s, %s, 'marcado', %s)
RETURNING id::text, cliente, servico, inicio, fim, situacao
"""

_OBTER = """
SELECT id::text, cliente, servico, inicio, fim, situacao FROM agenda.agendamentos
WHERE id = %s AND cliente = %s
"""

_CANCELAR = """
UPDATE agenda.agendamentos SET situacao = 'cancelado', cancelado_em = %s
WHERE id = %s AND cliente = %s AND situacao = 'marcado'
RETURNING id::text, cliente, servico, inicio, fim, situacao
"""


_ESQUEMA_EXISTE = "SELECT to_regnamespace('agenda') IS NOT NULL"
_SUPERUSUARIO = "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"


class AgendaPostgres:
    def __init__(self, url: str, espera_por_trava_ms: int = 5000, consulta_ms: int = 10000) -> None:
        """Os limites dizem quanto um pedido espera por uma trava e quanto uma consulta dura.

        Passado o limite, o pedido falha com a mensagem genérica, em vez de deixar o atendente
        esperando: uma marcação presa não segura a fila da agenda para sempre.
        """
        self._url = url
        self._limites = (
            f"-c lock_timeout={int(espera_por_trava_ms)} -c statement_timeout={int(consulta_ms)}"
        )

    def preparar(self) -> None:
        """Cria a tabela que faltar. Seguro de chamar a cada início.

        O esquema `agenda` já tem de existir: quem o cria é o preparo do banco, com o papel
        `mcp_agenda` como dono. Sem ele, o servidor não sobe.
        """
        with self._conexao() as conexao:
            [existe] = conexao.execute(_ESQUEMA_EXISTE).fetchone()
            if not existe:
                raise RuntimeError(
                    "O esquema agenda não existe no banco. Ele é criado pelo preparo do banco "
                    "(serviço db-preparo do docker compose, infra/banco/preparar.psql)."
                )
            superusuario = conexao.execute(_SUPERUSUARIO).fetchone()
            if superusuario and superusuario[0]:
                log.warning(
                    "A agenda está entrando no banco como superusuário. Em produção, use o papel "
                    "mcp_agenda, que só alcança o esquema da agenda."
                )
            for comando in _ESQUEMA:
                conexao.execute(comando)

    def ocupados(self, de: datetime, ate: datetime) -> list[tuple[datetime, datetime]]:
        with self._conexao() as conexao:
            return [tuple(linha) for linha in conexao.execute(_OCUPADOS, (ate, de)).fetchall()]

    def do_cliente(self, cliente: str, depois_de: datetime) -> list[Agendamento]:
        with self._conexao() as conexao:
            linhas = conexao.execute(_DO_CLIENTE, (cliente, depois_de)).fetchall()
        return [_agendamento(linha) for linha in linhas]

    def marcar(
        self,
        cliente: str,
        servico: str,
        inicio: datetime,
        fim: datetime,
        agora: datetime,
        maximo: int,
    ) -> Agendamento:
        with self._conexao() as conexao:
            conexao.execute(_TRAVA_DA_AGENDA)
            [ativos] = conexao.execute(_ATIVOS_DO_CLIENTE, (cliente, agora)).fetchone()
            if ativos >= maximo:
                raise LimiteAtingido
            try:
                linha = conexao.execute(
                    _MARCAR, (uuid.uuid4(), cliente, servico, inicio, fim, agora)
                ).fetchone()
            except errors.ExclusionViolation:
                raise HorarioOcupado from None
        return _agendamento(linha)

    def obter(self, cliente: str, id: str) -> Agendamento | None:
        id_do_banco = _como_uuid(id)
        if id_do_banco is None:
            return None
        with self._conexao() as conexao:
            linha = conexao.execute(_OBTER, (id_do_banco, cliente)).fetchone()
        return _agendamento(linha) if linha else None

    def cancelar(self, cliente: str, id: str, agora: datetime) -> Agendamento | None:
        id_do_banco = _como_uuid(id)
        if id_do_banco is None:
            return None
        with self._conexao() as conexao:
            linha = conexao.execute(_CANCELAR, (agora, id_do_banco, cliente)).fetchone()
        return _agendamento(linha) if linha else None

    @contextmanager
    def _conexao(self) -> Iterator[psycopg.Connection]:
        """Abre uma transação. Qualquer outra falha do banco vira AgendaIndisponivel."""
        try:
            with psycopg.connect(self._url, connect_timeout=5, options=self._limites) as conexao:
                yield conexao
        except psycopg.Error as erro:
            raise AgendaIndisponivel(type(erro).__name__) from erro


def _agendamento(linha: tuple) -> Agendamento:
    id, cliente, servico, inicio, fim, situacao = linha
    return Agendamento(id, cliente, servico, inicio, fim, Situacao(situacao))


def _como_uuid(texto: str) -> uuid.UUID | None:
    """O id já convertido, ou None. Um id que não é UUID nem vai ao banco.

    Vai ao banco o objeto, não o texto: o uuid.UUID aceita formas que o Postgres recusaria
    (hífen em qualquer posição), e aí a recusa viraria "agenda indisponível".
    """
    try:
        return uuid.UUID(texto)
    except ValueError:
        return None
