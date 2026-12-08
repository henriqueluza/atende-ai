"""O núcleo do agente: busca os trechos pelo servidor MCP e pede ao LLM a resposta.

Também é daqui que o agente lista e chama as outras ferramentas do servidor (ADR 0012).
"""

import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

import httpx2
from anyio import to_thread
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from agent.llm import CLIENTE, LLM, SEM_RESPOSTA, Fala, Ferramenta, Fonte

log = logging.getLogger("agent")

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


class ResultadoDesconhecido(ErroDeBusca):
    """O pedido saiu daqui, mas a resposta se perdeu: a ação pode ter acontecido ou não."""


class ErroDeFerramenta(Exception):
    """A ferramenta recusou o pedido. A mensagem é a frase do servidor, própria para o cliente."""


# Quando o servidor não manda uma frase pronta (falha interna, argumento recusado), o cliente
# lê esta. O detalhe fica no log do servidor MCP.
FALHA_DA_FERRAMENTA = "Não consegui concluir esse pedido agora. Tente de novo em instantes."

# Segundos esperando a resposta. A busca usa o mesmo do cliente MCP; uma ação espera pouco,
# porque o cliente está do outro lado aguardando e um resultado desconhecido vai para a equipe.
LEITURA_PADRAO = 300
LEITURA_DA_ACAO = 30


class Ferramentas(Protocol):
    """As ferramentas do servidor MCP, além da busca. Ver ADR 0012."""

    async def listar(self) -> list[Ferramenta]: ...

    async def chamar(self, nome: str, argumentos: dict, leitura: float = LEITURA_PADRAO) -> dict:
        """Devolve o resultado estruturado. Recusa vira ErroDeFerramenta; rede, ErroDeBusca.

        Quando o pedido já saiu e a resposta se perdeu (demora, conexão caída, resposta fora
        do contrato), o erro é ResultadoDesconhecido.
        """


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
    fontes = await buscar_fontes(pergunta, buscar, k, score_minimo, conversa)
    if not fontes:
        # Sem trecho relevante, nem chama o modelo: melhor dizer que não sabe do que inventar.
        return Resposta(SEM_RESPOSTA, [])
    # A chamada ao modelo bloqueia: roda fora do laço de eventos.
    texto = await to_thread.run_sync(llm.responder, pergunta, fontes, conversa)
    return Resposta(texto, fontes)


async def buscar_fontes(
    pergunta: str, buscar: Buscar, k: int, score_minimo: float, conversa: Sequence[Fala] = ()
) -> list[Fonte]:
    """Os trechos relevantes do acervo, com a segunda tentativa para perguntas de continuação."""
    fontes = await _relevantes(pergunta, buscar, k, score_minimo)
    anterior = next((fala.texto for fala in reversed(conversa) if fala.quem == CLIENTE), None)
    if not fontes and anterior and _CONTINUACAO.match(pergunta):
        # "E aos sábados?" sozinha não acha nada: tenta de novo junto com a pergunta anterior.
        # Só quando a frase começa como continuação: juntar sempre faria uma pergunta nova,
        # sem resposta no acervo, receber a resposta da anterior.
        juntas = f"{anterior} {pergunta}"[:PERGUNTA_MAXIMA]
        fontes = await _relevantes(juntas, buscar, k, score_minimo)
    return fontes


async def _relevantes(pergunta: str, buscar: Buscar, k: int, score_minimo: float) -> list[Fonte]:
    return [fonte for fonte in await buscar(pergunta, k) if fonte.score >= score_minimo]


@asynccontextmanager
async def _conectar(
    servidor, token: str | None, leitura: float = LEITURA_PADRAO
) -> AsyncIterator[Client]:
    """Abre o cliente MCP. Para um endereço, cada pedido leva o token que o servidor exige."""
    if not isinstance(servidor, str) or token is None:
        async with Client(servidor) as cliente:
            yield cliente
        return
    # Os mesmos tempos de espera que o cliente MCP usa quando monta o HTTP sozinho. Ele só
    # segue redirecionamento dentro do mesmo endereço, então o token não vai para outro lugar.
    espera = httpx2.Timeout(30, read=leitura)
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
            raise _fora_do_ar(erro, token) from erro
        if resultado.is_error:
            mensagens = [bloco.text for bloco in resultado.content if hasattr(bloco, "text")]
            raise ErroDeBusca(" ".join(mensagens) or "A busca falhou.")
        try:
            return [Fonte(**item) for item in resultado.structured_content["resultados"]]
        except (TypeError, KeyError) as erro:
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.") from erro

    return buscar


