"""As conversas do WhatsApp: o que é guardado e o que um repositório precisa saber fazer.

Só entra aqui o mínimo para atender: o telefone (sem ele não há como responder), o texto das
mensagens e as fontes usadas. Ver docs/lgpd.md e o ADR 0010.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from agent.arquivos import Arquivo, Gravacao
from agent.llm import Fonte


class Situacao(StrEnum):
    COM_AGENTE = "com_agente"  # o atendente virtual responde
    AGUARDANDO_HUMANO = "aguardando_humano"  # transferida; ninguém da equipe respondeu ainda
    COM_HUMANO = "com_humano"  # alguém da equipe respondeu; o virtual fica calado


class Autor(StrEnum):
    CLIENTE = "cliente"
    AGENTE = "agente"  # o atendente virtual
    HUMANO = "humano"  # alguém da equipe
    SISTEMA = "sistema"  # avisos automáticos (privacidade, transferência); não vão ao modelo


@dataclass(frozen=True)
class Mensagem:
    autor: Autor
    texto: str
    criada_em: datetime
    fontes: list[Fonte] = field(default_factory=list)


@dataclass(frozen=True)
class Conversa:
    id: str
    telefone: str
    situacao: Situacao
    sem_resposta: int  # quantas vezes seguidas o atendente virtual não soube responder
    criada_em: datetime
    atualizada_em: datetime


@dataclass(frozen=True)
class Resumo:
    """Uma linha da lista de conversas."""

    conversa: Conversa
    mensagens: int
    ultima: Mensagem | None


@dataclass(frozen=True)
class Pendencia:
    """Uma ação que o modelo pediu e espera a confirmação do cliente (ADR 0012).

    Os argumentos não têm `cliente`: ele é preenchido pelo código na hora de executar.
    """

    ferramenta: str
    argumentos: dict[str, str]
    criada_em: datetime
    # O valor que a pergunta mostrou (só na cobrança). Não vai ao servidor: serve para conferir
    # a resposta dele e avisar o cliente se o valor cobrado mudou.
    valor_centavos: int | None = None


class ConversasIndisponiveis(Exception):
    """O banco das conversas falhou. A mensagem já é própria para mostrar à pessoa."""


class Repositorio(Protocol):
    def abrir(self, telefone: str, agora: datetime) -> tuple[Conversa, bool]:
        """Devolve a conversa do telefone, criando se não existir. O segundo valor diz se criou."""

    def obter(self, id: str) -> Conversa | None: ...

    def listar(self) -> list[Resumo]:
        """As que aguardam uma pessoa primeiro; depois, as mais recentes."""

    def mensagens(self, id: str, ultimas: int | None = None) -> list[Mensagem]:
        """Em ordem cronológica. `ultimas` limita às mais recentes."""

    def registrar(self, id: str, mensagem: Mensagem, id_externo: str | None = None) -> bool:
        """Guarda a mensagem. Devolve False se `id_externo` já foi visto (entrega repetida)."""

    def mudar(self, id: str, situacao: Situacao, sem_resposta: int) -> None: ...

    def apagar(self, id: str) -> bool:
        """Apaga a conversa, as mensagens e os arquivos. Devolve False se ela não existia."""

    def apagar_antigas(self, antes_de: datetime) -> int:
        """Apaga mensagens e arquivos anteriores à data e conversas paradas desde antes dela."""

    # --- Arquivos enviados pelo cliente (ver agent/arquivos.py) ---

    def guardar_arquivo(self, id: str, arquivo: Arquivo, conteudo: bytes, maximo: int) -> Gravacao:
        """Guarda junto da conversa, se ela existe e ainda não tem `maximo` arquivos."""

    def arquivos(self, id: str) -> list[Arquivo]:
        """Os arquivos da conversa, sem o conteúdo, em ordem de chegada."""

    def arquivo(self, id: str, arquivo_id: str) -> tuple[Arquivo, bytes] | None:
        """O arquivo e o conteúdo, só se ele for desta conversa."""

    def guardar_pendencia(self, id: str, pendencia: Pendencia) -> None:
        """Uma por conversa: a nova substitui a anterior. Some junto com a conversa."""

    def tomar_pendencia(self, id: str) -> Pendencia | None:
        """Tira e devolve a pendência, de uma vez só: duas chamadas nunca recebem a mesma."""

    def apagar_pendencias(self, antes_de: datetime) -> int:
        """Apaga as pendências criadas antes da data (vencidas). Devolve quantas saíram."""


def mascarar(telefone: str) -> str:
    """Só os quatro últimos dígitos aparecem para quem administra: basta para reconhecer."""
    return "•" * max(len(telefone) - 4, 0) + telefone[-4:]
