"""As ferramentas de agenda pelo protocolo MCP: o contrato de services/mcp-server/README.md."""

import logging
import uuid

import anyio
import httpx
import psycopg
import pytest
from mcp import Client
from mcp_server.agenda import Agenda, Limites
from mcp_server.agenda_postgres import AgendaPostgres
from mcp_server.catalogo import ler_catalogo
from mcp_server.main import criar_app, criar_servidor
from starlette.testclient import TestClient

from .conftest import CATALOGO_DE_EXEMPLO, FUSO

pytestmark = pytest.mark.anyio

FERRAMENTAS = {
    "buscar_conhecimento",
    "consultar_servicos",
    "consultar_horarios",
    "consultar_agendamentos",
    "agendar",
    "cancelar_agendamento",
}
CLIENTE_A = str(uuid.uuid4())
CLIENTE_B = str(uuid.uuid4())


def _sem_nucleo() -> httpx.AsyncClient:
    def nucleo(_: httpx.Request) -> httpx.Response:
        raise AssertionError("as ferramentas de agenda não consultam o núcleo")

    return httpx.AsyncClient(transport=httpx.MockTransport(nucleo), base_url="http://nucleo")


@pytest.fixture
async def cliente_mcp(agenda):
    """Um cliente MCP de verdade, ligado ao servidor com a agenda (memória e Postgres)."""
    async with Client(criar_servidor(_sem_nucleo(), agenda)) as cliente:
        yield cliente


async def _chamar(mcp: Client, ferramenta: str, **argumentos):
    return await mcp.call_tool(ferramenta, argumentos)


def _texto(resposta) -> str:
    return " ".join(conteudo.text for conteudo in resposta.content)


# --- O contrato ----------------------------------------------------------------------------


async def test_as_ferramentas_de_agenda_aparecem_com_as_entradas_do_contrato(cliente_mcp):
    ferramentas = {f.name: f.input_schema for f in (await cliente_mcp.list_tools()).tools}

    assert set(ferramentas) == FERRAMENTAS
    assert ferramentas["consultar_servicos"].get("properties", {}) == {}
    assert ferramentas["consultar_servicos"].get("required", []) == []
    assert set(ferramentas["consultar_horarios"]["properties"]) == {"servico", "dia"}
    assert set(ferramentas["consultar_agendamentos"]["properties"]) == {"cliente"}
    assert set(ferramentas["agendar"]["properties"]) == {"cliente", "servico", "inicio"}
    assert set(ferramentas["cancelar_agendamento"]["properties"]) == {"cliente", "agendamento"}
    cliente = ferramentas["agendar"]["properties"]["cliente"]
    assert cliente["pattern"] == "^[A-Za-z0-9-]{1,64}$"


async def test_consultar_servicos_devolve_o_catalogo_de_exemplo_na_ordem(cliente_mcp):
    resposta = await _chamar(cliente_mcp, "consultar_servicos")

    assert resposta.is_error is False
    servicos = resposta.structured_content["servicos"]
    catalogo = ler_catalogo(CATALOGO_DE_EXEMPLO).servicos
    assert servicos == [
        {"nome": s.nome, "duracao_minutos": s.duracao_minutos, "preco_centavos": s.preco_centavos}
        for s in catalogo
    ]
    assert servicos[:2] == [
        {"nome": "Corte feminino", "duracao_minutos": 60, "preco_centavos": 8000},
        {"nome": "Corte masculino", "duracao_minutos": 30, "preco_centavos": 4500},
    ]


async def test_todo_nome_de_consultar_servicos_e_aceito_por_consultar_horarios(cliente_mcp):
    servicos = (await _chamar(cliente_mcp, "consultar_servicos")).structured_content["servicos"]

    assert len(servicos) == 14
    for servico in servicos:
        resposta = await _chamar(
            cliente_mcp, "consultar_horarios", servico=servico["nome"], dia="2027-03-03"
        )
        assert resposta.is_error is False, servico["nome"]
        assert resposta.structured_content["servico"] == servico


async def test_nome_aproximado_continua_recusado_com_a_lista_do_catalogo(cliente_mcp):
    resposta = await _chamar(cliente_mcp, "consultar_horarios", servico="corte", dia="2027-03-03")

    assert resposta.is_error is True
    assert "Serviço não encontrado. Temos: Corte feminino, Corte masculino" in _texto(resposta)


