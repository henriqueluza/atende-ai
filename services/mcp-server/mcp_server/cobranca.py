"""Cobrança do agendamento (ADR 0012, itens 2, 5 e 6).

O atendente gera a cobrança, não recebe o pagamento. O valor sai do catálogo, nunca de um
argumento, e tem um teto. Uma cobrança só vira "paga" pela notificação assinada do provedor de
pagamento (a rota POST /pagamentos/notificacao): nenhuma ferramenta muda isso.
"""

import dataclasses
import hashlib
import hmac
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol

import anyio
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse

from mcp_server.agenda import (
    Agenda,
    Agendamento,
    ArmazemDeCobrancas,
    Cobranca,
    ErroDaAgenda,
    Notificado,
    SituacaoDaCobranca,
)

log = logging.getLogger("mcp_server")

# R$ 1.000,00. Acima do maior preço do catálogo de exemplo (R$ 130,00) e de qualquer serviço
# avulso de um salão. Serve para pegar um erro de digitação no catálogo (80000 no lugar de
# 8000) antes de virar cobrança.
COBRANCA_MAXIMA = 100_000
# Quantas cobranças consultar_cobrancas devolve, da mais recente para a mais antiga.
COBRANCAS_POR_CONSULTA = 20

ROTA_DA_NOTIFICACAO = "/pagamentos/notificacao"
CABECALHO_CARIMBO = "X-Pagamento-Carimbo"
CABECALHO_ASSINATURA = "X-Pagamento-Assinatura"
PREFIXO_DA_ASSINATURA = "sha256="
VALIDADE_DA_NOTIFICACAO = 5 * 60  # segundos, para trás e para a frente
TAMANHO_MAXIMO_DA_NOTIFICACAO = 4 * 1024

SEM_COBRANCA = "Agendamento não encontrado."
GRATUITO = "Esse serviço não é cobrado: não há pagamento a fazer."
JA_PASSOU = "Esse horário já passou. Fale com a equipe sobre o pagamento."
SEM_COBRANCA_AUTOMATICA = (
    "Não consigo gerar a cobrança deste serviço por aqui. A equipe vai combinar o pagamento."
)
JA_PAGA = "Este agendamento já está pago."


class ProvedorDePagamento(Protocol):
    def gerar_pix(self, cobranca: str, valor_centavos: int) -> str:
        """O código Pix copia-e-cola da cobrança. O provedor real cria a cobrança do lado dele."""
        ...


class PagamentoFalso:
    """PAGAMENTO_PROVIDER=fake: um código que ninguém consegue pagar.

    Um Pix copia-e-cola de verdade é um BR Code, que começa com "000201" e termina com um
    código de conferência. Este começa com texto e nunca é aceito por um aplicativo de banco.
    """

    def gerar_pix(self, cobranca: str, valor_centavos: int) -> str:
        return f"PIX-DE-TESTE-NAO-PAGAVEL-{cobranca}"


@dataclass(frozen=True)
class Resultado:
    cobranca: Cobranca
    nova: bool


