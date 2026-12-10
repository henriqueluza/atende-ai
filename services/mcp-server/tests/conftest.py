import secrets
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest
from mcp_server.agenda import Agenda, AgendaMemoria, Limites
from mcp_server.agenda_postgres import AgendaPostgres
from mcp_server.catalogo import ler_catalogo
from mcp_server.cobranca import Cobrancas, PagamentoFalso

FUSO = ZoneInfo("America/Sao_Paulo")
# Uma terça-feira, dia de funcionamento no catálogo de exemplo. Os testes não dependem do dia
# em que rodam: "agora" é este, a não ser que o teste mude o relógio.
AGORA = datetime(2027, 3, 2, 10, 5, tzinfo=FUSO)
CATALOGO_DE_EXEMPLO = Path(__file__).parents[3] / "exemplos" / "servicos.toml"


class Relogio:
    """Relógio parado, que o teste pode adiantar."""

    def __init__(self, agora: datetime) -> None:
        self.agora = agora

    def __call__(self) -> datetime:
        return self.agora


@pytest.fixture
def relogio() -> Relogio:
    return Relogio(AGORA)


VARIAVEIS_DA_AGENDA = (
    "SERVICOS_ARQUIVO",
    "AGENDA_PROVIDER",
    "DATABASE_URL",
    "NEGOCIO_FUSO",
    "AGENDA_DIAS_ADIANTE",
    "AGENDA_MAXIMO_POR_CLIENTE",
    "PAGAMENTO_PROVIDER",
    "PAGAMENTO_SEGREDO",
    "COBRANCA_MAXIMA",
)


@pytest.fixture(autouse=True)
def sem_agenda_no_ambiente(monkeypatch):
    """A agenda só existe no teste que a configura: SERVICOS_ARQUIVO exportada no shell de quem
    roda os testes não muda o servidor que os outros testes montam com criar_app()."""
    for variavel in VARIAVEIS_DA_AGENDA:
        monkeypatch.delenv(variavel, raising=False)
    return monkeypatch


@pytest.fixture
def url_da_agenda(url_postgres_limpo) -> str:
    """Banco de teste com o esquema da agenda, que em produção o preparo do banco cria."""
    with psycopg.connect(url_postgres_limpo) as conexao:
        conexao.execute("CREATE SCHEMA IF NOT EXISTS agenda")
    return url_postgres_limpo


@pytest.fixture(params=["memoria", "postgres"])
def provedor(request):
    """Cada teste que usa esta fixture roda duas vezes: em memória e no Postgres de verdade."""
    if request.param == "memoria":
        return AgendaMemoria()
    banco = AgendaPostgres(request.getfixturevalue("url_da_agenda"))
    banco.preparar()
    return banco


@pytest.fixture
def agenda(provedor, relogio) -> Agenda:
    return Agenda(ler_catalogo(CATALOGO_DE_EXEMPLO), provedor, FUSO, Limites(), relogio)


@pytest.fixture(scope="session")
def segredo_do_pagamento() -> str:
    """Sorteado a cada execução, como os tokens: nenhum valor fixo no repositório."""
    return secrets.token_urlsafe(32)


@pytest.fixture
def cobrancas(agenda, segredo_do_pagamento) -> Cobrancas:
    """As cobranças sobre a mesma agenda (memória e Postgres), com o relógio da notificação
    parado no mesmo instante que o da agenda."""
    return Cobrancas(
        agenda,
        agenda.provedor,
        PagamentoFalso(),
        segredo_do_pagamento,
        relogio_da_notificacao=lambda: agenda.agora().timestamp(),
    )