async def test_consultar_servicos_ignora_argumentos_e_nao_revela_mais_nada(cliente_mcp):
    resposta = await _chamar(cliente_mcp, "consultar_servicos", cliente="outro", visibilidade="x")

    assert set(resposta.structured_content) == {"servicos"}


async def test_consultar_horarios_devolve_o_servico_do_catalogo_e_os_livres(cliente_mcp):
    resposta = await _chamar(cliente_mcp, "consultar_horarios", servico="escova", dia="2027-03-03")

    assert resposta.is_error is False
    saida = resposta.structured_content
    assert saida["servico"] == {"nome": "Escova", "duracao_minutos": 45, "preco_centavos": 5000}
    assert saida["dia"] == "2027-03-03"
    assert saida["horarios"][:3] == ["09:00", "09:30", "10:00"]
    assert saida["horarios"][-1] == "18:00"  # 18h + 45 minutos cabe antes das 19h


async def test_agendar_consultar_e_cancelar_no_formato_do_contrato(cliente_mcp):
    marcado = await _chamar(
        cliente_mcp,
        "agendar",
        cliente=CLIENTE_A,
        servico="Corte feminino",
        inicio="2027-03-03T14:00",
    )
    agendamento = marcado.structured_content["agendamento"]
    assert agendamento == {
        "id": agendamento["id"],
        "servico": "Corte feminino",
        "inicio": "2027-03-03T14:00",
        "fim": "2027-03-03T15:00",
        "situacao": "marcado",
    }

    lista = await _chamar(cliente_mcp, "consultar_agendamentos", cliente=CLIENTE_A)
    assert lista.structured_content == {"agendamentos": [agendamento]}

    livres = await _chamar(
        cliente_mcp, "consultar_horarios", servico="Corte feminino", dia="2027-03-03"
    )
    assert "14:00" not in livres.structured_content["horarios"]

    cancelado = await _chamar(
        cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=agendamento["id"]
    )
    assert cancelado.structured_content == {"agendamento": agendamento | {"situacao": "cancelado"}}
    de_novo = await _chamar(
        cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=agendamento["id"]
    )
    assert de_novo.structured_content == cancelado.structured_content

    vazia = await _chamar(cliente_mcp, "consultar_agendamentos", cliente=CLIENTE_A)
    assert vazia.structured_content == {"agendamentos": []}


async def test_erro_que_o_cliente_pode_ler_sai_com_a_frase_pronta(cliente_mcp):
    pedido = {"servico": "Escova", "inicio": "2027-03-03T10:00"}
    await _chamar(cliente_mcp, "agendar", cliente=CLIENTE_A, **pedido)

    ocupado = await _chamar(cliente_mcp, "agendar", cliente=CLIENTE_B, **pedido)
    desconhecido = await _chamar(
        cliente_mcp, "consultar_horarios", servico="Lavagem", dia="2027-03-03"
    )

    assert ocupado.is_error is True
    assert "Esse horário não está mais livre." in _texto(ocupado)
    assert desconhecido.is_error is True
    assert "Serviço não encontrado. Temos: Corte feminino" in _texto(desconhecido)


async def test_cliente_a_nao_ve_nem_cancela_o_horario_do_cliente_b(cliente_mcp):
    marcado = await _chamar(
        cliente_mcp, "agendar", cliente=CLIENTE_B, servico="Escova", inicio="2027-03-03T10:00"
    )
    id_de_b = marcado.structured_content["agendamento"]["id"]

    visto = await _chamar(cliente_mcp, "consultar_agendamentos", cliente=CLIENTE_A)
    alheio = await _chamar(
        cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=id_de_b
    )
    inexistente = await _chamar(
        cliente_mcp, "cancelar_agendamento", cliente=CLIENTE_A, agendamento=str(uuid.uuid4())
    )

    assert visto.structured_content == {"agendamentos": []}
    assert alheio.is_error is inexistente.is_error is True
    assert _texto(alheio) == _texto(inexistente)
    assert "Agendamento não encontrado." in _texto(alheio)
    continua = await _chamar(cliente_mcp, "consultar_agendamentos", cliente=CLIENTE_B)
    assert [a["situacao"] for a in continua.structured_content["agendamentos"]] == ["marcado"]


# --- Entradas inválidas param na validação ------------------------------------------------

