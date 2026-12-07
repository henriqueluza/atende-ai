import pytest
from agent.conversas_memoria import ConversasMemoria
from agent.conversas_postgres import ConversasPostgres


@pytest.fixture(params=["memoria", "postgres"])
def conversas(request):
    """Cada teste que usa esta fixture roda duas vezes: em memória e no Postgres de verdade."""
    if request.param == "memoria":
        return ConversasMemoria()
    repositorio = ConversasPostgres(request.getfixturevalue("url_postgres_limpo"))
    repositorio.preparar()
    return repositorio
