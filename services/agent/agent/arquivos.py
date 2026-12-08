"""Arquivos que o cliente envia pelo WhatsApp: receber, conferir e baixar. Ver ADR 0012, item 8.

O arquivo fica junto da conversa, para a equipe ver, e nunca entra no acervo. O atendente
virtual não lê o conteúdo: ele não vai ao modelo, não vai ao core-api e não entra em log
(nem o nome do arquivo). As regras de privacidade estão em docs/lgpd.md.

O download da Meta é feito em duas etapas: a consulta do id da mídia, na Graph API, devolve
um endereço; o arquivo é baixado desse endereço. Como o endereço vem de uma resposta externa,
ele só é usado se for `https` e de um domínio da Meta da lista abaixo (proteção contra SSRF),
e o token do WhatsApp nunca é enviado a outro domínio.
"""

import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

import anyio
import httpx
from anyio import to_thread

log = logging.getLogger("agent")
# O httpx registra em INFO o endereço de cada pedido, e o endereço de download da Meta traz
# identificadores do arquivo. Fica em WARNING mesmo que alguém ligue INFO para tudo.
logging.getLogger("httpx").setLevel(logging.WARNING)

MB = 1024 * 1024

# Os tipos aceitos e a extensão que o nome guardado recebe. Nenhum outro entra.
TIPOS_ACEITOS = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}

# A assinatura (primeiros bytes) de cada tipo aceito. O tipo declarado e o nome vêm do cliente;
# o conteúdo é o que manda.
_ASSINATURAS = {
    "application/pdf": b"%PDF-",
    "image/jpeg": b"\xff\xd8\xff",
    "image/png": b"\x89PNG\r\n\x1a\n",
}

# Para onde o endereço de download pode apontar. A documentação da Cloud API mostra os
# arquivos servidos por este domínio. Outro domínio é recusado sem nenhum pedido de rede.
DOMINIOS_DE_DOWNLOAD = frozenset({"lookaside.fbsbx.com"})
# Redirecionamentos seguidos no download, cada um conferido contra a mesma lista.
_REDIRECIONAMENTOS = 3
# Tempo máximo do download inteiro (a consulta e o arquivo), mesmo que chegue aos poucos.
_TEMPO_DO_DOWNLOAD = 60
# O WhatsApp limita a legenda a 1024 caracteres. Acima disso, corta.
_LEGENDA_MAXIMA = 1024


class Motivo(StrEnum):
    TIPO = "tipo"  # tipo não aceito, ou conteúdo que não bate com o tipo declarado
    TAMANHO = "tamanho"
    QUANTIDADE = "quantidade"  # a conversa já tem o máximo de arquivos
    FALHA = "falha"  # não deu para baixar
    SEM_CONVERSA = "sem_conversa"  # a conversa foi apagada no meio: ninguém a quem responder


class Gravacao(StrEnum):
    """O que aconteceu ao guardar um arquivo no repositório."""

    GUARDADO = "guardado"
    CHEIA = "cheia"  # a conversa já tem o máximo de arquivos
    SEM_CONVERSA = "sem_conversa"  # a conversa não existe (apagada durante o download)


class ArquivoRecusado(Exception):
    """O arquivo não foi guardado. `motivo` escolhe o texto fixo que o cliente recebe."""

    def __init__(self, motivo: Motivo) -> None:
        super().__init__(motivo.value)  # só o motivo: nada do arquivo nem do cliente
        self.motivo = motivo


@dataclass(frozen=True)
class Midia:
    """Um documento ou imagem que chegou pelo webhook, ainda não baixado."""

    id: str  # o id da mídia na Meta: com ele se consulta o endereço de download
    tipo: str  # o tipo declarado (ex.: application/pdf), em minúsculas e sem parâmetros
    nome: str | None  # o nome dado pelo cliente (só documento tem); ainda não saneado
    legenda: str | None


@dataclass(frozen=True)
class Arquivo:
    """O que a equipe vê de um arquivo guardado. O conteúdo fica à parte."""

    id: str
    nome: str  # já saneado
    tipo: str  # sempre um de TIPOS_ACEITOS
    tamanho: int  # em bytes
    criado_em: datetime


# --- Textos fixos para o cliente ---

ARQUIVO_RECEBIDO = (
    "Recebi seu arquivo. O atendente virtual não abre arquivos, então passei a conversa para "
    "uma pessoa da equipe, que responde por aqui assim que puder."
)


