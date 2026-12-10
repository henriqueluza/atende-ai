"""O atendimento pelo WhatsApp: o que fazer com cada mensagem que chega. Ver ADR 0010.

Junta as peças: o repositório de conversas, o canal por onde as respostas saem e o núcleo do
agente (busca pelo servidor MCP + LLM). As regras de privacidade estão em docs/lgpd.md.

Quando o servidor MCP oferece ferramentas de agenda, o modelo pode usá-las, e as ações só rodam
depois do "sim" do cliente, decidido aqui em código (ADR 0012).
"""

import logging
import re
import unicodedata
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import anyio
from anyio import to_thread

from agent.acoes import (
    NADA_FEITO,
    NAO_CONSEGUI,
    ArgumentoInvalido,
    Esgotada,
    Pedida,
    conduzir,
    executar,
    oferecidas,
    registro,
)
from agent.agenda_da_equipe import agenda_da_conversa, e_uuid
from agent.arquivos import (
    ARQUIVO_RECEBIDO,
    Arquivo,
    ArquivoRecusado,
    Midia,
    Motivo,
    descrever,
    nota_da_recusa,
    receber_arquivo,
    texto_da_recusa,
)
from agent.atendente import (
    PERGUNTA_MAXIMA,
    SCORE_MINIMO,
    Buscar,
    ErroDeBusca,
    Ferramentas,
    ResultadoDesconhecido,
    buscar_fontes,
    responder,
)
from agent.canal import TAMANHO_MAXIMO, Canal, Recebida
from agent.conversas import Autor, Conversa, Mensagem, Pendencia, Repositorio, Resumo, Situacao
from agent.llm import ATENDENTE, CLIENTE, LLM, SEM_RESPOSTA, ErroDoLLM, Fala, Fonte

log = logging.getLogger("agent")


@dataclass(frozen=True)
class Regras:
    negocio: str = ""  # nome do negócio, para o atendente se apresentar
    retencao_dias: int = 30  # depois disso as mensagens são apagadas
    transferir_apos: int = 2  # respostas "não sei" seguidas até chamar uma pessoa
    devolver_apos_horas: int = 24  # conversa com a equipe parada por esse tempo volta ao virtual
    limite_por_minuto: int = 10  # mensagens de um mesmo cliente; acima disso são ignoradas
    historico: int = 6  # falas anteriores que o modelo recebe
    k: int = 3
    score_minimo: float = SCORE_MINIMO
    confirmacao_minutos: int = 10  # depois disso a ação pendente não vale mais
    fuso: str = "America/Sao_Paulo"  # do negócio: é nele que "amanhã" e "14h" fazem sentido
    arquivo_maximo_mb: int = 10  # tamanho máximo de um arquivo enviado pelo cliente
    arquivos_por_conversa: int = 20


class ConversaNaoEncontrada(Exception):
    pass


SO_TEXTO = "Por enquanto só consigo ler mensagens de texto. Pode escrever sua dúvida?"
MUITO_LONGA = "Sua mensagem ficou longa demais para mim. Pode resumir a dúvida em poucas frases?"
PROBLEMA = "Estou com um problema técnico agora. Tente de novo em alguns instantes, por favor."
OLA = "Olá! Como posso ajudar?"
DE_NADA = "Por nada! Se precisar, é só chamar."
NAO_SEI = (
    "Não encontrei essa informação. Pode perguntar de outro jeito? "
    'Se preferir falar com uma pessoa da equipe, escreva "atendente".'
)
TRANSFERIDA = "Certo! Chamei uma pessoa da equipe. Ela responde por aqui assim que puder."
NAO_SEI_TRANSFERIDA = (
    "Não consegui ajudar com isso, então chamei uma pessoa da equipe. "
    "Ela responde por aqui assim que puder."
)
SEM_CONFIRMACAO = (
    "Não consegui confirmar se o seu pedido foi concluído. Chamei uma pessoa da equipe para "
    "conferir, e ela responde por aqui assim que puder."
)
DADOS_APAGADOS = (
    "Pronto: apaguei esta conversa e os seus dados dos nossos registros. "
    "Se escrever de novo, começamos do zero."
)
TEXTO_QUE_NAO_E_TEXTO = "(mensagem que não é texto)"


