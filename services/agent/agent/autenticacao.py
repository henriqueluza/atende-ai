"""Quem pode chamar as rotas da equipe do serviço do agente: um token do ambiente. Ver ADR 0011.

O token é de quem administra o atendimento (hoje, o aplicativo de desktop). Tudo que não é
`/health` exige. Sem o token configurado o serviço não sobe. O webhook do WhatsApp não usa este
módulo: ele confere a assinatura da Meta (ADR 0009) e nunca recebe este token.
"""

import hmac
import logging
import os
from collections.abc import Mapping

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("agent")

VARIAVEL = "AGENT_TOKEN"
TAMANHO_MINIMO = 32
SEM_AUTENTICACAO = frozenset({"/health"})


def token_da_equipe(ambiente: Mapping[str, str] | None = None) -> str:
    """O token que as rotas da equipe exigem, já conferido. O erro nunca repete o valor."""
    ambiente = os.environ if ambiente is None else ambiente
    token = ambiente.get(VARIAVEL) or ""
    simples = token.isascii() and token.isprintable() and " " not in token
    if len(token) < TAMANHO_MINIMO or not simples:
        raise RuntimeError(
            f"{VARIAVEL} precisa ter pelo menos {TAMANHO_MINIMO} caracteres, sem espaço nem "
            "acento. Gere os tokens com: python infra/gerar_tokens.py"
        )
    # O webhook, que recebe a internet, tem o MCP_SERVER_TOKEN. Se os dois fossem iguais, quem
    # tomasse o webhook leria as conversas pelas rotas da equipe.
    if hmac.compare_digest(token.encode(), (ambiente.get("MCP_SERVER_TOKEN") or "").encode()):
        raise RuntimeError(
            f"{VARIAVEL} não pode ser igual ao MCP_SERVER_TOKEN. "
            "Gere os tokens com: python infra/gerar_tokens.py"
        )
    return token


class Autenticacao:
    """Confere o token antes de qualquer rota do serviço, inclusive antes de ler o corpo."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode()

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
        if caminho in SEM_AUTENTICACAO or self._confere(Request(scope)):
            await self.app(scope, receive, send)
            return
        # Só método e caminho, com %r: nada de corpo (a mensagem do cliente) nem de token.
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