def texto_da_recusa(motivo: Motivo, maximo_mb: int, por_conversa: int) -> str:
    aceitos = f"Aceito PDF, JPG ou PNG de até {maximo_mb} MB, até {por_conversa} por conversa."
    if motivo == Motivo.QUANTIDADE:
        inicio = "Esta conversa já tem o máximo de arquivos que consigo guardar."
    elif motivo == Motivo.FALHA:
        inicio = "Não consegui baixar seu arquivo. Pode tentar enviar de novo?"
    else:
        inicio = "Não consegui receber esse arquivo."
    return f"{inicio} {aceitos} Se preferir, escreva sua dúvida."


# O que fica no histórico, só para a equipe, quando o arquivo é recusado com a conversa já na
# equipe. O cliente não recebe nada (o virtual fica calado).
_RECUSA_PARA_A_EQUIPE = {
    Motivo.TIPO: "tipo não aceito, ou o conteúdo não é do tipo declarado",
    Motivo.TAMANHO: "acima do tamanho máximo",
    Motivo.QUANTIDADE: "a conversa já tem o máximo de arquivos",
    Motivo.FALHA: "falha ao baixar do WhatsApp",
}


def nota_da_recusa(midia: Midia, motivo: Motivo) -> str:
    """Nota para a equipe: o nome saneado e o motivo. Não é enviada ao cliente."""
    nome = nome_seguro(midia.nome, midia.tipo)
    return (
        f"(nota para a equipe, não enviada ao cliente) O arquivo {nome} não foi guardado: "
        f"{_RECUSA_PARA_A_EQUIPE.get(motivo, 'recusado')}."
    )


def descrever(midia: Midia) -> str:
    """O que fica no histórico como mensagem do cliente: o nome e a legenda, nunca o conteúdo."""
    texto = f"(enviou um arquivo: {nome_seguro(midia.nome, midia.tipo)})"
    return f"{texto} {midia.legenda}" if midia.legenda else texto


# --- Leitura do webhook ---


def ler_midia(mensagem: dict) -> Midia | None:
    """Tira a mídia de uma mensagem do webhook, se for documento ou imagem.

    Formato da Cloud API: {"type": "document", "document": {"id", "mime_type", "sha256",
    "filename", "caption"}}; a imagem tem os mesmos campos, menos `filename`. Áudio, vídeo,
    figurinha e o resto ficam de fora (None): o cliente recebe o pedido para escrever.
    """
    tipo_da_mensagem = mensagem.get("type")
    if tipo_da_mensagem not in ("document", "image"):
        return None
    dados = mensagem.get(tipo_da_mensagem)
    if not isinstance(dados, dict):
        return None
    id, tipo = dados.get("id"), dados.get("mime_type")
    if not _texto_curto(id, 100) or not _texto_curto(tipo, 100):
        return None
    nome = dados.get("filename") if tipo_da_mensagem == "document" else None
    legenda = dados.get("caption")
    legenda = legenda.strip()[:_LEGENDA_MAXIMA] if isinstance(legenda, str) else ""
    return Midia(
        id=id,
        tipo=tipo.split(";")[0].strip().lower(),
        nome=nome if _texto_curto(nome, 1000) else None,
        legenda=legenda or None,
    )


def _texto_curto(valor: Any, maximo: int) -> bool:
    return isinstance(valor, str) and 0 < len(valor) <= maximo


# --- Conferências ---


def tipo_pelo_conteudo(conteudo: bytes) -> str | None:
    """O tipo pelos primeiros bytes. None: não é nenhum dos aceitos."""
    return next((t for t, inicio in _ASSINATURAS.items() if conteudo.startswith(inicio)), None)


def nome_seguro(nome: str | None, tipo: str) -> str:
    """Um nome que não engana ninguém: só letras e números sem acento, ponto, hífen, sublinhado
    e espaço, sem caminho, com até 80 caracteres e com a extensão do tipo de verdade.

    Serve para o histórico, para o banco e para o cabeçalho do download: nada de `../`, aspas,
    quebra de linha ou caractere de controle chega a nenhum deles.
    """
    extensao = TIPOS_ACEITOS.get(tipo, "")
    base = re.split(r"[/\\]", nome or "")[-1]
    sem_acento = unicodedata.normalize("NFKD", base)
    letras = "".join(letra for letra in sem_acento if unicodedata.category(letra) != "Mn")
    limpo = re.sub(r"[^A-Za-z0-9._ -]+", "_", letras)
    limpo = re.sub(r"[ _]{2,}", "_", limpo).strip(" ._-")
    # A extensão que o cliente deu é trocada pela do tipo conferido.
    raiz = limpo.rsplit(".", 1)[0] if "." in limpo else limpo
    # O corte pode deixar ponto, espaço ou sublinhado no fim: tira de novo depois de cortar.
    raiz = raiz.strip(" ._-")[:80].strip(" ._-")
    raiz = raiz or ("imagem" if tipo.startswith("image/") else "documento")
    return raiz + extensao


