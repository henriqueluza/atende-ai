"""O agente contra um servidor MCP simulado: não precisa de core-api, banco nem chave."""

import pytest
from agent.atendente import ErroDeBusca, busca_por_mcp, responder
from agent.llm import SEM_RESPOSTA, LLMFalso
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

pytestmark = pytest.mark.anyio

HORARIO = {"trecho": "## Horário\n\nDas 9h às 19h.", "documento": "faq.md", "score": 0.7}
FRACO = {"trecho": "Aceitamos Pix.", "documento": "faq.md", "score": 0.02}


class Saida(BaseModel):
    resultados: list[dict]


def _mcp_simulado(resultados=None, erro=None, chamadas=None):
    servidor = MCPServer("simulado")

    @servidor.tool()
    async def buscar_conhecimento(pergunta: str, k: int = 3) -> Saida:
        if chamadas is not None:
            chamadas.append({"pergunta": pergunta, "k": k})
        if erro:
            raise ToolError(erro)
        return Saida(resultados=resultados)

    return servidor


async def test_responde_com_o_trecho_e_cita_o_documento_como_fonte():
    chamadas = []
    buscar = busca_por_mcp(_mcp_simulado([HORARIO, FRACO], chamadas=chamadas))

    resposta = await responder("Qual o horário?", buscar, LLMFalso(), k=2)

    assert resposta.texto == "Das 9h às 19h. [faq.md]"
    assert [(f.documento, f.trecho) for f in resposta.fontes] == [("faq.md", HORARIO["trecho"])]
    assert chamadas == [{"pergunta": "Qual o horário?", "k": 2}]


@pytest.mark.parametrize("resultados", [[], [FRACO]])
async def test_sem_trecho_relevante_diz_que_nao_encontrou_e_nem_chama_o_modelo(resultados):
    class LLMQueNaoPodeSerChamado:
        def responder(self, pergunta, fontes):
            raise AssertionError("o modelo não deveria ser chamado sem fonte")

    buscar = busca_por_mcp(_mcp_simulado(resultados))

    resposta = await responder("Vocês vendem carro?", buscar, LLMQueNaoPodeSerChamado())

    assert resposta.texto == SEM_RESPOSTA
    assert resposta.fontes == []


async def test_erro_da_ferramenta_vira_erro_de_busca_com_a_mensagem_do_servidor():
    buscar = busca_por_mcp(_mcp_simulado(erro="O acervo está indisponível no momento."))

    with pytest.raises(ErroDeBusca, match="indisponível"):
        await responder("Qual o horário?", buscar, LLMFalso())


async def test_servidor_mcp_fora_do_ar_vira_erro_de_busca():
    buscar = busca_por_mcp("http://127.0.0.1:9/mcp")  # porta sem ninguém ouvindo

    with pytest.raises(ErroDeBusca, match="servidor MCP"):
        await responder("Qual o horário?", buscar, LLMFalso())


async def test_resposta_fora_do_contrato_vira_erro_de_busca():
    buscar = busca_por_mcp(_mcp_simulado([{"texto": "campo com nome errado"}]))

    with pytest.raises(ErroDeBusca, match="fora do contrato"):
        await responder("Qual o horário?", buscar, LLMFalso())


async def test_score_minimo_e_ajustavel_para_outros_modelos_de_embedding():
    buscar = busca_por_mcp(_mcp_simulado([HORARIO]))  # score 0.7

    exigente = await responder("Qual o horário?", buscar, LLMFalso(), score_minimo=0.8)

    assert exigente.texto == SEM_RESPOSTA


async def test_so_pergunta_de_continuacao_e_buscada_junto_com_a_anterior():
    from agent.llm import Fala, Fonte

    buscas = []

    async def buscar(pergunta, k):
        buscas.append(pergunta)
        achou = "abrem" in pergunta
        return [Fonte("Abrimos das 9h às 19h.", "faq.md", 0.6)] if achou else []

    conversa = [Fala("cliente", "Que horas abrem?"), Fala("atendente", "Das 9h às 19h.")]

    continuacao = await responder("E no domingo?", buscar, LLMFalso(), conversa=conversa)
    outra = await responder("Vocês vendem carro?", buscar, LLMFalso(), conversa=conversa)

    assert continuacao.texto == "Abrimos das 9h às 19h. [faq.md]"
    assert outra.texto == SEM_RESPOSTA
    assert buscas == ["E no domingo?", "Que horas abrem? E no domingo?", "Vocês vendem carro?"]


# --- Ferramentas além da busca (ADR 0012) ---


def _servidor_de_ferramentas():
    from typing import Any

    servidor = MCPServer("simulado")

    @servidor.tool(description="Horários livres de um serviço num dia.")
    async def consultar_horarios(servico: str, dia: str) -> dict[str, Any]:
        if servico == "manicure":
            raise ToolError("Serviço não encontrado. Temos: corte, escova.")
        return {"dia": dia, "horarios": ["09:00"]}

    @servidor.tool()
    async def agendar(cliente: str, servico: str, inicio: str) -> dict:  # JSON solto, em texto
        return {"agendamento": {"id": "a-1", "inicio": inicio}}

    @servidor.tool()
    async def quebrada(cliente: str) -> dict:
        raise RuntimeError(f"detalhe interno sobre {cliente}")

    return servidor


