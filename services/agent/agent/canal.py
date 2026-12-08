"""Por onde as mensagens saem e como as do WhatsApp chegam. Ver ADR 0009.

Interface pequena, com versão falsa (padrão, sem rede e sem chave) e a API oficial do
WhatsApp (Cloud API, da Meta).
"""

import hashlib
import hmac
import logging
from collections import deque
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from agent.arquivos import ArquivoRecusado, Midia, Motivo, baixar_da_meta, ler_midia

log = logging.getLogger("agent")

# O WhatsApp recusa texto maior que isso numa mensagem.
TAMANHO_MAXIMO = 4096


class ErroDeCanal(Exception):
    """A mensagem não foi entregue. O texto já é próprio para mostrar a quem administra."""


class Canal(Protocol):
    async def enviar(self, telefone: str, texto: str) -> None: ...

    async def baixar(self, midia: Midia, maximo: int) -> bytes:
        """O conteúdo da mídia, com até `maximo` bytes. Falha vira ArquivoRecusado."""


class CanalFalso:
    """Não envia nada: guarda o que seria enviado. Para os testes e para rodar sem chave."""

    def __init__(self) -> None:
        # Só as últimas: num serviço que fica dias no ar, a lista não pode crescer sem fim.
        self.enviadas: deque[tuple[str, str]] = deque(maxlen=1000)
        # O que a Meta devolveria para cada id de mídia. Id que não está aqui: falha no download.
        self.midias: dict[str, bytes] = {}

    async def enviar(self, telefone: str, texto: str) -> None:
        self.enviadas.append((telefone, texto))

    async def baixar(self, midia: Midia, maximo: int) -> bytes:
        conteudo = self.midias.get(midia.id)
        if conteudo is None:
            raise ArquivoRecusado(Motivo.FALHA)
        if len(conteudo) > maximo:  # o mesmo corte do download de verdade
            raise ArquivoRecusado(Motivo.TAMANHO)
        return conteudo


class CanalWhatsApp:
    def __init__(self, numero_id: str, token: str, cliente: httpx.AsyncClient) -> None:
        """`cliente` já aponta para a Graph API na versão escolhida (ver agent/config.py)."""
        self._numero_id = numero_id
        self._caminho = f"/{numero_id}/messages"
        self._token = token
        self._cabecalhos = {"Authorization": f"Bearer {token}"}
        self._cliente = cliente

    async def baixar(self, midia: Midia, maximo: int) -> bytes:
        """Em duas etapas, só de domínios da Meta. Ver agent/arquivos.py."""
        return await baixar_da_meta(self._cliente, self._token, self._numero_id, midia.id, maximo)

    async def enviar(self, telefone: str, texto: str) -> None:
        corpo = {
            "messaging_product": "whatsapp",
            "to": telefone,
            "type": "text",
            # Sem prévia de link: o texto pode citar endereços vindos de documentos.
            "text": {"body": texto[:TAMANHO_MAXIMO], "preview_url": False},
        }
        try:
            resposta = await self._cliente.post(self._caminho, json=corpo, headers=self._cabecalhos)
        except httpx.HTTPError as erro:
            # O log leva só o tipo do erro: nem telefone, nem texto, nem a credencial.
            log.error("Falha ao enviar pelo WhatsApp: %s", type(erro).__name__)
            raise ErroDeCanal("Não consegui falar com o WhatsApp. Confira a rede.") from None
        if resposta.status_code >= 400:
            codigo = _codigo_do_erro(resposta)
            log.error(
                "O WhatsApp recusou o envio: HTTP %s (código %s)", resposta.status_code, codigo
            )
            raise ErroDeCanal(_explicar(resposta.status_code, codigo))


# Códigos de erro da Cloud API que quem administra consegue resolver.
_FORA_DA_JANELA = 131047


def _codigo_do_erro(resposta: httpx.Response) -> int | None:
    try:
        codigo = resposta.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None
    return codigo if isinstance(codigo, int) else None


def _explicar(status: int, codigo: int | None) -> str:
    if codigo == _FORA_DA_JANELA:
        return (
            "O WhatsApp só deixa responder até 24 horas depois da última mensagem do cliente. "
            "Essa conversa passou do prazo."
        )
    if status in (401, 403):
        return "O WhatsApp recusou a credencial. Confira WHATSAPP_TOKEN."
    if status == 429:
        return "Limite de envio do WhatsApp atingido. Tente de novo em instantes."
    return f"O WhatsApp recusou o envio (erro {status})."


def assinatura_confere(segredo: str, corpo: bytes, assinatura: str | None) -> bool:
    """Confere o cabeçalho X-Hub-Signature-256: prova que o corpo veio mesmo da Meta."""
    if not assinatura or not assinatura.startswith("sha256="):
        return False
    esperada = hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()
    try:
        # Comparação em tempo constante, para não revelar quantos caracteres acertaram.
        return hmac.compare_digest(esperada, assinatura.removeprefix("sha256="))
    except TypeError:  # assinatura com caractere fora do ASCII
        return False


@dataclass(frozen=True)
class Recebida:
    """Uma mensagem que chegou de um cliente."""

    id: str  # identificador dado pelo WhatsApp; serve para reconhecer entrega repetida
    telefone: str
    texto: str | None  # None: não era texto (áudio, imagem, figurinha...)
    midia: Midia | None = None  # documento ou imagem (ver agent/arquivos.py)


def ler_notificacao(dados: Any, numero_id: str) -> list[Recebida]:
    """Tira as mensagens de clientes do corpo que a Meta envia ao webhook.

    Tudo que não tem o formato esperado é ignorado: o corpo vem de fora. Avisos de entrega e
    leitura (`statuses`) e notificações de outro número também ficam de fora.
    """
    recebidas = []
    for valor in _valores(dados):
        if _campo(valor, "metadata", "phone_number_id") != numero_id:
            continue
        mensagens = valor.get("messages")
        for mensagem in mensagens if isinstance(mensagens, list) else []:
            if not isinstance(mensagem, dict):
                continue
            id, telefone = mensagem.get("id"), mensagem.get("from")
            if (
                not _texto_curto(id, 200)
                or not _texto_curto(telefone, 20)
                or not telefone.isdigit()
            ):
                continue
            texto = _campo(mensagem, "text", "body") if mensagem.get("type") == "text" else None
            texto = texto if isinstance(texto, str) else None
            recebidas.append(Recebida(id, telefone, texto, ler_midia(mensagem)))
    return recebidas


def _valores(dados: Any) -> list[dict]:
    valores = []
    entradas = dados.get("entry") if isinstance(dados, dict) else None
    for entrada in entradas if isinstance(entradas, list) else []:
        mudancas = entrada.get("changes") if isinstance(entrada, dict) else None
        for mudanca in mudancas if isinstance(mudancas, list) else []:
            valor = mudanca.get("value") if isinstance(mudanca, dict) else None
            if isinstance(valor, dict):
                valores.append(valor)
    return valores


def _campo(dados: dict, chave: str, dentro: str) -> Any:
    valor = dados.get(chave)
    return valor.get(dentro) if isinstance(valor, dict) else None


def _texto_curto(valor: Any, maximo: int) -> bool:
    return isinstance(valor, str) and 0 < len(valor) <= maximo
