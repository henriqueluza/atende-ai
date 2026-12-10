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
    Cobranca,
    CriarCobranca,
    HorarioOcupado,
    LimiteAtingido,
    Notificado,
    Situacao,
    SituacaoDaCobranca,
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
    # Cobranças (ADR 0012, itens 5 e 6). Nenhum dado de cartão nem dado pessoal: o cliente é o
    # mesmo identificador opaco da agenda. O valor é o do catálogo quando a cobrança nasceu.
    """CREATE TABLE IF NOT EXISTS agenda.cobrancas (
        id uuid PRIMARY KEY,
        agendamento uuid NOT NULL REFERENCES agenda.agendamentos (id),
        cliente text NOT NULL CHECK (cliente ~ '^[A-Za-z0-9-]{1,64}$'),
        servico text NOT NULL,
        valor_centavos integer NOT NULL CHECK (valor_centavos > 0),
        pix_copia_e_cola text NOT NULL,
        situacao text NOT NULL CHECK (situacao IN ('pendente', 'paga', 'cancelada')),
        criada_em timestamptz NOT NULL,
        paga_em timestamptz,
        cancelada_em timestamptz
    )""",
    # Uma cobrança ativa (pendente ou paga) por agendamento: é o que sustenta a idempotência,
    # mesmo que dois pedidos cheguem ao mesmo tempo.
    """CREATE UNIQUE INDEX IF NOT EXISTS cobrancas_uma_ativa_por_agendamento
        ON agenda.cobrancas (agendamento) WHERE situacao IN ('pendente', 'paga')""",
    "CREATE INDEX IF NOT EXISTS cobrancas_cliente ON agenda.cobrancas (cliente, criada_em)",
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


_CANCELAR_COBRANCA_PENDENTE = """
UPDATE agenda.cobrancas SET situacao = 'cancelada', cancelada_em = %s
WHERE agendamento = %s AND situacao = 'pendente'
"""

# A linha do agendamento fica travada até o fim da transação: dois pedidos de cobrança do mesmo
# agendamento entram em fila, e um cancelamento ao mesmo tempo também espera.
_AGENDAMENTO_PARA_COBRAR = """
SELECT id::text, cliente, servico, inicio, fim, situacao FROM agenda.agendamentos
WHERE id = %s AND cliente = %s
FOR UPDATE
"""

# As duas consultas trazem a cobrança junto com o início e a situação do agendamento dela,
# numa junção só, nas colunas que _cobranca() espera.
_COBRANCA_ATIVA = """
SELECT c.id::text, c.cliente, c.agendamento::text, c.servico, c.valor_centavos,
       c.pix_copia_e_cola, c.situacao, c.criada_em, a.inicio, a.situacao
FROM agenda.cobrancas AS c
JOIN agenda.agendamentos AS a ON a.id = c.agendamento
WHERE c.agendamento = %s AND c.situacao IN ('pendente', 'paga')
"""

_NOVA_COBRANCA = """
INSERT INTO agenda.cobrancas
    (id, agendamento, cliente, servico, valor_centavos, pix_copia_e_cola, situacao, criada_em)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
"""

_COBRANCAS_DO_CLIENTE = """
SELECT c.id::text, c.cliente, c.agendamento::text, c.servico, c.valor_centavos,
       c.pix_copia_e_cola, c.situacao, c.criada_em, a.inicio, a.situacao
FROM agenda.cobrancas AS c
JOIN agenda.agendamentos AS a ON a.id = c.agendamento
WHERE c.cliente = %s
ORDER BY c.criada_em DESC
LIMIT %s
"""

_COBRANCA_PARA_PAGAR = """
SELECT valor_centavos, situacao FROM agenda.cobrancas WHERE id = %s FOR UPDATE
"""

_PAGAR = "UPDATE agenda.cobrancas SET situacao = 'paga', paga_em = %s WHERE id = %s"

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
            if linha:
                # Na mesma transação: a cobrança pendente cai junto. A paga continua paga.
                conexao.execute(_CANCELAR_COBRANCA_PENDENTE, (agora, id_do_banco))
        return _agendamento(linha) if linha else None

    def cobrar(
        self, cliente: str, agendamento: str, criar: CriarCobranca
    ) -> tuple[Cobranca, bool] | None:
        id_do_banco = _como_uuid(agendamento)
        if id_do_banco is None:
            return None
        with self._conexao() as conexao:
            linha = conexao.execute(_AGENDAMENTO_PARA_COBRAR, (id_do_banco, cliente)).fetchone()
            if linha is None or linha[5] != Situacao.MARCADO.value:
                return None
            ativa = conexao.execute(_COBRANCA_ATIVA, (id_do_banco,)).fetchone()
            if ativa:
                return _cobranca(ativa), False
            # ErroDaAgenda vindo daqui (preço zero, teto) desfaz a transação: nada é gravado.
            nova = criar(_agendamento(linha))
            conexao.execute(
                _NOVA_COBRANCA,
                (
                    uuid.UUID(nova.id),
                    id_do_banco,
                    nova.cliente,
                    nova.servico,
                    nova.valor_centavos,
                    nova.pix_copia_e_cola,
                    nova.situacao.value,
                    nova.criada_em,
                ),
            )
        return nova, True

    def cobrancas_do_cliente(self, cliente: str, limite: int) -> list[Cobranca]:
        with self._conexao() as conexao:
            linhas = conexao.execute(_COBRANCAS_DO_CLIENTE, (cliente, limite)).fetchall()
        return [_cobranca(linha) for linha in linhas]

    def registrar_pagamento(
        self, cobranca: str, valor_centavos: int | None, agora: datetime
    ) -> Notificado:
        id_do_banco = _como_uuid(cobranca)
        if id_do_banco is None:
            return Notificado.NAO_ENCONTRADA
        with self._conexao() as conexao:
            linha = conexao.execute(_COBRANCA_PARA_PAGAR, (id_do_banco,)).fetchone()
            if linha is None:
                return Notificado.NAO_ENCONTRADA
            valor, situacao = linha
            if valor_centavos is not None and valor_centavos != valor:
                return Notificado.VALOR_DIVERGENTE
            if situacao == SituacaoDaCobranca.PAGA.value:
                return Notificado.JA_PAGA
            conexao.execute(_PAGAR, (agora, id_do_banco))
        return Notificado.PAGA_AGORA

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


def _cobranca(linha: tuple) -> Cobranca:
    """Uma linha de _COBRANCA_ATIVA ou de _COBRANCAS_DO_CLIENTE."""
    id, cliente, agendamento, servico, valor, pix, situacao, criada_em, inicio, do_agendamento = (
        linha
    )
    return Cobranca(
        id,
        cliente,
        agendamento,
        servico,
        valor,
        pix,
        SituacaoDaCobranca(situacao),
        criada_em,
        inicio,
        Situacao(do_agendamento),
    )


def _como_uuid(texto: str) -> uuid.UUID | None:
    """O id já convertido, ou None. Um id que não é UUID nem vai ao banco.

    Vai ao banco o objeto, não o texto: o uuid.UUID aceita formas que o Postgres recusaria
    (hífen em qualquer posição), e aí a recusa viraria "agenda indisponível".
    """
    try:
        return uuid.UUID(texto)
    except ValueError:
        return None
