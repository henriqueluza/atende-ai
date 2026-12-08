"""O atendente por HTTP. Rode com: uvicorn agent.servico:criar_app --factory

`/perguntas` é o mesmo fluxo do `ask` do terminal (busca pelo servidor MCP, só conteúdo
público, e o LLM redige). `/conversas` é por onde a equipe acompanha o WhatsApp e assume as
conversas transferidas. Tudo, menos `/health`, exige o token da equipe (ADR 0011). Este serviço
fica preso em 127.0.0.1: quem recebe a internet é o webhook (agent.whatsapp).
"""

import logging
import os
from datetime import datetime

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agent.agenda_da_equipe import AgendaIndisponivel
from agent.arquivos import TIPOS_ACEITOS, Arquivo, nome_seguro
from agent.atendente import SCORE_MINIMO, Buscar, ErroDeBusca
from agent.atendimento import Atendimento, ConversaNaoEncontrada
from agent.autenticacao import Autenticacao, token_da_equipe
from agent.canal import TAMANHO_MAXIMO, ErroDeCanal
from agent.cli import buscar_no_mcp, carregar_env, escolher_llm, ferramentas_no_mcp
from agent.config import montar_atendimento
from agent.conversas import ConversasIndisponiveis, Mensagem, Resumo, mascarar
from agent.llm import LLM, SEM_RESPOSTA, ErroDoLLM
from agent.whatsapp import limpeza_periodica

log = logging.getLogger("agent")


class Pergunta(BaseModel):
    pergunta: str = Field(min_length=1, max_length=500)
    k: int = Field(default=3, ge=1, le=10)


class FonteUsada(BaseModel):
    trecho: str
    documento: str
    score: float


class RespostaDoAtendente(BaseModel):
    texto: str
    fontes: list[FonteUsada]
    respondeu: bool  # False: o atendente disse que não encontrou a informação


class MensagemDaConversa(BaseModel):
    autor: str
    texto: str
    criada_em: datetime
    fontes: list[FonteUsada] = []


class ResumoDaConversa(BaseModel):
    id: str
    telefone: str  # sempre mascarado: só os quatro últimos dígitos
    situacao: str
    criada_em: datetime
    atualizada_em: datetime
    mensagens: int
    ultima_mensagem: MensagemDaConversa | None


class ListaDeConversas(BaseModel):
    conversas: list[ResumoDaConversa]


class ArquivoDaConversa(BaseModel):
    """Um arquivo enviado pelo cliente. O conteúdo sai só pela rota de download."""

    id: str
    nome: str
    tipo: str
    tamanho: int  # em bytes
    criado_em: datetime


class ConversaInteira(BaseModel):
    id: str
    telefone: str
    situacao: str
    criada_em: datetime
    atualizada_em: datetime
    mensagens: list[MensagemDaConversa]
    arquivos: list[ArquivoDaConversa] = []


class AgendamentoDaConversa(BaseModel):
    id: str
    servico: str
    inicio: str  # AAAA-MM-DDTHH:MM, no fuso do negócio, como o servidor MCP devolve
    fim: str
    situacao: str  # marcado ou cancelado


class CobrancaDaConversa(BaseModel):
    """Sem o código de pagamento: a equipe vê o valor e a situação."""

    id: str
    agendamento: str
    servico: str
    valor_centavos: int
    situacao: str  # pendente, paga ou cancelada
    # Do agendamento desta cobrança: null enquanto o servidor MCP não manda (issue #64). Com
    # eles a equipe vê a cobrança paga de um horário cancelado (dinheiro a devolver).
    inicio: str | None = None  # AAAA-MM-DDTHH:MM
    agendamento_situacao: str | None = None  # marcado ou cancelado


class AgendaDaConversa(BaseModel):
    disponivel: bool  # False: o servidor de ferramentas não oferece agenda
    agendamentos: list[AgendamentoDaConversa]
    cobrancas: list[CobrancaDaConversa]


class RespostaDaEquipe(BaseModel):
    texto: str = Field(min_length=1, max_length=TAMANHO_MAXIMO)


