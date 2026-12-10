"""Quem pode chamar o servidor MCP: um token lido do ambiente. Ver ADR 0011.

O token é do atendente (serviço do agente, webhook do WhatsApp e linha de comando). Tudo que
não é `/health` exige. Sem o token configurado o servidor não sobe.
"""

import hmac
import logging
import os
from collections.abc import Mapping

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("mcp_server")

TAMANHO_MINIMO = 32
SEM_AUTENTICACAO = frozenset({"/health"})


def token_do_ambiente(variavel: str, ambiente: Mapping[str, str] | None = None) -> str:
    """O token de `variavel`, já conferido. A mensagem de erro nunca repete o valor."""
    ambiente = os.environ if ambiente is None else ambiente
    token = ambiente.get(variavel) or ""
    simples = token.isascii() and token.isprintable() and " " not in token
    if len(token) < TAMANHO_MINIMO or not simples:
        raise RuntimeError(
            f"{variavel} precisa ter pelo menos {TAMANHO_MINIMO} caracteres, sem espaço nem "
            "acento. Gere os tokens com: python infra/gerar_tokens.py"
        )
    return token


class Autenticacao:
    """Confere o token antes de qualquer rota do servidor, inclusive antes de ler o corpo."""

    def __init__(
        self, app: ASGIApp, token: str, abertas: frozenset[str] = SEM_AUTENTICACAO
    ) -> None:
        """`abertas`: os caminhos exatos que dispensam o token. Por padrão, só /health."""
        self.app = app
        self.token = token.encode()
        self.abertas = abertas

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # Não há rota de outro tipo (websocket). Se um dia houver, nasce fechada.
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        # O caminho exatamente como o roteador vai ler (não o da URL remontada com o Host).
        caminho: str = scope["path"]
        if caminho in self.abertas or self._confere(Request(scope)):
            await self.app(scope, receive, send)
            return
        # Só método e caminho, com %r: nada de corpo (a pergunta do cliente) nem de token.
        log.warning("Recusado sem token válido: %s %r", scope["method"], caminho[:100])
        recusa = JSONResponse(
            {"detail": "Token ausente ou inválido."},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await recusa(scope, receive, send)

    def _confere(self, requisicao: Request) -> bool:
        esquema, _, recebido = (requisicao.headers.get("authorization") or "").partition(" ")
        # Em bytes e em tempo constante: o tempo de resposta não revela o quanto acertou.
        return esquema.lower() == "bearer" and hmac.compare_digest(recebido.encode(), self.token)
