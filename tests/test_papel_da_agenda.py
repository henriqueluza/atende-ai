"""O servidor MCP entra no banco como mcp_agenda e não alcança o acervo nem as conversas.

O papel e o esquema são criados pelo mesmo SQL que o docker compose roda no preparo do banco
(infra/banco/papel_da_agenda.sql). É a trava que mantém a garantia da ADR 0011: a regra de
visibilidade não depende de o servidor MCP se comportar.
"""

import secrets
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest
from agent.conversas_postgres import ConversasPostgres
from core_api.repositorio_postgres import RepositorioPostgres
from mcp_server.agenda import Agenda, Limites, Situacao
from mcp_server.agenda_postgres import AgendaPostgres
from mcp_server.catalogo import ler_catalogo
from psycopg import errors, sql
from psycopg.conninfo import make_conninfo

RAIZ = Path(__file__).parent.parent
PREPARO = RAIZ / "infra" / "banco" / "papel_da_agenda.sql"
CATALOGO = RAIZ / "exemplos" / "servicos.toml"
FUSO = ZoneInfo("America/Sao_Paulo")
AGORA = datetime(2027, 3, 2, 10, 5, tzinfo=FUSO)


def preparar_papel(url: str, senha: str) -> None:
    """O que o serviço db-preparo faz: a senha entra por configuração da sessão, não no SQL."""
    with psycopg.connect(url) as conexao:
        conexao.execute("SELECT set_config('atende.senha_mcp_agenda', %s, false)", (senha,))
        conexao.execute(PREPARO.read_text(encoding="utf-8"))


@pytest.fixture
def banco(url_postgres_limpo):
    """Banco com as tabelas do acervo e das conversas, e o papel da agenda preparado."""
    RepositorioPostgres(url_postgres_limpo, 1024).preparar()
    ConversasPostgres(url_postgres_limpo).preparar()
    senha = secrets.token_urlsafe(32)
    preparar_papel(url_postgres_limpo, senha)
    return url_postgres_limpo, make_conninfo(url_postgres_limpo, user="mcp_agenda", password=senha)


def _tabelas_fora_da_agenda(url: str) -> list[str]:
    with psycopg.connect(url) as conexao:
        linhas = conexao.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
    return [tabela for (tabela,) in linhas]


def _negado(url_do_papel: str, comando: sql.Composable) -> bool:
    with psycopg.connect(url_do_papel) as conexao:
        try:
            conexao.execute(comando)
        except errors.InsufficientPrivilege:
            return True
    return False


def test_o_papel_da_agenda_nao_le_o_acervo_nem_as_conversas(banco):
    superusuario, papel = banco
    tabelas = _tabelas_fora_da_agenda(superusuario)

    assert {"documentos", "trechos", "conversas", "mensagens"} <= set(tabelas)
    for tabela in tabelas:
        consulta = sql.SQL("SELECT 1 FROM public.{} LIMIT 1").format(sql.Identifier(tabela))
        assert _negado(papel, consulta), f"mcp_agenda leu {tabela}"


def test_o_papel_da_agenda_nao_cria_nada_fora_do_seu_esquema_nem_tem_poderes(banco):
    superusuario, papel = banco

    assert _negado(papel, sql.SQL("CREATE TABLE public.intrusa (id int)"))
    assert _negado(papel, sql.SQL("CREATE SCHEMA outro"))
    with psycopg.connect(superusuario) as conexao:
        poderes = conexao.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
            "FROM pg_roles WHERE rolname = 'mcp_agenda'"
        ).fetchone()
        dono = conexao.execute(
            "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = 'agenda'"
        ).fetchone()
    assert poderes == (False, False, False, False, False)
    assert dono == ("mcp_agenda",)


def test_com_o_papel_da_agenda_o_servidor_marca_e_cancela(banco):
    _, papel = banco
    provedor = AgendaPostgres(papel)
    provedor.preparar()  # cria a tabela no esquema dele, como o servidor faz ao subir
    agenda = Agenda(ler_catalogo(CATALOGO), provedor, FUSO, Limites(), lambda: AGORA)
    cliente = str(uuid.uuid4())

    marcado = agenda.agendar(cliente, "Escova", datetime(2027, 3, 3, 10, 0))
    cancelado = agenda.cancelar(cliente, marcado.id)

    assert marcado.situacao is Situacao.MARCADO
    assert cancelado.situacao is Situacao.CANCELADO
    assert agenda.agendamentos(cliente) == []


def test_o_preparo_pode_ser_repetido_e_desfaz_o_que_deram_ao_papel(banco):
    superusuario, papel = banco
    # Alguém deu ao papel mais do que devia.
    with psycopg.connect(superusuario) as conexao:
        conexao.execute("GRANT SELECT ON conversas, trechos TO mcp_agenda")
        conexao.execute("ALTER ROLE mcp_agenda CREATEDB")
    assert not _negado(papel, sql.SQL("SELECT 1 FROM public.conversas"))

    nova = secrets.token_urlsafe(32)
    preparar_papel(superusuario, nova)

    papel_novo = make_conninfo(superusuario, user="mcp_agenda", password=nova)
    assert _negado(papel_novo, sql.SQL("SELECT 1 FROM public.conversas"))
    assert _negado(papel_novo, sql.SQL("SELECT 1 FROM public.trechos"))
    # A senha agora é a do .env: a antiga não entra mais.
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(papel).close()


@pytest.mark.parametrize("senha", ["", "curta"])
def test_o_preparo_recusa_senha_ausente_ou_curta(url_postgres_limpo, senha):
    with pytest.raises(psycopg.errors.RaiseException) as erro:
        preparar_papel(url_postgres_limpo, senha)

    assert "MCP_AGENDA_DB_PASSWORD" in str(erro.value)