class Cobrancas:
    """As operações das ferramentas de cobrança, com as regras do negócio."""

    def __init__(
        self,
        agenda: Agenda,
        armazem: ArmazemDeCobrancas,
        pagamento: ProvedorDePagamento,
        segredo: str,
        maxima_centavos: int = COBRANCA_MAXIMA,
        relogio_da_notificacao: Callable[[], float] = time.time,
    ) -> None:
        self.agenda = agenda
        self.armazem = armazem
        self.pagamento = pagamento
        self.segredo = segredo.encode()
        self.maxima_centavos = maxima_centavos
        self._relogio_da_notificacao = relogio_da_notificacao

    def gerar(self, cliente: str, agendamento: str) -> Resultado:
        # O id vai ao armazém na forma canônica, como no cancelamento da agenda.
        try:
            agendamento = str(uuid.UUID(agendamento))
        except ValueError:
            raise ErroDaAgenda(SEM_COBRANCA) from None
        agora = self.agenda.agora()

        def criar(marcado: Agendamento) -> Cobranca:
            if marcado.inicio <= agora:
                raise ErroDaAgenda(JA_PASSOU)
            servico = self.agenda.catalogo.buscar(marcado.servico)
            if servico is None:
                # O serviço saiu do catálogo depois que o horário foi marcado.
                log.warning("Cobrança recusada: serviço fora do catálogo.")
                raise ErroDaAgenda(SEM_COBRANCA_AUTOMATICA)
            if servico.preco_centavos == 0:
                raise ErroDaAgenda(GRATUITO)
            if servico.preco_centavos > self.maxima_centavos:
                # Sem dado do cliente: só o serviço e os valores, para a equipe conferir.
                log.warning(
                    "Cobrança recusada: %r custa %d centavos, acima de COBRANCA_MAXIMA (%d).",
                    servico.nome,
                    servico.preco_centavos,
                    self.maxima_centavos,
                )
                raise ErroDaAgenda(SEM_COBRANCA_AUTOMATICA)
            id = str(uuid.uuid4())
            return Cobranca(
                id=id,
                cliente=cliente,
                agendamento=marcado.id,
                servico=servico.nome,
                valor_centavos=servico.preco_centavos,
                pix_copia_e_cola=self.pagamento.gerar_pix(id, servico.preco_centavos),
                situacao=SituacaoDaCobranca.PENDENTE,
                criada_em=agora,
                inicio=marcado.inicio,
                agendamento_situacao=marcado.situacao,
            )

        resultado = self.armazem.cobrar(cliente, agendamento, criar)
        if resultado is None:  # de outro cliente, cancelado ou inexistente: a mesma resposta
            raise ErroDaAgenda(SEM_COBRANCA)
        cobranca, nova = resultado
        return Resultado(self._no_fuso(cobranca), nova)

    def do_cliente(self, cliente: str) -> list[Cobranca]:
        encontradas = self.armazem.cobrancas_do_cliente(cliente, COBRANCAS_POR_CONSULTA)
        return [self._no_fuso(c) for c in encontradas]

    def _no_fuso(self, cobranca: Cobranca) -> Cobranca:
        """O início do agendamento no fuso do negócio, como nas ferramentas da agenda."""
        return dataclasses.replace(cobranca, inicio=cobranca.inicio.astimezone(self.agenda.fuso))

    # --- Notificação do provedor --------------------------------------------------------

    def assinatura_confere(self, carimbo: str, assinatura: str, corpo: bytes) -> bool:
        """Confere a assinatura e a validade do carimbo. Em tempo constante na comparação."""
        if not (carimbo.isascii() and carimbo.isdigit() and len(carimbo) <= 12):
            return False
        esperada = assinar(self.segredo, carimbo, corpo)
        if not hmac.compare_digest(assinatura.encode(), esperada.encode()):
            return False
        return abs(self._relogio_da_notificacao() - int(carimbo)) <= VALIDADE_DA_NOTIFICACAO

    async def notificacao(self, requisicao: Request) -> JSONResponse:
        """POST /pagamentos/notificacao: o único caminho para uma cobrança virar "paga"."""
        try:
            corpo = await _ler_com_limite(requisicao)
        except ClientDisconnect:
            # Quem mandou fechou a conexão no meio do corpo. Uma linha, sem nada do pedido; a
            # resposta não chega a ninguém.
            log.warning("Notificação de pagamento interrompida: conexão fechada no meio do corpo.")
            return _RECUSADA()
        if corpo is None:
            log.warning("Notificação de pagamento recusada: corpo grande demais.")
            return _RECUSADA_GRANDE()
        carimbo = requisicao.headers.get(CABECALHO_CARIMBO, "")
        assinatura = requisicao.headers.get(CABECALHO_ASSINATURA, "")
        if not self.assinatura_confere(carimbo, assinatura, corpo):
            log.warning("Notificação de pagamento recusada: assinatura ou carimbo inválido.")
            return _NAO_AUTORIZADA()
        try:
            aviso = Notificacao.model_validate_json(corpo)
        except ValidationError:
            log.warning("Notificação de pagamento recusada: corpo fora do formato.")
            return _RECUSADA()
        try:
            resultado = await anyio.to_thread.run_sync(
                self.armazem.registrar_pagamento,
                aviso.cobranca,
                aviso.valor_centavos,
                self.agenda.agora(),
            )
        except Exception as erro:
            causa = type(erro.__cause__).__name__ if erro.__cause__ else "-"
            log.error(
                "Falha ao registrar pagamento da cobrança %s: %s (causa: %s)",
                aviso.cobranca,
                type(erro).__name__,
                causa,
            )
            return _INDISPONIVEL()
        if resultado in (Notificado.PAGA_AGORA, Notificado.JA_PAGA):
            log.info("Pagamento da cobrança %s: %s.", aviso.cobranca, resultado.value)
            return _ACEITA()
        # Inexistente e valor divergente recebem a mesma resposta.
        log.warning("Notificação da cobrança %s recusada: %s.", aviso.cobranca, resultado.value)
        return _RECUSADA()


def assinar(segredo: bytes, carimbo: str, corpo: bytes) -> str:
    """O valor do cabeçalho X-Pagamento-Assinatura: HMAC-SHA256 de "<carimbo>.<corpo>"."""
    mensagem = carimbo.encode() + b"." + corpo
    return PREFIXO_DA_ASSINATURA + hmac.new(segredo, mensagem, hashlib.sha256).hexdigest()


_UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


class Notificacao(BaseModel):
    """O corpo da notificação. Esquema estrito: nada além destes campos, nos tipos exatos."""

    model_config = ConfigDict(extra="forbid", strict=True)

    cobranca: Annotated[str, Field(pattern=_UUID)]
    situacao: Literal["paga"]
    valor_centavos: Annotated[int, Field(ge=1, le=10_000_000)] | None = None


async def _ler_com_limite(requisicao: Request) -> bytes | None:
    """O corpo bruto, ou None se passar do limite. Para de ler assim que passa.

    Levanta ClientDisconnect se a conexão fechar antes do fim do corpo.
    """
    declarado = requisicao.headers.get("content-length")
    if declarado is not None and (
        not (declarado.isascii() and declarado.isdigit())
        or int(declarado) > TAMANHO_MAXIMO_DA_NOTIFICACAO
    ):
        return None
    corpo = bytearray()
    async for parte in requisicao.stream():
        corpo += parte
        if len(corpo) > TAMANHO_MAXIMO_DA_NOTIFICACAO:
            return None
    return bytes(corpo)


# Respostas curtas e iguais para todos os casos do mesmo tipo: nada revela se a cobrança existe.
def _resposta(status: int, corpo: dict[str, str]) -> Callable[[], JSONResponse]:
    return lambda: JSONResponse(corpo, status_code=status)


_ACEITA = _resposta(200, {"status": "ok"})
_NAO_AUTORIZADA = _resposta(401, {"detail": "Não autorizado."})
_RECUSADA = _resposta(400, {"detail": "Notificação recusada."})
_RECUSADA_GRANDE = _resposta(413, {"detail": "Notificação recusada."})
_INDISPONIVEL = _resposta(503, {"detail": "Tente novamente mais tarde."})
