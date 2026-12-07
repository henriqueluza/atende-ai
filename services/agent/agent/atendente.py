"""O núcleo do agente: busca os trechos pelo servidor MCP e pede ao LLM a resposta."""

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from anyio import to_thread
from mcp import Client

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


def busca_por_mcp(servidor) -> Buscar:
    """`servidor` é o endereço do servidor MCP (ou, nos testes, o próprio servidor em memória).

    A única ferramenta que o agente conhece é a do contrato: buscar_conhecimento(pergunta, k).
    """

    async def buscar(pergunta: str, k: int) -> list[Fonte]:
        try:
            async with Client(servidor) as cliente:
                argumentos = {"pergunta": pergunta, "k": k}
                resultado = await cliente.call_tool("buscar_conhecimento", argumentos)
        except Exception as erro:  # o cliente MCP agrupa falhas de rede de formas variadas
            causa = type(erro).__name__  # ajuda a separar "fora do ar" de defeito no código
            raise ErroDeBusca(
                f"Não consegui falar com o servidor MCP ({causa}). Ele está no ar?"
            ) from erro
        if resultado.is_error:
            mensagens = [bloco.text for bloco in resultado.content if hasattr(bloco, "text")]
            raise ErroDeBusca(" ".join(mensagens) or "A busca falhou.")
        try:
            return [Fonte(**item) for item in resultado.structured_content["resultados"]]
        except (TypeError, KeyError) as erro:
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.") from erro

    return buscar