def conferir_tipo(declarado: str) -> None:
    if declarado not in TIPOS_ACEITOS:
        raise ArquivoRecusado(Motivo.TIPO)


def conferir_conteudo(conteudo: bytes, declarado: str, maximo: int) -> str:
    """Devolve o tipo conferido pelo conteúdo. Recusa se não for o declarado."""
    if len(conteudo) > maximo:
        raise ArquivoRecusado(Motivo.TAMANHO)
    if tipo_pelo_conteudo(conteudo) != declarado:
        raise ArquivoRecusado(Motivo.TIPO)
    return declarado


# --- Receber: conferir, baixar e guardar ---


class Baixador(Protocol):
    async def baixar(self, midia: Midia, maximo: int) -> bytes: ...


class GuardaDeArquivos(Protocol):
    def arquivos(self, id: str) -> list[Arquivo]: ...

    def guardar_arquivo(
        self, id: str, arquivo: Arquivo, conteudo: bytes, maximo: int
    ) -> Gravacao: ...


async def receber_arquivo(
    canal: Baixador,
    repositorio: GuardaDeArquivos,
    conversa_id: str,
    midia: Midia,
    agora: datetime,
    maximo_mb: int,
    por_conversa: int,
) -> Arquivo:
    """Confere, baixa e guarda. Qualquer recusa vira ArquivoRecusado, antes de guardar."""
    conferir_tipo(midia.tipo)  # tipo não aceito nem chega a ser baixado
    if len(await to_thread.run_sync(repositorio.arquivos, conversa_id)) >= por_conversa:
        raise ArquivoRecusado(Motivo.QUANTIDADE)
    maximo = maximo_mb * MB
    try:
        conteudo = await canal.baixar(midia, maximo)
    except ArquivoRecusado:
        raise
    except Exception as erro:  # falha inesperada no download: o cliente recebe a recusa
        log.error("Falha inesperada ao baixar um arquivo: %s", type(erro).__name__)
        raise ArquivoRecusado(Motivo.FALHA) from None
    tipo = conferir_conteudo(conteudo, midia.tipo, maximo)
    arquivo = Arquivo(str(uuid.uuid4()), nome_seguro(midia.nome, tipo), tipo, len(conteudo), agora)
    # O repositório confere a quantidade de novo, junto com a gravação (dois envios ao mesmo tempo).
    guardou = await to_thread.run_sync(
        repositorio.guardar_arquivo, conversa_id, arquivo, conteudo, por_conversa
    )
    if guardou == Gravacao.SEM_CONVERSA:
        raise ArquivoRecusado(Motivo.SEM_CONVERSA)
    if guardou != Gravacao.GUARDADO:
        raise ArquivoRecusado(Motivo.QUANTIDADE)
    return arquivo


# --- Download pela API da Meta ---


def endereco_permitido(endereco: Any) -> httpx.URL | None:
    """O endereço de download, se for seguro usá-lo com o token. None: recusar sem pedir nada.

    Só `https`, só os domínios da lista, sem usuário e senha, sem porta diferente da 443.
    Conferido com o mesmo leitor de endereço que faz o pedido (httpx), para os dois não
    discordarem sobre qual é o domínio.
    """
    if not isinstance(endereco, str | httpx.URL):
        return None
    texto = str(endereco)
    if not 0 < len(texto) <= 2048 or any(ord(letra) < 33 or letra == "\\" for letra in texto):
        return None
    # Tudo dentro do try: ler o domínio também pode falhar (IDNA inválido, por exemplo).
    try:
        url = httpx.URL(texto)
        if (
            url.scheme != "https"
            or url.userinfo
            or url.port not in (None, 443)
            or url.host not in DOMINIOS_DE_DOWNLOAD
        ):
            return None
    except (httpx.InvalidURL, ValueError):
        return None
    return url


