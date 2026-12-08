import os
import secrets
import sys
from pathlib import Path

import psycopg
import pytest

# arquivos_de_teste.py (fábrica de PDFs e imagens) é usado por testes de mais de uma pasta.
sys.path.insert(0, str(Path(__file__).parent / "services" / "core-api" / "tests"))
# agenda_falsa.py (servidor de ferramentas falso, ADR 0012) é usado pelo agente e por tests/.
sys.path.insert(0, str(Path(__file__).parent / "services" / "agent" / "tests"))


@pytest.fixture
def anyio_backend():
    """Faz os testes marcados com @pytest.mark.anyio rodarem em asyncio."""
    return "asyncio"


@pytest.fixture(scope="session")
def tokens_de_teste() -> dict[str, str]:
    """Tokens sorteados a cada execução: nenhum valor fixo fica no repositório."""
    return {nome: secrets.token_urlsafe(32) for nome in ("admin", "busca", "mcp", "equipe")}


@pytest.fixture(autouse=True)
def tokens_no_ambiente(monkeypatch, tokens_de_teste):
    """Como no .env de quem roda o sistema: os serviços leem os tokens do ambiente."""
    monkeypatch.setenv("CORE_API_TOKEN_ADMIN", tokens_de_teste["admin"])
    monkeypatch.setenv("CORE_API_TOKEN_BUSCA", tokens_de_teste["busca"])
    monkeypatch.setenv("MCP_SERVER_TOKEN", tokens_de_teste["mcp"])
    monkeypatch.setenv("AGENT_TOKEN", tokens_de_teste["equipe"])


@pytest.fixture
def como_admin(tokens_de_teste) -> dict[str, str]:
    """Cabeçalho de quem administra o acervo (aplicativo e linha de comando)."""
    return {"Authorization": f"Bearer {tokens_de_teste['admin']}"}


@pytest.fixture
def como_busca(tokens_de_teste) -> dict[str, str]:
    """Cabeçalho do servidor MCP: só a busca no conteúdo público."""
    return {"Authorization": f"Bearer {tokens_de_teste['busca']}"}


@pytest.fixture
def como_atendente(tokens_de_teste) -> dict[str, str]:
    """Cabeçalho de quem chama o servidor MCP: serviço do agente, webhook e linha de comando."""
    return {"Authorization": f"Bearer {tokens_de_teste['mcp']}"}


@pytest.fixture
def url_postgres_limpo():
    """Endereço do banco de teste, já sem tabelas. Pula o teste se não houver banco."""
    url = os.environ.get("DATABASE_URL_TESTE")
    if not url:
        pytest.skip("defina DATABASE_URL_TESTE para rodar contra o Postgres (o CI define)")
    with psycopg.connect(url) as conexao:
        conexao.execute(
            "DROP TABLE IF EXISTS pendencias, arquivos_da_conversa, mensagens, conversas, "
            "avaliacoes, arquivos, trechos, documentos, agenda.cobrancas, "
            "agenda.agendamentos"
        )
    return url


@pytest.fixture
def como_equipe(tokens_de_teste) -> dict[str, str]:
    """Cabeçalho de quem usa as rotas da equipe no serviço do agente (aplicativo de desktop)."""
    return {"Authorization": f"Bearer {tokens_de_teste['equipe']}"}