INVALIDAS = [
    ("consultar_horarios", {"servico": "Escova", "dia": "2027-02-30"}),  # não existe
    ("consultar_horarios", {"servico": "Escova", "dia": "2027-13-01"}),
    ("consultar_horarios", {"servico": "Escova", "dia": "03/03/2027"}),
    ("consultar_horarios", {"servico": "Escova", "dia": "2027-03-03\n"}),
    ("consultar_horarios", {"servico": "Escova", "dia": "٢٠٢٧-03-03"}),  # dígitos arábicos
    ("consultar_horarios", {"servico": "x" * 81, "dia": "2027-03-03"}),
    ("consultar_horarios", {"servico": "", "dia": "2027-03-03"}),
    ("consultar_agendamentos", {"cliente": "cliente com espaço"}),
    ("consultar_agendamentos", {"cliente": "a" * 65}),
    ("consultar_agendamentos", {"cliente": ""}),
    ("consultar_agendamentos", {"cliente": "joão"}),
    ("consultar_agendamentos", {"cliente": "../outro"}),
    ("consultar_agendamentos", {"cliente": "abc\n"}),
    ("consultar_agendamentos", {}),
    ("agendar", {"cliente": "x;drop", "servico": "Escova", "inicio": "2027-03-03T10:00"}),
    ("agendar", {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-03-03T25:00"}),
    ("agendar", {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-02-29T10:00"}),
    ("agendar", {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-03-03 10:00"}),
    ("agendar", {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-03-03T10:00:00"}),
    ("agendar", {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-03-03T10:00-03:00"}),
    ("agendar", {"cliente": CLIENTE_A, "servico": "E" * 5000, "inicio": "2027-03-03T10:00"}),
    ("cancelar_agendamento", {"cliente": CLIENTE_A, "agendamento": "1' OR '1'='1"}),
    ("cancelar_agendamento", {"cliente": CLIENTE_A, "agendamento": "a" * 65}),
]


@pytest.mark.parametrize(("ferramenta", "argumentos"), INVALIDAS)
async def test_entrada_fora_das_regras_e_recusada_na_validacao(
    cliente_mcp, agenda, ferramenta, argumentos, caplog
):
    caplog.set_level(logging.INFO)

    resposta = await cliente_mcp.call_tool(ferramenta, argumentos)

    assert resposta.is_error is True
    assert "validation error" in _texto(resposta)  # recusado pelo pydantic, antes da agenda
    assert agenda.agendamentos(CLIENTE_A) == []
    assert "rejected arguments" in caplog.text


async def test_falha_inesperada_vira_mensagem_generica_e_o_log_so_tem_o_tipo(agenda, caplog):
    class ProvedorQuebrado:
        def __getattr__(self, _):
            def falhar(*argumentos, **_):
                raise RuntimeError(f"conexão recusada para {argumentos!r} senha=xyz")

            return falhar

    quebrada = Agenda(agenda.catalogo, ProvedorQuebrado(), FUSO, Limites(), agenda.agora)
    pedido = {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-03-03T10:00"}

    async with Client(criar_servidor(_sem_nucleo(), quebrada)) as cliente:
        respostas = [
            await cliente.call_tool("agendar", pedido),
            await cliente.call_tool("consultar_agendamentos", {"cliente": CLIENTE_A}),
            await cliente.call_tool(
                "consultar_horarios", {"servico": "Escova", "dia": "2027-03-03"}
            ),
            await cliente.call_tool(
                "cancelar_agendamento", {"cliente": CLIENTE_A, "agendamento": CLIENTE_B}
            ),
        ]

    for resposta in respostas:
        assert resposta.is_error is True
        assert "A agenda está indisponível no momento." in _texto(resposta)
        assert "senha" not in _texto(resposta) and "conexão" not in _texto(resposta)
    assert "Falha na agenda em agendar: RuntimeError" in caplog.text
    assert CLIENTE_A not in caplog.text and CLIENTE_B not in caplog.text
    assert "10:00" not in caplog.text and "senha" not in caplog.text


# --- Pela rede, com e sem o token (ADR 0011) ----------------------------------------------

ACEITA = {"accept": "application/json, text/event-stream"}


def _rpc(metodo: str, parametros: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": metodo, "params": parametros or {}}


def _chamada(ferramenta: str, **argumentos) -> dict:
    return _rpc("tools/call", {"name": ferramenta, "arguments": argumentos})


@pytest.fixture
def pela_rede(agenda):
    app = criar_app(core_api=_sem_nucleo(), agenda=agenda)
    with TestClient(app, base_url="http://localhost") as cliente:
        yield cliente


CHAMADAS = [
    _chamada("consultar_servicos"),
    _chamada("consultar_horarios", servico="Escova", dia="2027-03-03"),
    _chamada("consultar_agendamentos", cliente=CLIENTE_A),
    _chamada("agendar", cliente=CLIENTE_A, servico="Escova", inicio="2027-03-03T10:00"),
    _chamada("cancelar_agendamento", cliente=CLIENTE_A, agendamento=str(uuid.uuid4())),
]


@pytest.mark.parametrize("chamada", CHAMADAS, ids=lambda c: c["params"]["name"])
@pytest.mark.parametrize("cabecalho", [None, "Bearer token-errado-token-errado-token-errado-0"])
def test_sem_o_token_nenhuma_ferramenta_de_agenda_roda(pela_rede, agenda, chamada, cabecalho):
    cabecalhos = ACEITA | ({"Authorization": cabecalho} if cabecalho else {})

    resposta = pela_rede.post("/mcp", json=chamada, headers=cabecalhos)

    assert resposta.status_code == 401
    assert agenda.agendamentos(CLIENTE_A) == []


def test_com_o_token_as_ferramentas_rodam_pela_rede(pela_rede, como_atendente):
    cabecalhos = ACEITA | como_atendente

    listagem = pela_rede.post("/mcp", json=_rpc("tools/list"), headers=cabecalhos).json()
    servicos = pela_rede.post("/mcp", json=CHAMADAS[0], headers=cabecalhos).json()["result"]
    marcado = pela_rede.post("/mcp", json=CHAMADAS[3], headers=cabecalhos).json()["result"]
    lista = pela_rede.post("/mcp", json=CHAMADAS[2], headers=cabecalhos).json()["result"]
    livres = pela_rede.post("/mcp", json=CHAMADAS[1], headers=cabecalhos).json()["result"]

    assert {f["name"] for f in listagem["result"]["tools"]} == FERRAMENTAS
    assert servicos["isError"] is False
    assert servicos["structuredContent"]["servicos"][0]["nome"] == "Corte feminino"
    assert marcado["isError"] is False
    assert marcado["structuredContent"]["agendamento"]["inicio"] == "2027-03-03T10:00"
    assert lista["structuredContent"]["agendamentos"] == [
        marcado["structuredContent"]["agendamento"]
    ]
    assert "10:00" not in livres["structuredContent"]["horarios"]


def test_o_health_continua_aberto(pela_rede):
    assert pela_rede.get("/health").json() == {"status": "ok"}


# --- Montagem pelo ambiente ---------------------------------------------------------------


@pytest.fixture
def ambiente_sem_agenda(sem_agenda_no_ambiente):
    """O ambiente já sem as variáveis da agenda (conftest.py), para o teste pôr as suas."""
    return sem_agenda_no_ambiente


def test_sem_catalogo_so_buscar_conhecimento_aparece(ambiente_sem_agenda, como_atendente):
    with TestClient(criar_app(core_api=_sem_nucleo()), base_url="http://localhost") as cliente:
        resposta = cliente.post("/mcp", json=_rpc("tools/list"), headers=ACEITA | como_atendente)

    assert [f["name"] for f in resposta.json()["result"]["tools"]] == ["buscar_conhecimento"]


def test_catalogo_invalido_impede_o_servidor_de_subir(ambiente_sem_agenda, tmp_path):
    arquivo = tmp_path / "servicos.toml"
    arquivo.write_text('[funcionamento]\nsenha = "nao-repita-isto"\n', encoding="utf-8")
    ambiente_sem_agenda.setenv("SERVICOS_ARQUIVO", str(arquivo))

    with pytest.raises(RuntimeError, match="SERVICOS_ARQUIVO: catálogo inválido") as erro:
        criar_app(core_api=_sem_nucleo())
    assert "nao-repita-isto" not in str(erro.value)


@pytest.mark.parametrize(
    ("variavel", "valor", "mensagem"),
    [
        ("AGENDA_PROVIDER", "google", "AGENDA_PROVIDER desconhecido"),
        ("NEGOCIO_FUSO", "Marte/Olympus", "NEGOCIO_FUSO desconhecido"),
        ("NEGOCIO_FUSO", "../../etc/passwd", "NEGOCIO_FUSO desconhecido"),
        ("AGENDA_DIAS_ADIANTE", "0", "AGENDA_DIAS_ADIANTE precisa"),
        ("AGENDA_DIAS_ADIANTE", "muitos", "AGENDA_DIAS_ADIANTE precisa"),
        ("AGENDA_MAXIMO_POR_CLIENTE", "999", "AGENDA_MAXIMO_POR_CLIENTE precisa"),
        ("DATABASE_URL", "", "sem DATABASE_URL"),
    ],
)
def test_configuracao_da_agenda_invalida_impede_o_servidor_de_subir(
    ambiente_sem_agenda, variavel, valor, mensagem
):
    ambiente_sem_agenda.setenv("SERVICOS_ARQUIVO", str(CATALOGO_DE_EXEMPLO))
    # Banco que não existe: se a conferência deixasse passar, a falha seria outra.
    ambiente_sem_agenda.setenv("DATABASE_URL", "postgresql://127.0.0.1:1/nenhum")
    ambiente_sem_agenda.setenv(variavel, valor)

    with pytest.raises(RuntimeError, match=mensagem):
        criar_app(core_api=_sem_nucleo())


def test_com_catalogo_e_banco_as_ferramentas_aparecem(
    ambiente_sem_agenda, url_da_agenda, como_atendente, segredo_do_pagamento
):
    ambiente_sem_agenda.setenv("SERVICOS_ARQUIVO", str(CATALOGO_DE_EXEMPLO))
    ambiente_sem_agenda.setenv("DATABASE_URL", url_da_agenda)
    ambiente_sem_agenda.setenv("PAGAMENTO_SEGREDO", segredo_do_pagamento)

    with TestClient(criar_app(core_api=_sem_nucleo()), base_url="http://localhost") as cliente:
        resposta = cliente.post("/mcp", json=_rpc("tools/list"), headers=ACEITA | como_atendente)

    # Com a agenda pelo ambiente, a cobrança vem junto.
    nomes = {f["name"] for f in resposta.json()["result"]["tools"]}
    assert nomes == FERRAMENTAS | {"gerar_cobranca", "consultar_cobrancas"}


def test_sem_o_esquema_da_agenda_o_servidor_nao_sobe(ambiente_sem_agenda, url_postgres_limpo):
    """Quem cria o esquema é o preparo do banco; o servidor não tenta criar nem cai para outro."""
    with psycopg.connect(url_postgres_limpo) as conexao:
        conexao.execute("DROP SCHEMA IF EXISTS agenda CASCADE")
    ambiente_sem_agenda.setenv("SERVICOS_ARQUIVO", str(CATALOGO_DE_EXEMPLO))
    ambiente_sem_agenda.setenv("DATABASE_URL", url_postgres_limpo)

    with pytest.raises(RuntimeError, match="esquema agenda não existe"):
        criar_app(core_api=_sem_nucleo())


async def test_espera_longa_pela_trava_vira_mensagem_generica(url_da_agenda, relogio, caplog):
    """Com a fila da agenda presa por outra conexão, o pedido desiste e responde genérico."""
    banco = AgendaPostgres(url_da_agenda, espera_por_trava_ms=200)
    banco.preparar()
    agenda = Agenda(ler_catalogo(CATALOGO_DE_EXEMPLO), banco, FUSO, Limites(), relogio)
    pedido = {"cliente": CLIENTE_A, "servico": "Escova", "inicio": "2027-03-03T10:00"}

    with psycopg.connect(url_da_agenda, autocommit=True) as outra:
        outra.execute("SELECT pg_advisory_lock(5012, 1)")  # a mesma trava da marcação
        try:
            with anyio.fail_after(5):
                async with Client(criar_servidor(_sem_nucleo(), agenda)) as cliente:
                    resposta = await cliente.call_tool("agendar", pedido)
        finally:
            outra.execute("SELECT pg_advisory_unlock(5012, 1)")

    assert resposta.is_error is True
    assert "A agenda está indisponível no momento." in _texto(resposta)
    assert "Falha na agenda em agendar: AgendaIndisponivel (causa: LockNotAvailable)" in caplog.text
    assert agenda.agendamentos(CLIENTE_A) == []


def test_agenda_do_exemplo_tem_os_limites_padrao():
    agenda = Agenda(ler_catalogo(CATALOGO_DE_EXEMPLO), None, FUSO)

    assert (agenda.limites.dias_adiante, agenda.limites.maximo_por_cliente) == (60, 3)