async def baixar_da_meta(
    cliente: httpx.AsyncClient, token: str, numero_id: str, midia_id: str, maximo: int
) -> bytes:
    """As duas etapas do download. `cliente` aponta para a Graph API (ver agent/config.py).

    Qualquer falha vira ArquivoRecusado. O log leva só o motivo, nunca o endereço, o token,
    o nome ou o conteúdo.
    """
    if not re.fullmatch(r"\d{1,40}", midia_id):  # o id entra no caminho da chamada
        raise ArquivoRecusado(Motivo.FALHA)
    cabecalhos = {"Authorization": f"Bearer {token}"}
    try:
        with anyio.fail_after(_TEMPO_DO_DOWNLOAD):
            endereco = await _consultar(cliente, cabecalhos, numero_id, midia_id, maximo)
            return await _baixar(cliente, cabecalhos, endereco, maximo)
    except TimeoutError:
        log.warning("Download de arquivo recusado: passou do tempo limite.")
        raise ArquivoRecusado(Motivo.FALHA) from None
    except httpx.HTTPError as erro:
        log.warning("Download de arquivo recusado: %s.", type(erro).__name__)
        raise ArquivoRecusado(Motivo.FALHA) from None


async def _consultar(
    cliente: httpx.AsyncClient, cabecalhos: dict, numero_id: str, midia_id: str, maximo: int
) -> httpx.URL:
    """Etapa 1: GET /{id da mídia} devolve {"url", "mime_type", "sha256", "file_size", "id"}."""
    resposta = await cliente.get(
        f"/{midia_id}", params={"phone_number_id": numero_id}, headers=cabecalhos
    )
    if resposta.status_code != 200:
        log.warning("Download de arquivo recusado: consulta com HTTP %s.", resposta.status_code)
        raise ArquivoRecusado(Motivo.FALHA)
    try:
        dados = resposta.json()
    except ValueError:
        dados = None
    if not isinstance(dados, dict):
        raise ArquivoRecusado(Motivo.FALHA)
    declarado = dados.get("file_size")
    if isinstance(declarado, str) and declarado.isdigit():
        declarado = int(declarado)
    if isinstance(declarado, int) and declarado > maximo:
        raise ArquivoRecusado(Motivo.TAMANHO)  # nem baixa
    endereco = endereco_permitido(dados.get("url"))
    if endereco is None:
        log.warning("Download de arquivo recusado: endereço fora dos domínios da Meta.")
        raise ArquivoRecusado(Motivo.FALHA)
    return endereco


async def _baixar(
    cliente: httpx.AsyncClient, cabecalhos: dict, endereco: httpx.URL, maximo: int
) -> bytes:
    """Etapa 2: o arquivo, lido em pedaços e cortado assim que passa do limite."""
    for _ in range(_REDIRECIONAMENTOS + 1):
        # follow_redirects=False: cada redirecionamento é conferido aqui antes de seguir.
        pedido = cliente.build_request("GET", endereco, headers=cabecalhos)
        resposta = await cliente.send(pedido, stream=True, follow_redirects=False)
        try:
            if resposta.is_redirect:
                proximo = endereco_permitido(_destino(resposta))
                if proximo is None:
                    log.warning("Download de arquivo recusado: redirecionamento para fora.")
                    raise ArquivoRecusado(Motivo.FALHA)
                endereco = proximo
                continue
            if resposta.status_code != 200:
                log.warning("Download de arquivo recusado: HTTP %s.", resposta.status_code)
                raise ArquivoRecusado(Motivo.FALHA)
            tamanho = resposta.headers.get("content-length", "")
            if tamanho.isdigit() and int(tamanho) > maximo:
                raise ArquivoRecusado(Motivo.TAMANHO)
            conteudo = bytearray()
            async for pedaco in resposta.aiter_bytes():
                conteudo += pedaco
                if len(conteudo) > maximo:  # o tamanho declarado mentiu: corta aqui
                    raise ArquivoRecusado(Motivo.TAMANHO)
            return bytes(conteudo)
        finally:
            await resposta.aclose()
    log.warning("Download de arquivo recusado: redirecionamentos demais.")
    raise ArquivoRecusado(Motivo.FALHA)


def _destino(resposta: httpx.Response) -> httpx.URL | None:
    location = resposta.headers.get("location")
    if not location:
        return None
    try:
        return resposta.url.join(location)
    except httpx.InvalidURL:
        return None
