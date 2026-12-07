"""O núcleo do agente: busca os trechos pelo servidor MCP e pede ao LLM a resposta."""

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx2
from anyio import to_thread
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from agent.llm import CLIENTE, LLM, SEM_RESPOSTA, Fala, Fonte

# Abaixo disso o trecho quase não tem relação com a pergunta e só atrapalharia a resposta.
# O valor foi medido com a busca híbrida e o embedder falso (python ml/avaliacao/rodar.py):
# 0.2 recusa 70% das perguntas fora do acervo e mantém 90% das que têm resposta. Com 0.1,
# só 40% das perguntas fora do acervo eram recusadas. Ao trocar de modelo de embedding,
# meça de novo e ajuste pela variável SCORE_MINIMO (ver cli.py).
SCORE_MINIMO = 0.2

# O contrato da ferramenta buscar_conhecimento não aceita pergunta maior que isso.
PERGUNTA_MAXIMA = 500

# Como uma pergunta de continuação costuma começar: "E no domingo?", "Mas e o preço?".
_CONTINUACAO = re.compile(r"\s*(mas\s+)?e[\s,]", re.IGNORECASE)

Buscar = Callable[[str, int], Awaitable[list[Fonte]]]


class ErroDeBusca(Exception):
    """O servidor MCP não conseguiu buscar. A mensagem já é própria para mostrar à pessoa."""


@dataclass(frozen=True)
class Resposta:
    texto: str
    fontes: list[Fonte]


async def responder(
    pergunta: str,
    buscar: Buscar,
    llm: LLM,
    k: int = 3,
    score_minimo: float = SCORE_MINIMO,
    conversa: Sequence[Fala] = (),
) -> Resposta:
    """`conversa` são as falas anteriores, quando há (WhatsApp). Ver ADR 0010."""
    fontes = await _relevantes(pergunta, buscar, k, score_minimo)
    anterior = next((fala.texto for fala in reversed(conversa) if fala.quem == CLIENTE), None)
    if not fontes and anterior and _CONTINUACAO.match(pergunta):
        # "E aos sábados?" sozinha não acha nada: tenta de novo junto com a pergunta anterior.
        # Só quando a frase começa como continuação: juntar sempre faria uma pergunta nova,
        # sem resposta no acervo, receber a resposta da anterior.
        juntas = f"{anterior} {pergunta}"[:PERGUNTA_MAXIMA]
        fontes = await _relevantes(juntas, buscar, k, score_minimo)
    if not fontes:
        # Sem trecho relevante, nem chama o modelo: melhor dizer que não sabe do que inventar.
        return Resposta(SEM_RESPOSTA, [])
    # A chamada ao modelo bloqueia: roda fora do laço de eventos.
    texto = await to_thread.run_sync(llm.responder, pergunta, fontes, conversa)
    return Resposta(texto, fontes)


async def _relevantes(pergunta: str, buscar: Buscar, k: int, score_minimo: float) -> list[Fonte]:
    return [fonte for fonte in await buscar(pergunta, k) if fonte.score >= score_minimo]


@asynccontextmanager
async def _conectar(servidor, token: str | None) -> AsyncIterator[Client]:
    """Abre o cliente MCP. Para um endereço, cada pedido leva o token que o servidor exige."""
    if not isinstance(servidor, str) or token is None:
        async with Client(servidor) as cliente:
            yield cliente
        return
    # Os mesmos tempos de espera que o cliente MCP usa quando monta o HTTP sozinho. Ele só
    # segue redirecionamento dentro do mesmo endereço, então o token não vai para outro lugar.
    espera = httpx2.Timeout(30, read=300)
    autorizacao = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(headers=autorizacao, timeout=espera) as http:
        async with Client(streamable_http_client(servidor, http_client=http)) as cliente:
            yield cliente


def busca_por_mcp(servidor, token: str | None = None) -> Buscar:
    """`servidor` é o endereço do servidor MCP (ou, nos testes, o próprio servidor em memória).

    `token` é o que o servidor exige de quem o chama (MCP_SERVER_TOKEN, ADR 0011).
    A única ferramenta que o agente conhece é a do contrato: buscar_conhecimento(pergunta, k).
    """

    async def buscar(pergunta: str, k: int) -> list[Fonte]:
        try:
            async with _conectar(servidor, token) as cliente:
                argumentos = {"pergunta": pergunta, "k": k}
                resultado = await cliente.call_tool("buscar_conhecimento", argumentos)
        except Exception as erro:  # o cliente MCP agrupa falhas de rede de formas variadas
            causa = type(erro).__name__  # ajuda a separar "fora do ar" de defeito no código
            # O cliente MCP não diz quando a recusa foi por token: a dica cobre os dois casos.
            dica = " O MCP_SERVER_TOKEN é o mesmo que o servidor usa?" if token else ""
            raise ErroDeBusca(
                f"Não consegui falar com o servidor MCP ({causa}). Ele está no ar?{dica}"
            ) from erro
        if resultado.is_error:
            mensagens = [bloco.text for bloco in resultado.content if hasattr(bloco, "text")]
            raise ErroDeBusca(" ".join(mensagens) or "A busca falhou.")
        try:
            return [Fonte(**item) for item in resultado.structured_content["resultados"]]
        except (TypeError, KeyError) as erro:
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.") from erro

    return buscar
