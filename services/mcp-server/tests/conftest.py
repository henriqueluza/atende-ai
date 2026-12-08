from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from mcp_server.agenda import Agenda, AgendaMemoria, Limites
from mcp_server.agenda_postgres import AgendaPostgres
from mcp_server.catalogo import ler_catalogo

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


@pytest.fixture(params=["memoria", "postgres"])
def provedor(request):
    """Cada teste que usa esta fixture roda duas vezes: em memória e no Postgres de verdade."""
    if request.param == "memoria":
        return AgendaMemoria()
    banco = AgendaPostgres(request.getfixturevalue("url_postgres_limpo"))
    banco.preparar()
    return banco


@pytest.fixture
def agenda(provedor, relogio) -> Agenda:
    return Agenda(ler_catalogo(CATALOGO_DE_EXEMPLO), provedor, FUSO, Limites(), relogio)
