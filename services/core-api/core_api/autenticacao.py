"""Quem pode chamar o núcleo: dois tokens lidos do ambiente. Ver ADR 0011.

- O token de administração faz tudo: enviar, listar e apagar documentos, avaliar e buscar
  também no conteúdo interno. É de quem administra o acervo (aplicativo e linha de comando).
- O token de busca só faz `GET /busca` no conteúdo público. É do servidor MCP, por onde o
  atendente chega: mesmo que ele seja comprometido, com este token não se lê documento interno.

Tudo que não é `/health` exige um dos dois. Rota nova nasce exigindo o de administração.
"""

import hmac
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("core_api")

TAMANHO_MINIMO = 32
VARIAVEL_ADMIN = "CORE_API_TOKEN_ADMIN"
VARIAVEL_BUSCA = "CORE_API_TOKEN_BUSCA"
SEM_AUTENTICACAO = frozenset({"/health"})


class Papel(Enum):
    ADMIN = "admin"
    BUSCA = "busca"


@dataclass(frozen=True)
class Tokens:
    # repr=False: o valor não pode aparecer num log ou numa mensagem de erro.
    admin: str = field(repr=False)
    busca: str = field(repr=False)

    def __post_init__(self) -> None:
        for variavel, valor in ((VARIAVEL_ADMIN, self.admin), (VARIAVEL_BUSCA, self.busca)):
            simples = valor.isascii() and valor.isprintable() and " " not in valor
            if len(valor) < TAMANHO_MINIMO or not simples:
                raise RuntimeError(
                    f"{variavel} precisa ter pelo menos {TAMANHO_MINIMO} caracteres, sem espaço "
                    "nem acento. Gere os tokens com: python infra/gerar_tokens.py"
                )
        if hmac.compare_digest(self.admin.encode(), self.busca.encode()):
            raise RuntimeError(
                f"{VARIAVEL_ADMIN} e {VARIAVEL_BUSCA} precisam ser diferentes: o de busca vai "
                "para o servidor MCP e não pode dar acesso de administração."
            )

    def papel_de(self, cabecalho: str | None) -> Papel | None:
        """O papel de quem enviou `Authorization: Bearer <token>`, ou None se não confere."""
        esquema, _, recebido = (cabecalho or "").partition(" ")
        if esquema.lower() != "bearer":
            return None
        # Em bytes, porque o hmac recusa texto com acento. As duas comparações sempre rodam,
        # em tempo constante: o tempo de resposta não revela qual token chegou perto.
        em_bytes = recebido.encode()
        e_admin = hmac.compare_digest(em_bytes, self.admin.encode())
        e_busca = hmac.compare_digest(em_bytes, self.busca.encode())
        if e_admin:
            return Papel.ADMIN
        if e_busca:
            return Papel.BUSCA
        return None


def tokens_do_ambiente(ambiente: Mapping[str, str] | None = None) -> Tokens:
    """Sem os dois tokens o serviço não sobe: não existe modo sem autenticação."""
    ambiente = os.environ if ambiente is None else ambiente
    return Tokens(
        admin=ambiente.get(VARIAVEL_ADMIN) or "", busca=ambiente.get(VARIAVEL_BUSCA) or ""
    )


class Autenticacao:
    """Confere o token antes de qualquer rota, inclusive antes de ler o corpo da requisição."""

    def __init__(self, app: ASGIApp, tokens: Tokens) -> None:
        self.app = app
        self.tokens = tokens

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # Não há rota de outro tipo (websocket). Se um dia houver, nasce fechada.
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        requisicao = Request(scope)
        # O caminho exatamente como o roteador vai ler, e não `requisicao.url.path`, que passa
        # por uma URL remontada com o cabeçalho Host (um valor escolhido por quem chama).
        caminho: str = scope["path"]
        if caminho in SEM_AUTENTICACAO:
            await self.app(scope, receive, send)
            return

        papel = self.tokens.papel_de(requisicao.headers.get("authorization"))
        if papel is None:
            # Só método e caminho, com %r: a query traz a pergunta do cliente (dado pessoal) e
            # o caminho pode trazer quebra de linha para forjar uma entrada de log.
            log.warning("Recusado sem token válido: %s %r", requisicao.method, caminho[:100])
            recusa = JSONResponse(
                {"detail": "Token ausente ou inválido."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await recusa(scope, receive, send)
            return
        if papel is Papel.BUSCA and not _busca_publica(requisicao, caminho):
            log.warning("Token de busca recusado em: %s %r", requisicao.method, caminho[:100])
            recusa = JSONResponse(
                {"detail": "Este token só permite a busca no conteúdo público."}, status_code=403
            )
            await recusa(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _busca_publica(requisicao: Request, caminho: str) -> bool:
    """GET /busca sem `visibilidade` (que vale `publico`) ou só com `visibilidade=publico`."""
    if requisicao.method != "GET" or caminho != "/busca":
        return False
    return all(valor == "publico" for valor in requisicao.query_params.getlist("visibilidade"))
