"""O atendente fala com o servidor MCP por HTTP de verdade, com o token (ADR 0011).

Os outros testes ligam o agente ao servidor MCP dentro do processo, sem rede, e por isso não
passam pela autenticação. Aqui o servidor sobe numa porta desta máquina.
"""

import threading
import time

import httpx
import pytest
import uvicorn
from agent.atendente import ErroDeBusca, busca_por_mcp
from agent.cli import buscar_no_mcp
from mcp_server.main import criar_app

pytestmark = pytest.mark.anyio

RESULTADOS = [{"trecho": "Abrimos das 9h às 19h.", "documento": "faq-salao.md", "score": 0.71}]


@pytest.fixture
def mcp_no_ar(tokens_de_teste):
    """Endereço do servidor MCP de verdade, no ar, ligado a um núcleo simulado."""
    consultas = []

    def nucleo(requisicao: httpx.Request) -> httpx.Response:
        consultas.append(requisicao)
        return httpx.Response(200, json={"resultados": RESULTADOS})

    core_api = httpx.AsyncClient(transport=httpx.MockTransport(nucleo), base_url="http://nucleo")
    app = criar_app(core_api=core_api, token=tokens_de_teste["mcp"])
    # Porta 0: o sistema escolhe uma livre. Só em 127.0.0.1.
    servidor = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    fio = threading.Thread(target=servidor.run, daemon=True)
    fio.start()
    limite = time.monotonic() + 10
    while not servidor.started:
        assert time.monotonic() < limite, "o servidor MCP não subiu"
        time.sleep(0.01)
    porta = servidor.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{porta}/mcp", consultas
    servidor.should_exit = True
    fio.join(timeout=10)


async def test_com_o_token_a_busca_chega_ao_nucleo(mcp_no_ar, tokens_de_teste):
    endereco, consultas = mcp_no_ar

    fontes = await busca_por_mcp(endereco, tokens_de_teste["mcp"])("Que horas abrem?", 3)

    assert [fonte.documento for fonte in fontes] == ["faq-salao.md"]
    assert len(consultas) == 1


async def test_a_busca_montada_pelo_ambiente_envia_o_token(mcp_no_ar, tokens_de_teste):
    endereco, _ = mcp_no_ar
    ambiente = {"MCP_SERVER_URL": endereco, "MCP_SERVER_TOKEN": tokens_de_teste["mcp"]}

    fontes = await buscar_no_mcp(ambiente)("Que horas abrem?", 3)

    assert fontes[0].trecho == "Abrimos das 9h às 19h."


@pytest.mark.parametrize("token", [None, "token-errado-token-errado-token-errado-1"])
async def test_sem_token_ou_com_token_errado_a_busca_falha_e_o_nucleo_nao_e_consultado(
    mcp_no_ar, token
):
    endereco, consultas = mcp_no_ar

    with pytest.raises(ErroDeBusca) as erro:
        await busca_por_mcp(endereco, token)("Que horas abrem?", 3)

    assert consultas == []
    # A mensagem aponta o token como suspeito, sem repetir o valor.
    assert token is None or ("MCP_SERVER_TOKEN" in str(erro.value) and token not in str(erro.value))


async def test_as_ferramentas_saem_pelo_mesmo_cliente_com_o_token(mcp_no_ar, tokens_de_teste):
    from agent.cli import ferramentas_no_mcp

    endereco, _ = mcp_no_ar
    ambiente = {"MCP_SERVER_URL": endereco, "MCP_SERVER_TOKEN": tokens_de_teste["mcp"]}

    listadas = await ferramentas_no_mcp(ambiente).listar()

    assert "buscar_conhecimento" in {ferramenta.nome for ferramenta in listadas}
    with pytest.raises(ErroDeBusca, match="MCP_SERVER_TOKEN"):
        await ferramentas_no_mcp({**ambiente, "MCP_SERVER_TOKEN": "t" * 40}).listar()


async def test_acao_sem_resposta_a_tempo_e_resultado_desconhecido_e_fora_do_ar_nao_e():
    """Separa "o pedido não saiu daqui" de "saiu e a resposta se perdeu" (ADR 0012)."""
    import anyio
    from agent.atendente import ResultadoDesconhecido, ferramentas_por_mcp
    from mcp.server.mcpserver import MCPServer

    servidor = MCPServer("lento")
    recebidas = []

    @servidor.tool()
    async def agendar(cliente: str) -> dict:
        recebidas.append(cliente)
        await anyio.sleep(2)  # o pedido chegou e a ação aconteceu, mas a resposta demora
        return {"agendamento": {"id": "a-1"}}

    app = servidor.streamable_http_app(stateless_http=True, json_response=True)
    no_ar = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    fio = threading.Thread(target=no_ar.run, daemon=True)
    fio.start()
    limite = time.monotonic() + 10
    while not no_ar.started:
        assert time.monotonic() < limite, "o servidor não subiu"
        time.sleep(0.01)
    porta = no_ar.servers[0].sockets[0].getsockname()[1]
    try:
        lento = ferramentas_por_mcp(f"http://127.0.0.1:{porta}/mcp", "t" * 40)
        with pytest.raises(ResultadoDesconhecido):
            await lento.chamar("agendar", {"cliente": "c"}, leitura=0.3)
        assert recebidas == ["c"]

        fora = ferramentas_por_mcp("http://127.0.0.1:9/mcp", "t" * 40)
        with pytest.raises(ErroDeBusca) as erro:
            await fora.chamar("agendar", {"cliente": "c"}, leitura=0.3)
        assert not isinstance(erro.value, ResultadoDesconhecido)
    finally:
        no_ar.should_exit = True
        fio.join(timeout=10)