def aviso_de_privacidade(regras: Regras) -> str:
    """Primeira mensagem de toda conversa: quem responde, o que fica guardado e como sair."""
    quem = f"o atendente virtual de {regras.negocio}" if regras.negocio else "um atendente virtual"
    return (
        f"Olá! Sou {quem} e respondo com base nas informações do negócio. "
        f"Esta conversa fica guardada por até {regras.retencao_dias} dias, só para o atendimento. "
        'Para falar com uma pessoa, escreva "atendente". '
        'Para apagar seus dados, escreva "apagar meus dados". Como posso ajudar?'
    )


class Atendimento:
    def __init__(
        self,
        repositorio: Repositorio,
        canal: Canal,
        buscar: Buscar,
        llm: LLM,
        regras: Regras | None = None,
        agora: Callable[[], datetime] = lambda: datetime.now(UTC),
        ferramentas: Ferramentas | None = None,
    ) -> None:
        self._repositorio = repositorio
        self._canal = canal
        self._buscar = buscar
        self._ferramentas = ferramentas  # sem elas, só busca e redação, como na Etapa 3
        self._llm = llm
        self._regras = regras or Regras()
        self._agora = agora
        self._chegadas: dict[str, list[datetime]] = {}
        self._em_atendimento: dict[str, tuple[anyio.Lock, int]] = {}  # telefone -> trava, usos
        # Vários arquivos chegando juntos: só um confirma e transfere (ver _receber_arquivo).
        self._trava_dos_arquivos = anyio.Lock()

    def _passou_do_limite(self, telefone: str, agora: datetime) -> bool:
        """Conta tudo que chega de cada telefone no último minuto, só na memória do processo.

        Fica fora do banco de propósito: assim "apagar meus dados" não zera a contagem, e o
        telefone de quem apagou os dados some daqui sozinho em um minuto.
        """
        desde = agora - timedelta(minutes=1)
        self._chegadas = {
            de: recentes
            for de, horas in self._chegadas.items()
            if (recentes := [hora for hora in horas if hora >= desde])
        }
        chegadas = self._chegadas.setdefault(telefone, [])
        if len(chegadas) >= self._regras.limite_por_minuto:
            return True
        chegadas.append(agora)
        return False

    async def receber(self, recebida: Recebida) -> None:
        """Trata uma mensagem de cliente. Entrega repetida da mesma mensagem não faz nada.

        As mensagens de uma mesma conversa (um telefone, uma conversa) são tratadas uma de cada
        vez: assim uma não troca a ação pendente debaixo da pergunta que a outra mostrou.
        """
        async with self._uma_de_cada_vez(recebida.telefone):
            await self._receber(recebida)

    @asynccontextmanager
    async def _uma_de_cada_vez(self, telefone: str) -> AsyncIterator[None]:
        """Trava por conversa, só neste processo. Some quando ninguém mais a espera."""
        trava, usos = self._em_atendimento.get(telefone, (anyio.Lock(), 0))
        self._em_atendimento[telefone] = (trava, usos + 1)
        try:
            async with trava:
                yield
        finally:
            trava, usos = self._em_atendimento[telefone]
            if usos == 1:
                del self._em_atendimento[telefone]
            else:
                self._em_atendimento[telefone] = (trava, usos - 1)

    async def _receber(self, recebida: Recebida) -> None:
        regras, agora = self._regras, self._agora()
        if self._passou_do_limite(recebida.telefone, agora):
            # Não guarda nem responde: protege o banco e a conta do modelo de uma enxurrada.
            log.warning("Um cliente passou do limite de mensagens por minuto.")
            return
        conversa, nova = await _fora(self._repositorio.abrir, recebida.telefone, agora)

        texto = (recebida.texto or "").strip()
        if _pede_para_apagar(texto):
            # Direito de eliminação (LGPD): vale em qualquer situação e nada fica guardado.
            await _fora(self._repositorio.apagar, conversa.id)
            await self._canal.enviar(recebida.telefone, DADOS_APAGADOS)
            log.info("Conversa %s apagada a pedido do cliente.", conversa.id)
            return

        recebido = descrever(recebida.midia) if recebida.midia else texto or TEXTO_QUE_NAO_E_TEXTO
        do_cliente = Mensagem(Autor.CLIENTE, recebido[:TAMANHO_MAXIMO], agora)
        if not await _fora(self._repositorio.registrar, conversa.id, do_cliente, recebida.id):
            return  # o WhatsApp entregou a mesma mensagem de novo
        if nova:
            await self._dizer(conversa, Autor.SISTEMA, aviso_de_privacidade(regras))

        if conversa.situacao != Situacao.COM_AGENTE:
            parada_ha = agora - conversa.atualizada_em
            if parada_ha < timedelta(hours=regras.devolver_apos_horas):
                if recebida.midia:  # a equipe vê o arquivo, mas o virtual não diz nada
                    await self._receber_arquivo(conversa, recebida.midia, agora)
                return  # a equipe está cuidando: o virtual fica calado
            # A equipe não consegue mais responder depois de 24h (regra do WhatsApp), então a
            # conversa volta para o atendente virtual em vez de ficar sem ninguém.
            await _fora(self._repositorio.mudar, conversa.id, Situacao.COM_AGENTE, 0)

        # A ação pendente sai do repositório de uma vez: só esta mensagem pode confirmá-la, e
        # qualquer outra coisa (inclusive pedir uma pessoa ou mandar um arquivo) já a descarta.
        pendencia = await _fora(self._repositorio.tomar_pendencia, conversa.id)
        if recebida.midia:
            # O arquivo passa a conversa para a equipe: a pendência não volta.
            await self._receber_arquivo(conversa, recebida.midia, agora)
        elif pendencia and await self._decidir_pendencia(conversa, pendencia, texto, agora):
            return  # a mensagem respondeu à pergunta de confirmação
        elif not texto:
            await self._dizer(conversa, Autor.SISTEMA, SO_TEXTO)
        elif _pede_uma_pessoa(texto):
            await self._transferir(conversa, TRANSFERIDA)
        elif len(texto) > PERGUNTA_MAXIMA:
            await self._dizer(conversa, Autor.SISTEMA, MUITO_LONGA)
        elif cortesia := _cortesia(texto):
            if not nova:  # numa conversa nova, o aviso de privacidade já cumprimentou
                await self._dizer(conversa, Autor.AGENTE, cortesia)
        else:
            await self._responder(conversa, texto)

    async def _responder(self, conversa: Conversa, pergunta: str) -> None:
        regras = self._regras
        # A última guardada é a própria pergunta: fica fora das falas anteriores.
        guardadas = await _fora(self._repositorio.mensagens, conversa.id, regras.historico + 4)
        falas = [
            Fala(CLIENTE if mensagem.autor == Autor.CLIENTE else ATENDENTE, mensagem.texto)
            for mensagem in guardadas[:-1]
            if mensagem.autor != Autor.SISTEMA
        ][-regras.historico :]
        try:
            disponiveis = oferecidas(await self._ferramentas.listar()) if self._ferramentas else []
            if disponiveis:
                return await self._com_ferramentas(conversa, pergunta, falas, disponiveis)
            resposta = await responder(
                pergunta, self._buscar, self._llm, regras.k, regras.score_minimo, falas
            )
        except (ErroDeBusca, ErroDoLLM) as erro:
            log.error("Falha ao responder a conversa %s: %s", conversa.id, type(erro).__name__)
            await self._dizer(conversa, Autor.SISTEMA, PROBLEMA)
            return

        texto = sem_citacoes(resposta.texto, resposta.fontes)
        if resposta.fontes and texto and resposta.texto.strip() != SEM_RESPOSTA:
            await self._dizer(conversa, Autor.AGENTE, texto, resposta.fontes)
            await self._zerar(conversa)
            return
        await self._nao_soube(conversa, NAO_SEI)

    async def _com_ferramentas(self, conversa: Conversa, pergunta: str, falas, disponiveis) -> None:
        """O laço de ferramentas (ADR 0012). Erros de rede e do modelo sobem para _responder."""
        regras, agora = self._regras, self._agora()
        hoje = agora.astimezone(ZoneInfo(regras.fuso)).date()
        # A busca no acervo continua sendo o passo fixo de antes: o modelo recebe os trechos.
        fontes = await buscar_fontes(pergunta, self._buscar, regras.k, regras.score_minimo, falas)
        desfecho = await conduzir(
            pergunta,
            fontes,
            falas,
            self._llm,
            self._ferramentas,
            disponiveis,
            conversa.id,
            agora,
            hoje,
        )
        if isinstance(desfecho, Pedida):
            # Guarda antes de perguntar: o "sim" que chegar depois precisa encontrar a pendência.
            await _fora(self._repositorio.guardar_pendencia, conversa.id, desfecho.pendencia)
            log.info(
                "Conversa %s: %s aguarda confirmação.", conversa.id, desfecho.pendencia.ferramenta
            )
            # Só o texto fixo: o que o modelo escreveu junto com o pedido não vai ao cliente.
            try:
                await self._dizer(conversa, Autor.AGENTE, desfecho.pergunta)
            except BaseException:
                # O cliente não viu a pergunta: um "ok" solto depois não pode executar nada.
                await _fora(self._repositorio.tomar_pendencia, conversa.id)
                raise
            await self._zerar(conversa)
            return
        if isinstance(desfecho, Esgotada):
            log.warning("Conversa %s: limite de chamadas de ferramenta atingido.", conversa.id)
            await self._nao_soube(conversa, NAO_CONSEGUI)
            return
        texto = sem_citacoes(desfecho.texto, desfecho.fontes)
        if texto and desfecho.texto.strip() != SEM_RESPOSTA:
            await self._dizer(conversa, Autor.AGENTE, texto, desfecho.fontes)
            await self._zerar(conversa)
            return
        await self._nao_soube(conversa, NAO_SEI)

    async def _decidir_pendencia(
        self, conversa: Conversa, pendencia: Pendencia, texto: str, agora: datetime
    ) -> bool:
        """Confirma ou desiste da ação pendente. False: a mensagem segue o caminho normal.

        Quem decide é o código, comparando a mensagem inteira: "sim, mas cancele o do número X"
        não é confirmação. A pendência já saiu do repositório: nada roda duas vezes.
        """
        if agora - pendencia.criada_em > timedelta(minutes=self._regras.confirmacao_minutos):
            return False
        resposta = _normal(texto)
        if pendencia.ferramenta == "cancelar_agendamento" and resposta in {"cancela", "cancelar"}:
            return False  # num cancelamento, "cancela" não é um "não": segue o caminho normal
        if resposta in _NEGACOES:
            await self._dizer(conversa, Autor.AGENTE, NADA_FEITO)
            return True
        if resposta not in _CONFIRMACOES or self._ferramentas is None:
            return False
        try:
            feita = await executar(pendencia, self._ferramentas, conversa.id, agora)
        except ResultadoDesconhecido:
            # O pedido saiu e a resposta se perdeu: a ação pode ter acontecido. Nada de "tente
            # de novo" (poderia marcar duas vezes): a equipe confere e responde.
            log.error(
                "Conversa %s: %s com resultado desconhecido.", conversa.id, pendencia.ferramenta
            )
            desconhecido = "resultado desconhecido, conferir"
            await self._registrar_acao(conversa, registro(pendencia, agora, desconhecido))
            await self._transferir(conversa, SEM_CONFIRMACAO)
            return True
        except (ErroDeBusca, ArgumentoInvalido) as erro:
            log.error(
                "Falha ao executar %s na conversa %s: %s",
                pendencia.ferramenta,
                conversa.id,
                type(erro).__name__,
            )
            if isinstance(erro, ErroDeBusca):
                falha = "não executada: o pedido não chegou ao servidor de ferramentas"
            else:
                falha = "não executada: a pendência guardada não confere"
            await self._registrar_acao(conversa, registro(pendencia, agora, falha))
            await self._dizer(conversa, Autor.SISTEMA, PROBLEMA)
            return True
        log.info("Conversa %s: %s executada.", conversa.id, pendencia.ferramenta)
        # Registra antes de avisar: se o envio falhar, a equipe ainda vê o que foi feito.
        await self._registrar_acao(conversa, feita.registro)
        if feita.transferir:
            # A ação aconteceu, mas a equipe continua: o texto ao cliente já diz isso.
            await _fora(self._repositorio.mudar, conversa.id, Situacao.AGUARDANDO_HUMANO, 0)
            log.info("Conversa %s transferida para a equipe.", conversa.id)
        await self._dizer(conversa, Autor.AGENTE, feita.texto, guardar=feita.para_guardar)
        return True

    async def _registrar_acao(self, conversa: Conversa, texto: str) -> None:
        """Mensagem de sistema só para a equipe: não vai ao cliente nem ao modelo."""
        mensagem = Mensagem(Autor.SISTEMA, texto, self._agora())
        await _fora(self._repositorio.registrar, conversa.id, mensagem)

    async def _zerar(self, conversa: Conversa) -> None:
        if conversa.sem_resposta:
            await _fora(self._repositorio.mudar, conversa.id, Situacao.COM_AGENTE, 0)

    async def _nao_soube(self, conversa: Conversa, aviso: str) -> None:
        seguidas = conversa.sem_resposta + 1
        if seguidas >= self._regras.transferir_apos:
            await self._transferir(conversa, NAO_SEI_TRANSFERIDA)
        else:
            await _fora(self._repositorio.mudar, conversa.id, Situacao.COM_AGENTE, seguidas)
            await self._dizer(conversa, Autor.AGENTE, aviso)

    async def _receber_arquivo(self, conversa: Conversa, midia: Midia, agora: datetime) -> None:
        """Guarda o arquivo e passa a conversa à equipe, porque o virtual não lê o conteúdo.

        A situação é lida de novo depois do download: se a conversa já foi para a equipe
        (outro arquivo chegou junto, ou ela já estava lá), o virtual fica calado para o cliente.
        """
        regras = self._regras
        try:
            arquivo = await receber_arquivo(
                self._canal,
                self._repositorio,
                conversa.id,
                midia,
                agora,
                regras.arquivo_maximo_mb,
                regras.arquivos_por_conversa,
            )
        except ArquivoRecusado as recusa:
            # Só o motivo: nem o nome do arquivo, nem a legenda, nem o conteúdo.
            log.info("Arquivo recusado na conversa %s: %s.", conversa.id, recusa.motivo)
            if recusa.motivo == Motivo.SEM_CONVERSA:
                return  # apagada durante o download ("apagar meus dados"): ninguém a avisar
            atual = await _fora(self._repositorio.obter, conversa.id)
            if atual is None:
                return
            if atual.situacao == Situacao.COM_AGENTE:
                aviso = texto_da_recusa(
                    recusa.motivo, regras.arquivo_maximo_mb, regras.arquivos_por_conversa
                )
                await self._dizer(conversa, Autor.SISTEMA, aviso)
            else:
                # Com a equipe, o cliente não recebe nada, mas a equipe precisa saber por que o
                # arquivo anunciado no histórico não está na lista. Só guardada, nunca enviada.
                nota = Mensagem(Autor.SISTEMA, nota_da_recusa(midia, recusa.motivo), self._agora())
                await _fora(self._repositorio.registrar, conversa.id, nota)
            return
        log.info("Arquivo %s guardado na conversa %s.", arquivo.id, conversa.id)
        # Ler e mudar a situação sob a trava: de vários arquivos que chegam juntos, só um vê
        # "com_agente" e transfere. Vale dentro de um processo (o webhook roda num só).
        async with self._trava_dos_arquivos:
            atual = await _fora(self._repositorio.obter, conversa.id)
            transferir = atual is not None and atual.situacao == Situacao.COM_AGENTE
            if transferir:
                await _fora(self._repositorio.mudar, conversa.id, Situacao.AGUARDANDO_HUMANO, 0)
        if transferir:
            log.info("Conversa %s transferida para a equipe.", conversa.id)
            await self._dizer(conversa, Autor.SISTEMA, ARQUIVO_RECEBIDO)

    async def _transferir(self, conversa: Conversa, aviso: str) -> None:
        # Muda a situação antes de avisar: se o envio falhar, a equipe ainda vê o pedido.
        await _fora(self._repositorio.mudar, conversa.id, Situacao.AGUARDANDO_HUMANO, 0)
        log.info("Conversa %s transferida para a equipe.", conversa.id)
        await self._dizer(conversa, Autor.SISTEMA, aviso)

    async def _dizer(
        self,
        conversa: Conversa,
        autor: Autor,
        texto: str,
        fontes: list[Fonte] | None = None,
        guardar: str | None = None,
    ) -> Mensagem:
        """Envia e só então guarda: o histórico mostra apenas o que saiu de verdade.

        `guardar` é o que fica no histórico quando o enviado traz algo que não se guarda (o
        código de pagamento).
        """
        await self._canal.enviar(conversa.telefone, texto)
        mensagem = Mensagem(autor, guardar or texto, self._agora(), fontes or [])
        await _fora(self._repositorio.registrar, conversa.id, mensagem)
        return mensagem

    # --- Para quem administra (serviço do agente) ---

    def listar(self) -> list[Resumo]:
        return self._repositorio.listar()

    def ver(self, id: str) -> tuple[Conversa, list[Mensagem]]:
        conversa = self._obter(id)
        return conversa, self._repositorio.mensagens(id)

    def arquivos(self, id: str) -> list[Arquivo]:
        self._obter(id)
        return self._repositorio.arquivos(id)

    async def agenda(self, id: str) -> dict:
        """Horários e cobranças da conversa, para a equipe. O `cliente` é sempre este id.

        Conversa que não existe (ou id que nem é UUID): ConversaNaoEncontrada, antes de
        qualquer chamada ao servidor de ferramentas. Falha dele: AgendaIndisponivel.
        """
        if not e_uuid(id):
            raise ConversaNaoEncontrada(id)
        conversa = await _fora(self._obter, id)
        return await agenda_da_conversa(self._ferramentas, conversa.id)

    def arquivo(self, id: str, arquivo_id: str) -> tuple[Arquivo, bytes] | None:
        """None se o arquivo não existe ou é de outra conversa."""
        self._obter(id)
        return self._repositorio.arquivo(id, arquivo_id)

    async def responder_como_equipe(self, id: str, texto: str) -> Mensagem:
        """Alguém da equipe responde ao cliente. A partir daí o virtual fica calado."""
        conversa = await _fora(self._obter, id)
        # A equipe assumiu: uma ação que esperava o "sim" do cliente não vale mais.
        await _fora(self._repositorio.tomar_pendencia, id)
        mensagem = await self._dizer(conversa, Autor.HUMANO, texto)
        await _fora(self._repositorio.mudar, id, Situacao.COM_HUMANO, 0)
        return mensagem

    def devolver(self, id: str) -> Resumo:
        """Devolve a conversa ao atendente virtual."""
        self._obter(id)
        self._repositorio.mudar(id, Situacao.COM_AGENTE, 0)
        return next(resumo for resumo in self._repositorio.listar() if resumo.conversa.id == id)

    def apagar(self, id: str) -> None:
        if not self._repositorio.apagar(id):
            raise ConversaNaoEncontrada(id)
        log.info("Conversa %s apagada por quem administra.", id)

    def limpar(self) -> int:
        """Apaga o que passou do prazo de guarda. Devolve quantas conversas saíram inteiras."""
        agora = self._agora()
        # A pendência vencida já não vale; aqui ela sai do banco de vez.
        vencidas = agora - timedelta(minutes=self._regras.confirmacao_minutos)
        self._repositorio.apagar_pendencias(vencidas)
        prazo = agora - timedelta(days=self._regras.retencao_dias)
        return self._repositorio.apagar_antigas(prazo)

    def _obter(self, id: str) -> Conversa:
        conversa = self._repositorio.obter(id)
        if conversa is None:
            raise ConversaNaoEncontrada(id)
        return conversa