async def test_lista_as_ferramentas_com_descricao_e_esquema():
    from agent.atendente import ferramentas_por_mcp

    listadas = await ferramentas_por_mcp(_servidor_de_ferramentas()).listar()

    horarios = next(f for f in listadas if f.nome == "consultar_horarios")
    assert horarios.descricao == "Horários livres de um serviço num dia."
    assert set(horarios.esquema["properties"]) == {"servico", "dia"}


async def test_chama_pelo_nome_e_devolve_o_resultado_estruturado():
    from agent.atendente import ferramentas_por_mcp

    ferramentas = ferramentas_por_mcp(_servidor_de_ferramentas())

    horarios = await ferramentas.chamar("consultar_horarios", {"servico": "corte", "dia": "x"})
    agendado = await ferramentas.chamar(
        "agendar", {"cliente": "c", "servico": "corte", "inicio": "2026-11-28T14:00"}
    )

    assert horarios == {"dia": "x", "horarios": ["09:00"]}
    assert agendado == {"agendamento": {"id": "a-1", "inicio": "2026-11-28T14:00"}}


async def test_recusa_da_ferramenta_vira_erro_com_a_frase_do_servidor():
    from agent.atendente import ErroDeFerramenta, ferramentas_por_mcp

    ferramentas = ferramentas_por_mcp(_servidor_de_ferramentas())

    with pytest.raises(ErroDeFerramenta) as erro:
        await ferramentas.chamar("consultar_horarios", {"servico": "manicure", "dia": "x"})

    assert str(erro.value) == "Serviço não encontrado. Temos: corte, escova."


@pytest.mark.parametrize(
    ("nome", "argumentos"),
    [
        ("quebrada", {"cliente": "5511988887777"}),  # falha interna
        ("agendar", {"cliente": "5511988887777"}),  # argumentos recusados pelo esquema
        ("nao_existe", {}),
    ],
)
async def test_falha_sem_frase_pronta_nao_repete_nada_do_servidor(nome, argumentos):
    from agent.atendente import FALHA_DA_FERRAMENTA, ErroDeFerramenta, ferramentas_por_mcp

    with pytest.raises(ErroDeFerramenta) as erro:
        await ferramentas_por_mcp(_servidor_de_ferramentas()).chamar(nome, argumentos)

    assert str(erro.value) == FALHA_DA_FERRAMENTA


async def test_servidor_fora_do_ar_vira_erro_de_busca_ao_listar_e_ao_chamar():
    from agent.atendente import ferramentas_por_mcp

    ferramentas = ferramentas_por_mcp("http://127.0.0.1:9/mcp", "token-de-teste-" + "x" * 30)

    with pytest.raises(ErroDeBusca, match="servidor MCP"):
        await ferramentas.listar()
    with pytest.raises(ErroDeBusca, match="servidor MCP"):
        await ferramentas.chamar("consultar_horarios", {"servico": "corte", "dia": "x"})


async def test_acao_espera_pouco_pela_resposta_e_a_busca_continua_esperando_o_mesmo(monkeypatch):
    import agent.atendente as atendente

    leituras = []
    original = atendente.httpx2.Timeout

    def anotar(*argumentos, **nomeados):
        leituras.append(nomeados.get("read"))
        return original(*argumentos, **nomeados)

    monkeypatch.setattr(atendente.httpx2, "Timeout", anotar)
    fora = "http://127.0.0.1:9/mcp"
    with pytest.raises(ErroDeBusca):
        await atendente.busca_por_mcp(fora, "t" * 40)("?", 3)
    with pytest.raises(ErroDeBusca):
        await atendente.ferramentas_por_mcp(fora, "t" * 40).chamar(
            "agendar", {}, atendente.LEITURA_DA_ACAO
        )

    assert leituras == [300, 30]


def test_falha_ao_abrir_a_conexao_e_reconhecida_mesmo_dentro_de_um_grupo():
    import httpx2
    from agent.atendente import _nao_conectou

    conexao = httpx2.ConnectError("recusada")
    try:
        try:
            raise conexao
        except httpx2.ConnectError as erro:
            raise RuntimeError("o cliente MCP embrulhou") from erro
    except RuntimeError as embrulhado:
        grupo = ExceptionGroup("tarefas", [ValueError("outra"), embrulhado])

    assert _nao_conectou(grupo)
    assert not _nao_conectou(ExceptionGroup("tarefas", [httpx2.ReadTimeout("demorou")]))


async def test_resposta_fora_do_contrato_e_resultado_desconhecido():
    from agent.atendente import ResultadoDesconhecido, ferramentas_por_mcp

    servidor = MCPServer("simulado")

    @servidor.tool(structured_output=False)
    async def agendar(cliente: str) -> str:
        return "marcado, acho"  # texto solto, sem o objeto do contrato

    with pytest.raises(ResultadoDesconhecido):
        await ferramentas_por_mcp(servidor).chamar("agendar", {"cliente": "c"})
