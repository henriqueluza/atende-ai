"""O webhook do WhatsApp.

Rode com: uvicorn agent.whatsapp:criar_app --factory --port 8003 --no-access-log
(sem log de acesso porque a verificação da Meta traz o token na URL)

É o único serviço feito para ficar exposto à internet, e por isso só tem o webhook: as rotas
de quem administra ficam no serviço do agente (agent.servico), preso em 127.0.0.1. Ver ADR 0009.
"""

import asyncio
import hmac
import json
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from agent.atendimento import Atendimento
from agent.canal import Recebida, assinatura_confere, ler_notificacao
from agent.cli import ErroDeUso, carregar_env
from agent.config import WhatsApp, ler_whatsapp, montar_atendimento

log = logging.getLogger("agent")

# Uma notificação de texto tem poucos KB. Acima disso, nem lê o resto.
CORPO_MAXIMO = 256 * 1024
# De quanto em quanto tempo o que passou do prazo de guarda é apagado.
INTERVALO_DA_LIMPEZA = 60 * 60


def criar_app(atendimento: Atendimento | None = None, whatsapp: WhatsApp | None = None) -> FastAPI:
    """Sem argumentos, lê a configuração do ambiente."""
    carregar_env()
    whatsapp = whatsapp or ler_whatsapp()
    if whatsapp is None:
        raise ErroDeUso("O webhook exige WHATSAPP_PROVIDER=meta e as credenciais no .env.")
    atendimento = atendimento or montar_atendimento()

    # Sem documentação automática: nada além do webhook deve aparecer para a internet.
    app = FastAPI(
        title="atende-ai whatsapp",
        lifespan=limpeza_periodica(atendimento),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/webhook", response_class=PlainTextResponse)
    def verificar(
        modo: str = Query("", alias="hub.mode", max_length=20),
        token: str = Query("", alias="hub.verify_token", max_length=200),
        desafio: str = Query("", alias="hub.challenge", max_length=200),
    ) -> str:
        """A Meta chama uma vez, ao cadastrar o webhook, e espera o desafio de volta."""
        confere = _iguais(token, whatsapp.token_de_verificacao)
        if modo != "subscribe" or not confere:
            raise HTTPException(403, "Verificação recusada.")
        return desafio  # devolvido como texto puro, nunca como HTML

    @app.post("/webhook")
    async def receber(requisicao: Request, tarefas: BackgroundTasks) -> dict[str, str]:
        corpo = await _ler(requisicao)
        assinatura = requisicao.headers.get("x-hub-signature-256")
        if not assinatura_confere(whatsapp.segredo_do_app, corpo, assinatura):
            log.warning("Webhook com assinatura inválida recusado.")
            raise HTTPException(403, "Assinatura inválida.")
        try:
            dados = json.loads(corpo)
        except ValueError:
            raise HTTPException(400, "Corpo fora do formato.") from None
        # Responde logo e trabalha depois: se demorar, a Meta entrega a notificação de novo.
        for recebida in ler_notificacao(dados, whatsapp.numero_id):
            tarefas.add_task(_atender, atendimento, recebida)
        return {"status": "ok"}

    return app


async def _atender(atendimento: Atendimento, recebida: Recebida) -> None:
    try:
        await atendimento.receber(recebida)
    except Exception as erro:  # nada pode derrubar o serviço nem vazar para o log
        # Só o tipo do erro: a mensagem dele poderia trazer telefone ou texto do cliente.
        log.error("Falha ao atender uma mensagem: %s", type(erro).__name__)


async def _ler(requisicao: Request) -> bytes:
    """Lê o corpo até o limite. A assinatura é conferida sobre estes bytes, sem reformatar."""
    corpo = b""
    async for pedaco in requisicao.stream():
        corpo += pedaco
        if len(corpo) > CORPO_MAXIMO:
            raise HTTPException(413, "Corpo grande demais.")
    return corpo


def _iguais(recebido: str, esperado: str) -> bool:
    """Comparação em tempo constante. Em bytes, porque o hmac recusa texto com acento."""
    return hmac.compare_digest(recebido.encode(), esperado.encode())


def limpeza_periodica(atendimento: Atendimento):
    """Enquanto o serviço está no ar, apaga de hora em hora o que passou do prazo de guarda."""

    async def repetir() -> None:
        while True:
            try:
                apagadas = await asyncio.to_thread(atendimento.limpar)
                if apagadas:
                    log.info("Limpeza: %s conversa(s) passaram do prazo de guarda.", apagadas)
            except Exception as erro:
                log.error("Falha na limpeza das conversas: %s", type(erro).__name__)
            await asyncio.sleep(INTERVALO_DA_LIMPEZA)

    @asynccontextmanager
    async def ciclo(_: FastAPI):
        tarefa = asyncio.create_task(repetir())
        yield
        tarefa.cancel()
        with suppress(asyncio.CancelledError):
            await tarefa

    return ciclo