async def _fora(funcao, *argumentos):
    """O repositório bloqueia (banco): roda fora do laço de eventos."""
    return await to_thread.run_sync(funcao, *argumentos)


def sem_citacoes(texto: str, fontes: list[Fonte]) -> str:
    """Tira o "[faq.md]" do fim das frases: nome de arquivo não diz nada ao cliente.

    A fonte não se perde: fica guardada junto da mensagem, para quem administra conferir.
    """
    for documento in {fonte.documento for fonte in fontes}:
        texto = texto.replace(f"[{documento}]", "")
    return re.sub(r"[ \t]+([.,;!?])", r"\1", re.sub(r"[ \t]{2,}", " ", texto)).strip()


def _normal(texto: str) -> str:
    """Minúsculas, sem acento e sem pontuação: cliente escreve "Olá!!" e "ola"."""
    sem_acento = unicodedata.normalize("NFD", texto.lower())
    letras = "".join(letra for letra in sem_acento if unicodedata.category(letra) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", letras).split())


_APAGAR = re.compile(r"\b(apag|exclu|delet|remov)\w* (todos )?(os )?meus dados\b")
_PESSOA = re.compile(
    r"\b(atendente|humano|humana|falar com (alguem|uma pessoa|um funcionario|o dono|a dona)"
    r"|pessoa (de verdade|real))\b"
)
# Comparadas com a mensagem inteira, já normalizada. "Sim, e cancele o outro" não confirma.
_CONFIRMACOES = {
    "sim", "s", "confirmo", "confirma", "confirmado", "pode", "pode sim", "pode ser",
    "pode confirmar", "ok", "okay", "isso", "isso mesmo", "sim pode", "sim confirmo",
    "sim por favor", "claro", "certo", "beleza", "fechado",
}  # fmt: skip
_NEGACOES = {
    "nao", "n", "cancela", "cancelar", "deixa", "deixa pra la", "deixa para la", "nao quero",
    "desisto", "esquece", "nao obrigado", "nao obrigada",
}  # fmt: skip
_SAUDACOES = {"oi", "oie", "ola", "opa", "bom dia", "boa tarde", "boa noite", "e ai", "tudo bem"}
_AGRADECIMENTOS = {"obrigado", "obrigada", "obg", "valeu", "muito obrigado", "muito obrigada"}


def _pede_para_apagar(texto: str) -> bool:
    return bool(_APAGAR.search(_normal(texto)))


def _pede_uma_pessoa(texto: str) -> bool:
    return bool(_PESSOA.search(_normal(texto)))


def _cortesia(texto: str) -> str | None:
    """Cumprimento ou agradecimento sozinho não é pergunta: não vai à busca nem conta como falha."""
    normal = _normal(texto)
    if normal in _SAUDACOES or normal in {f"{a} {b}" for a in _SAUDACOES for b in _SAUDACOES}:
        return OLA
    return DE_NADA if normal in _AGRADECIMENTOS else None
