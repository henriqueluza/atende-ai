"""Monta o sistema inteiro dentro do processo de teste, sem Docker e sem chave de API.

As peças são as de produção: a aplicação do core-api, o servidor MCP e o agente. Só o
"fio" entre elas muda: em vez de rede, chamadas diretas em memória.
"""

from dataclasses import dataclass

import httpx
import pytest
from agent.atendente import Buscar, busca_por_mcp
from core_api.acervo import Acervo
from core_api.embeddings import EmbedderFalso
from core_api.main import criar_app
from core_api.repositorio_memoria import RepositorioMemoria
from core_api.repositorio_postgres import RepositorioPostgres
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer
from mcp_server.main import criar_servidor


@pytest.fixture(autouse=True)
def sem_agenda_no_ambiente(monkeypatch):
    """O servidor MCP destes testes é só o da busca, mesmo com SERVICOS_ARQUIVO exportada no
    shell de quem roda (com ela, criar_app() montaria a agenda e pediria o banco)."""
    monkeypatch.delenv("SERVICOS_ARQUIVO", raising=False)


@dataclass
class Sistema:
    core_api: TestClient  # para ingerir, como o `ingest` faz
    mcp: MCPServer  # o servidor MCP de verdade, ligado ao core-api acima
    buscar: Buscar  # a busca do agente, passando pelo servidor MCP


@pytest.fixture(params=["memoria", "postgres"])
def sistema(request, como_admin, como_busca) -> Sistema:
    """Cada teste roda duas vezes: com o acervo em memória e no Postgres + pgvector."""
    embedder = EmbedderFalso()
    if request.param == "memoria":
        repositorio = RepositorioMemoria()
    else:
        url = request.getfixturevalue("url_postgres_limpo")
        repositorio = RepositorioPostgres(url, embedder.dimensao)
        repositorio.preparar()
    app = criar_app(Acervo(repositorio, embedder))
    # Cada um com o token que tem em produção: o servidor MCP só com o de busca.
    em_memoria = httpx.ASGITransport(app=app)
    endereco = "http://core-api"
    para_o_core_api = httpx.AsyncClient(transport=em_memoria, base_url=endereco, headers=como_busca)
    mcp = criar_servidor(para_o_core_api)
    core_api = TestClient(app, base_url="http://localhost", headers=como_admin)
    return Sistema(core_api=core_api, mcp=mcp, buscar=busca_por_mcp(mcp))
