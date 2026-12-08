"""Monta o atendimento do WhatsApp a partir das variáveis de ambiente.

Configuração inválida impede o início, com uma mensagem que diz o que corrigir.
"""

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from agent.atendente import SCORE_MINIMO, Buscar, Ferramentas
from agent.atendimento import Atendimento, Regras
from agent.canal import Canal, CanalFalso, CanalWhatsApp
from agent.cli import ErroDeUso, buscar_no_mcp, escolher_llm, ferramentas_no_mcp
from agent.conversas import Repositorio
from agent.conversas_memoria import ConversasMemoria
from agent.conversas_postgres import ConversasPostgres
from agent.llm import LLM

log = logging.getLogger("agent")

# Versão da Graph API usada no envio. A Meta aposenta versões antigas: ao atualizar, confira
# o registro de mudanças dela e ajuste WHATSAPP_API_VERSAO.
VERSAO_DA_API = "v23.0"


@dataclass(frozen=True)
class WhatsApp:
    """As credenciais da Cloud API. Nenhuma tem valor padrão: todas vêm do ambiente."""

    numero_id: str  # identificador do número na Meta (não é o telefone)
    token: str  # para enviar mensagens
    segredo_do_app: str  # para conferir a assinatura do que chega no webhook
    token_de_verificacao: str  # combinado com a Meta ao cadastrar o webhook
    versao: str


def ler_whatsapp(ambiente: Mapping[str, str] | None = None) -> WhatsApp | None:
    """None quando o canal é o falso (padrão)."""
    ambiente = os.environ if ambiente is None else ambiente
    provedor = ambiente.get("WHATSAPP_PROVIDER") or "fake"
    if provedor == "fake":
        return None
    if provedor != "meta":
        raise ErroDeUso(f"WHATSAPP_PROVIDER desconhecido: {provedor!r}. Use 'fake' ou 'meta'.")
    nomes = ["WHATSAPP_NUMERO_ID", "WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN"]
    faltando = [nome for nome in nomes if not ambiente.get(nome)]
    if faltando:
        raise ErroDeUso(f"WHATSAPP_PROVIDER=meta exige {', '.join(faltando)} no .env.")
    numero_id, token, segredo, verificacao = (ambiente[nome] for nome in nomes)
    versao = ambiente.get("WHATSAPP_API_VERSAO") or VERSAO_DA_API
    # Os dois valores entram no endereço da chamada: só o formato esperado é aceito.
    if not numero_id.isdigit() or not re.fullmatch(r"v\d{1,3}\.\d{1,2}", versao):
        raise ErroDeUso(
            "WHATSAPP_NUMERO_ID precisa ter só dígitos e WHATSAPP_API_VERSAO o formato v23.0."
        )
    if len(verificacao) < 16:
        raise ErroDeUso("WHATSAPP_VERIFY_TOKEN precisa ter pelo menos 16 caracteres.")
    return WhatsApp(numero_id, token, segredo, verificacao, versao)


def montar_atendimento(
    ambiente: Mapping[str, str] | None = None,
    buscar: Buscar | None = None,
    llm: LLM | None = None,
    ferramentas: Ferramentas | None = None,
) -> Atendimento:
    """Sem `buscar` nem `ferramentas`, os dois vêm do servidor MCP do ambiente."""
    ambiente = os.environ if ambiente is None else ambiente
    if buscar is None and ferramentas is None:
        ferramentas = ferramentas_no_mcp(ambiente)
    buscar = buscar or buscar_no_mcp(ambiente)
    return Atendimento(
        _repositorio(ambiente),
        _canal(ambiente),
        buscar,
        llm or escolher_llm(),
        ler_regras(ambiente),
        ferramentas=ferramentas,
    )


def ler_regras(ambiente: Mapping[str, str]) -> Regras:
    padrao = Regras()
    # O nome vai dentro de uma mensagem ao cliente: sem caractere de controle e sem exagero.
    negocio = "".join(letra for letra in ambiente.get("NEGOCIO_NOME") or "" if letra.isprintable())
    try:
        score_minimo = float(ambiente.get("SCORE_MINIMO") or SCORE_MINIMO)
    except ValueError:
        raise ErroDeUso("SCORE_MINIMO precisa ser um número.") from None
    fuso = ambiente.get("NEGOCIO_FUSO") or padrao.fuso
    try:
        ZoneInfo(fuso)
    except (ZoneInfoNotFoundError, ValueError):
        raise ErroDeUso(
            f"NEGOCIO_FUSO desconhecido: {fuso!r}. Exemplo: America/Sao_Paulo."
        ) from None
    return Regras(
        negocio=negocio.strip()[:60],
        retencao_dias=_inteiro(ambiente, "RETENCAO_DIAS", padrao.retencao_dias, 1, 365),
        transferir_apos=_inteiro(ambiente, "TRANSFERIR_APOS", padrao.transferir_apos, 1, 10),
        limite_por_minuto=_inteiro(ambiente, "LIMITE_POR_MINUTO", padrao.limite_por_minuto, 1, 60),
        arquivo_maximo_mb=_inteiro(ambiente, "ARQUIVO_MAXIMO_MB", padrao.arquivo_maximo_mb, 1, 100),
        arquivos_por_conversa=_inteiro(
            ambiente, "ARQUIVOS_POR_CONVERSA", padrao.arquivos_por_conversa, 1, 200
        ),
        score_minimo=score_minimo,
        confirmacao_minutos=_inteiro(
            ambiente, "CONFIRMACAO_MINUTOS", padrao.confirmacao_minutos, 1, 60
        ),
        fuso=fuso,
    )


def _inteiro(ambiente: Mapping[str, str], nome: str, padrao: int, minimo: int, maximo: int) -> int:
    try:
        valor = int(ambiente.get(nome) or padrao)
    except ValueError:
        valor = minimo - 1
    if not minimo <= valor <= maximo:
        raise ErroDeUso(f"{nome} precisa ser um número inteiro entre {minimo} e {maximo}.")
    return valor


def _canal(ambiente: Mapping[str, str]) -> Canal:
    whatsapp = ler_whatsapp(ambiente)
    if whatsapp is None:
        log.warning("WHATSAPP_PROVIDER=fake: as respostas ficam só no histórico, nada é enviado.")
        return CanalFalso()
    cliente = httpx.AsyncClient(
        base_url=f"https://graph.facebook.com/{whatsapp.versao}", timeout=10
    )
    return CanalWhatsApp(whatsapp.numero_id, whatsapp.token, cliente)


def _repositorio(ambiente: Mapping[str, str]) -> Repositorio:
    url = ambiente.get("DATABASE_URL")
    if not url:
        log.warning("DATABASE_URL não definida: conversas em memória (somem no restart).")
        return ConversasMemoria()
    repositorio = ConversasPostgres(url)
    repositorio.preparar()
    return repositorio
