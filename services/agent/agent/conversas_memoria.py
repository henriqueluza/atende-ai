"""Conversas em memória: para os testes e para experimentar sem banco (some no restart)."""

import threading
import uuid
from dataclasses import replace
from datetime import datetime

from agent.arquivos import Arquivo, Gravacao
from agent.conversas import Conversa, Mensagem, Pendencia, Resumo, Situacao


class ConversasMemoria:
    def __init__(self) -> None:
        self._conversas: dict[str, Conversa] = {}
        self._mensagens: dict[str, list[Mensagem]] = {}
        self._vistos: dict[str, str] = {}  # id externo da mensagem -> conversa
        self._pendencias: dict[str, Pendencia] = {}
        self._arquivos: dict[str, list[tuple[Arquivo, bytes]]] = {}
        self._trava = threading.Lock()  # o serviço chama o repositório de mais de uma thread

    def abrir(self, telefone: str, agora: datetime) -> tuple[Conversa, bool]:
        with self._trava:
            for conversa in self._conversas.values():
                if conversa.telefone == telefone:
                    return conversa, False
            conversa = Conversa(str(uuid.uuid4()), telefone, Situacao.COM_AGENTE, 0, agora, agora)
            self._conversas[conversa.id] = conversa
            self._mensagens[conversa.id] = []
            return conversa, True

    def obter(self, id: str) -> Conversa | None:
        with self._trava:
            return self._conversas.get(id)

    def listar(self) -> list[Resumo]:
        with self._trava:
            resumos = [
                Resumo(conversa, len(mensagens), mensagens[-1] if mensagens else None)
                for conversa in self._conversas.values()
                for mensagens in [self._mensagens[conversa.id]]
            ]
        resumos.sort(key=lambda resumo: resumo.conversa.atualizada_em, reverse=True)
        # A ordenação é estável: dentro de cada grupo continua valendo a mais recente primeiro.
        return sorted(resumos, key=lambda r: r.conversa.situacao != Situacao.AGUARDANDO_HUMANO)

    def mensagens(self, id: str, ultimas: int | None = None) -> list[Mensagem]:
        with self._trava:
            mensagens = list(self._mensagens.get(id, []))
        return mensagens if ultimas is None else mensagens[-ultimas:]

    def registrar(self, id: str, mensagem: Mensagem, id_externo: str | None = None) -> bool:
        with self._trava:
            if id not in self._conversas or (id_externo and id_externo in self._vistos):
                return False
            if id_externo:
                self._vistos[id_externo] = id
            self._mensagens[id].append(mensagem)
            self._conversas[id] = replace(self._conversas[id], atualizada_em=mensagem.criada_em)
            return True

    def mudar(self, id: str, situacao: Situacao, sem_resposta: int) -> None:
        with self._trava:
            if id in self._conversas:
                self._conversas[id] = replace(
                    self._conversas[id], situacao=situacao, sem_resposta=sem_resposta
                )

    def apagar(self, id: str) -> bool:
        with self._trava:
            self._mensagens.pop(id, None)
            self._pendencias.pop(id, None)
            self._arquivos.pop(id, None)
            self._vistos = {externo: dona for externo, dona in self._vistos.items() if dona != id}
            return self._conversas.pop(id, None) is not None

    def apagar_antigas(self, antes_de: datetime) -> int:
        with self._trava:
            paradas = [c.id for c in self._conversas.values() if c.atualizada_em < antes_de]
            for id, mensagens in self._mensagens.items():
                self._mensagens[id] = [m for m in mensagens if m.criada_em >= antes_de]
            for id, arquivos in self._arquivos.items():
                self._arquivos[id] = [a for a in arquivos if a[0].criado_em >= antes_de]
        for id in paradas:
            self.apagar(id)
        return len(paradas)

    def guardar_pendencia(self, id: str, pendencia: Pendencia) -> None:
        with self._trava:
            if id in self._conversas:
                self._pendencias[id] = pendencia

    def tomar_pendencia(self, id: str) -> Pendencia | None:
        with self._trava:
            return self._pendencias.pop(id, None)

    def apagar_pendencias(self, antes_de: datetime) -> int:
        with self._trava:
            vencidas = [id for id, p in self._pendencias.items() if p.criada_em < antes_de]
            for id in vencidas:
                del self._pendencias[id]
            return len(vencidas)

    def guardar_arquivo(self, id: str, arquivo: Arquivo, conteudo: bytes, maximo: int) -> Gravacao:
        with self._trava:
            if id not in self._conversas:
                return Gravacao.SEM_CONVERSA
            arquivos = self._arquivos.setdefault(id, [])
            if len(arquivos) >= maximo:
                return Gravacao.CHEIA
            arquivos.append((arquivo, conteudo))
            return Gravacao.GUARDADO

    def arquivos(self, id: str) -> list[Arquivo]:
        with self._trava:
            return [arquivo for arquivo, _ in self._arquivos.get(id, [])]

    def arquivo(self, id: str, arquivo_id: str) -> tuple[Arquivo, bytes] | None:
        with self._trava:
            return next((a for a in self._arquivos.get(id, []) if a[0].id == arquivo_id), None)