def _fora_do_ar(erro: Exception, token: str | None) -> ErroDeBusca:
    causa = type(erro).__name__  # ajuda a separar "fora do ar" de defeito no código
    # O cliente MCP não diz quando a recusa foi por token: a dica cobre os dois casos.
    dica = " O MCP_SERVER_TOKEN é o mesmo que o servidor usa?" if token else ""
    return ErroDeBusca(f"Não consegui falar com o servidor MCP ({causa}). Ele está no ar?{dica}")


class _FerramentasPorMcp:
    def __init__(self, servidor, token: str | None) -> None:
        self._servidor, self._token = servidor, token

    async def listar(self) -> list[Ferramenta]:
        try:
            async with _conectar(self._servidor, self._token) as cliente:
                lista = await cliente.list_tools()
        except Exception as erro:
            raise _fora_do_ar(erro, self._token) from erro
        return [
            Ferramenta(item.name, item.description or "", dict(item.input_schema or {}))
            for item in lista.tools
        ]

    async def chamar(self, nome: str, argumentos: dict, leitura: float = LEITURA_PADRAO) -> dict:
        enviado, resultado = False, None
        try:
            async with _conectar(self._servidor, self._token, leitura) as cliente:
                enviado = True  # daqui em diante o servidor pode ter recebido o pedido
                resultado = await cliente.call_tool(nome, argumentos)
        except Exception as erro:
            if resultado is None:  # com o resultado em mãos, falha ao fechar não importa
                if enviado and not _nao_conectou(erro):
                    log.error("Sem resposta de %s depois do envio: %s", nome, type(erro).__name__)
                    raise ResultadoDesconhecido(
                        "O servidor MCP não respondeu a tempo. O pedido pode ter sido feito."
                    ) from erro
                raise _fora_do_ar(erro, self._token) from erro
        if resultado.is_error:
            texto = " ".join(b.text for b in resultado.content if hasattr(b, "text"))
            frase = _frase_do_servidor(nome, texto)
            if frase is None:
                # Só o nome: a mensagem do servidor pode repetir o que o cliente escreveu.
                log.warning("A ferramenta %s falhou sem uma frase para o cliente.", nome)
            raise ErroDeFerramenta(frase or FALHA_DA_FERRAMENTA)
        estruturado = resultado.structured_content
        if estruturado is None:  # ferramenta que devolve dict solto manda o JSON como texto
            try:
                estruturado = json.loads(resultado.content[0].text)
            except (IndexError, AttributeError, ValueError):
                estruturado = None
        if not isinstance(estruturado, dict):
            # O servidor recebeu e respondeu: se era uma ação, ela pode ter acontecido.
            raise ResultadoDesconhecido("O servidor MCP respondeu fora do contrato.")
        return estruturado


def _nao_conectou(erro: BaseException) -> bool:
    """A falha foi ao abrir a conexão, então o pedido não chegou ao servidor."""
    vistos: set[int] = set()
    pendentes = [erro]
    while pendentes:
        atual = pendentes.pop()
        if atual is None or id(atual) in vistos:
            continue
        vistos.add(id(atual))
        if isinstance(atual, httpx2.ConnectError | httpx2.ConnectTimeout):
            return True
        pendentes += [atual.__cause__, atual.__context__]
        pendentes += list(getattr(atual, "exceptions", ()))  # ExceptionGroup do anyio
    return False


def _frase_do_servidor(nome: str, texto: str) -> str | None:
    """A frase de um ToolError do servidor, se for mesmo uma frase pronta para o cliente.

    O SDK do MCP põe "Error executing tool <nome>: " antes da frase. Sem esse formato (falha
    interna) ou com o relatório de validação dos argumentos, nada do texto vai ao cliente.
    """
    prefixo = f"Error executing tool {nome}: "
    if not texto.startswith(prefixo):
        return None
    frase = texto[len(prefixo) :].strip()
    if not frase or len(frase) > 300 or "validation error" in frase.lower():
        return None
    if any(not letra.isprintable() for letra in frase):  # quebra de linha, controle
        return None
    return frase


def ferramentas_por_mcp(servidor, token: str | None = None) -> Ferramentas:
    """Listar e chamar as ferramentas do servidor MCP pelo nome. Mesmo cliente da busca."""
    return _FerramentasPorMcp(servidor, token)