def criar_app(
    buscar: Buscar | None = None,
    llm: LLM | None = None,
    atendimento: Atendimento | None = None,
    token: str | None = None,
) -> FastAPI:
    """Sem argumentos, lê a configuração do ambiente (as mesmas variáveis do terminal)."""
    carregar_env()
    token = token or token_da_equipe()  # sem o token da equipe o serviço não sobe
    buscar = buscar or buscar_no_mcp()  # sem o token do servidor MCP o serviço não sobe
    llm = llm or escolher_llm()  # configuração inválida impede o início
    score_minimo = float(os.environ.get("SCORE_MINIMO") or SCORE_MINIMO)
    if atendimento is None:
        # As ferramentas do mesmo servidor MCP: a rota da agenda da conversa consulta por elas.
        atendimento = montar_atendimento(buscar=buscar, llm=llm, ferramentas=ferramentas_no_mcp())

    app = FastAPI(title="atende-ai agente", lifespan=limpeza_periodica(atendimento))
    # O último a entrar é o primeiro a rodar: confere o Host e depois o token, antes das rotas.
    app.add_middleware(Autenticacao, token=token)
    hosts = os.environ.get("AGENT_HOSTS") or "localhost,127.0.0.1,agent"
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts.split(","))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/perguntas")
    async def perguntar(nova: Pergunta) -> RespostaDoAtendente:
        try:
            encontradas = await buscar(nova.pergunta, nova.k)
            fontes = [fonte for fonte in encontradas if fonte.score >= score_minimo]
            if not fontes:
                # Sem trecho relevante, nem chama o modelo: melhor dizer que não sabe.
                return RespostaDoAtendente(texto=SEM_RESPOSTA, fontes=[], respondeu=False)
            # A chamada ao modelo bloqueia: roda fora do laço de eventos.
            texto = await run_in_threadpool(llm.responder, nova.pergunta, fontes)
        except (ErroDeBusca, ErroDoLLM) as erro:
            # A mensagem dessas exceções já é própria para mostrar e não traz segredo.
            log.error("Falha ao responder: %s", type(erro).__name__)
            raise HTTPException(503, str(erro)) from None
        return RespostaDoAtendente(
            texto=texto,
            fontes=[
                FonteUsada(trecho=f.trecho, documento=f.documento, score=f.score) for f in fontes
            ],
            respondeu=texto.strip() != SEM_RESPOSTA,
        )

    # --- Conversas do WhatsApp, para a equipe ---

    @app.exception_handler(ConversaNaoEncontrada)
    def nao_encontrada(_: Request, __: ConversaNaoEncontrada) -> JSONResponse:
        return JSONResponse({"detail": "Conversa não encontrada."}, status_code=404)

    @app.exception_handler(ConversasIndisponiveis)
    def indisponivel(_: Request, erro: ConversasIndisponiveis) -> JSONResponse:
        # O detalhe fica no log. Para fora vai só uma mensagem genérica.
        log.error("Dependência fora do ar: %s", erro)
        return JSONResponse({"detail": "Serviço temporariamente indisponível."}, status_code=503)

    @app.get("/conversas")
    def listar_conversas() -> ListaDeConversas:
        return ListaDeConversas(conversas=[_resumo(resumo) for resumo in atendimento.listar()])

    @app.get("/conversas/{id}")
    def ver_conversa(id: str) -> ConversaInteira:
        conversa, mensagens = atendimento.ver(id)
        arquivos = atendimento.arquivos(id)
        return ConversaInteira(
            id=conversa.id,
            telefone=mascarar(conversa.telefone),
            situacao=conversa.situacao.value,
            criada_em=conversa.criada_em,
            atualizada_em=conversa.atualizada_em,
            mensagens=[_mensagem(mensagem) for mensagem in mensagens],
            arquivos=[_arquivo(arquivo) for arquivo in arquivos],
        )

    @app.get("/conversas/{id}/agenda")
    async def ver_agenda(id: str) -> AgendaDaConversa:
        """Os horários e as cobranças do cliente desta conversa, sem o código de pagamento."""
        try:
            return AgendaDaConversa(**await atendimento.agenda(id))
        except AgendaIndisponivel:
            raise HTTPException(503, "Agenda indisponível no momento.") from None

    @app.get("/conversas/{id}/arquivos/{arquivo_id}")
    def baixar_arquivo(id: str, arquivo_id: str) -> Response:
        """O arquivo que o cliente enviou, sempre como anexo para salvar, nunca para abrir aqui."""
        encontrado = atendimento.arquivo(id, arquivo_id)
        if encontrado is None or encontrado[0].tipo not in TIPOS_ACEITOS:
            raise HTTPException(404, "Arquivo não encontrado.")
        arquivo, conteudo = encontrado
        # O tipo sai da lista de aceitos e o nome é saneado de novo: nenhum navegador deve
        # interpretar o conteúdo, e nada do nome escapa do cabeçalho.
        nome = nome_seguro(arquivo.nome, arquivo.tipo)
        return Response(
            content=conteudo,
            media_type=arquivo.tipo,
            headers={
                "Content-Disposition": f'attachment; filename="{nome}"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            },
        )

    @app.post("/conversas/{id}/mensagens", status_code=201)
    async def responder_como_equipe(id: str, resposta: RespostaDaEquipe) -> MensagemDaConversa:
        texto = resposta.texto.strip()
        if not texto:
            raise HTTPException(422, "Escreva a resposta antes de enviar.")
        try:
            return _mensagem(await atendimento.responder_como_equipe(id, texto))
        except ErroDeCanal as erro:
            # A mensagem dessa exceção já é própria para mostrar e não traz segredo.
            raise HTTPException(502, str(erro)) from None

    @app.post("/conversas/{id}/devolver")
    def devolver_ao_atendente_virtual(id: str) -> ResumoDaConversa:
        return _resumo(atendimento.devolver(id))

    @app.delete("/conversas/{id}", status_code=204)
    def apagar_conversa(id: str) -> Response:
        atendimento.apagar(id)
        return Response(status_code=204)

    return app


def _mensagem(mensagem: Mensagem) -> MensagemDaConversa:
    return MensagemDaConversa(
        autor=mensagem.autor.value,
        texto=mensagem.texto,
        criada_em=mensagem.criada_em,
        fontes=[
            FonteUsada(trecho=f.trecho, documento=f.documento, score=f.score)
            for f in mensagem.fontes
        ],
    )


def _arquivo(arquivo: Arquivo) -> ArquivoDaConversa:
    return ArquivoDaConversa(
        id=arquivo.id,
        nome=arquivo.nome,
        tipo=arquivo.tipo,
        tamanho=arquivo.tamanho,
        criado_em=arquivo.criado_em,
    )


def _resumo(resumo: Resumo) -> ResumoDaConversa:
    conversa = resumo.conversa
    return ResumoDaConversa(
        id=conversa.id,
        telefone=mascarar(conversa.telefone),
        situacao=conversa.situacao.value,
        criada_em=conversa.criada_em,
        atualizada_em=conversa.atualizada_em,
        mensagens=resumo.mensagens,
        ultima_mensagem=_mensagem(resumo.ultima) if resumo.ultima else None,
    )
