"""Pedidos ao mesmo tempo, no Postgres de verdade: a trava fica no banco, não no código.

Cada pedido roda numa thread com a sua conexão, e todos começam juntos (Barrier). As duas
threads passam pelas regras do código ao mesmo tempo; quem decide é o banco.
"""

import threading
import uuid
from datetime import datetime

import pytest
from mcp_server.agenda import Agenda, ErroDaAgenda, Limites
from mcp_server.agenda_postgres import AgendaPostgres
from mcp_server.catalogo import ler_catalogo

from .conftest import CATALOGO_DE_EXEMPLO, FUSO, Relogio

AGORA = datetime(2027, 3, 2, 10, 5, tzinfo=FUSO)


@pytest.fixture
def agenda_no_banco(url_da_agenda) -> Agenda:
    banco = AgendaPostgres(url_da_agenda)
    banco.preparar()
    return Agenda(ler_catalogo(CATALOGO_DE_EXEMPLO), banco, FUSO, Limites(), Relogio(AGORA))


def _ao_mesmo_tempo(pedidos):
    """Roda cada pedido numa thread, todos liberados juntos. Devolve resultado ou erro."""
    largada = threading.Barrier(len(pedidos))
    resultados: list = [None] * len(pedidos)

    def rodar(indice, pedido):
        largada.wait()
        try:
            resultados[indice] = pedido()
        except Exception as erro:  # o teste confere o tipo: só ErroDaAgenda é esperado
            resultados[indice] = erro

    fios = [threading.Thread(target=rodar, args=item) for item in enumerate(pedidos)]
    for fio in fios:
        fio.start()
    for fio in fios:
        fio.join(timeout=30)
    inesperados = [
        r for r in resultados if isinstance(r, Exception) and not isinstance(r, ErroDaAgenda)
    ]
    assert inesperados == []
    return resultados


@pytest.mark.parametrize("rodada", range(5))
def test_dois_pedidos_no_mesmo_horario_so_um_ganha(agenda_no_banco, rodada):
    inicio = datetime(2027, 3, 3, 9 + rodada, 0)
    clientes = [str(uuid.uuid4()), str(uuid.uuid4())]

    resultados = _ao_mesmo_tempo(
        [lambda c=cliente: agenda_no_banco.agendar(c, "Escova", inicio) for cliente in clientes]
    )

    erros = [r for r in resultados if isinstance(r, ErroDaAgenda)]
    marcados = [r for r in resultados if not isinstance(r, ErroDaAgenda)]
    assert len(marcados) == 1 and len(erros) == 1
    assert str(erros[0]) == "Esse horário não está mais livre."
    assert sum(len(agenda_no_banco.agendamentos(c)) for c in clientes) == 1


def test_pedidos_sobrepostos_com_inicios_diferentes_so_um_ganha(agenda_no_banco):
    # Manicure e pedicure (90 min) às 10h e corte feminino (60 min) às 11h se sobrepõem.
    clientes = [str(uuid.uuid4()), str(uuid.uuid4())]
    pedidos = [
        lambda: agenda_no_banco.agendar(
            clientes[0], "Manicure e pedicure", datetime(2027, 3, 3, 10, 0)
        ),
        lambda: agenda_no_banco.agendar(clientes[1], "Corte feminino", datetime(2027, 3, 3, 11, 0)),
    ]

    resultados = _ao_mesmo_tempo(pedidos)

    assert sum(isinstance(r, ErroDaAgenda) for r in resultados) == 1


def test_pedidos_do_mesmo_cliente_ao_mesmo_tempo_nao_passam_do_maximo(agenda_no_banco):
    cliente = str(uuid.uuid4())
    agenda_no_banco.agendar(cliente, "Escova", datetime(2027, 3, 3, 9, 0))
    agenda_no_banco.agendar(cliente, "Escova", datetime(2027, 3, 3, 10, 0))

    # Falta um para o máximo (3). Quatro pedidos em horários diferentes, ao mesmo tempo.
    pedidos = [
        lambda h=hora: agenda_no_banco.agendar(cliente, "Escova", datetime(2027, 3, 3, h, 0))
        for hora in (12, 13, 14, 15)
    ]
    resultados = _ao_mesmo_tempo(pedidos)

    assert sum(not isinstance(r, ErroDaAgenda) for r in resultados) == 1
    assert len(agenda_no_banco.agendamentos(cliente)) == 3


def test_o_banco_recusa_sobreposicao_mesmo_sem_passar_pelas_regras(url_da_agenda):
    """A restrição é do banco: nem um INSERT direto consegue sobrepor dois marcados."""
    import psycopg

    banco = AgendaPostgres(url_da_agenda)
    banco.preparar()
    inicio, fim = datetime(2027, 3, 3, 10, 0, tzinfo=FUSO), datetime(2027, 3, 3, 11, 0, tzinfo=FUSO)
    banco.marcar(str(uuid.uuid4()), "Escova", inicio, fim, AGORA, 3)

    with (
        psycopg.connect(url_da_agenda) as conexao,
        pytest.raises(psycopg.errors.ExclusionViolation),
    ):
        conexao.execute(
            "INSERT INTO agenda.agendamentos "
            "(id, cliente, servico, inicio, fim, situacao, criado_em) "
            "VALUES (%s, 'outro', 'Escova', %s, %s, 'marcado', %s)",
            (uuid.uuid4(), inicio.replace(minute=30), fim.replace(minute=30), AGORA),
        )


def test_a_espera_por_trava_e_por_consulta_tem_limite(url_da_agenda):
    """Os limites padrão. O efeito (desistir e responder genérico) está em
    test_ferramentas_agenda.py, com um limite curto."""
    banco = AgendaPostgres(url_da_agenda)

    with banco._conexao() as conexao:
        trava = conexao.execute("SHOW lock_timeout").fetchone()[0]
        consulta = conexao.execute("SHOW statement_timeout").fetchone()[0]

    assert (trava, consulta) == ("5s", "10s")
