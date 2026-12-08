"""Ferramentas pela conversa: o que o modelo pode pedir e o que o código confirma. ADR 0012.

O registro é fechado (nega por padrão): ferramenta que o servidor MCP lista e não está aqui é
ignorada. Consultas rodam direto; ações viram uma pendência e só rodam depois do "sim" do
cliente, decidido em código. O `cliente` nunca vem do modelo: é sempre o id da conversa.
"""

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from anyio import to_thread

from agent.atendente import (
    LEITURA_DA_ACAO,
    ErroDeBusca,
    ErroDeFerramenta,
    Ferramentas,
    ResultadoDesconhecido,
)
from agent.conversas import Pendencia
from agent.llm import LLM, Chamar, Fala, Ferramenta, Fonte, Passo

# Chamadas de ferramenta por mensagem do cliente (ADR 0012, item 7).
LIMITE_DE_CHAMADAS = 4

NADA_FEITO = "Tudo bem, não fiz nada. Se precisar, é só pedir de novo."
NAO_CONSEGUI = (
    "Não consegui concluir esse pedido. Pode tentar de outro jeito? "
    'Se preferir falar com uma pessoa da equipe, escreva "atendente".'
)
_RESPONDA = "Responda SIM para confirmar ou NÃO para desistir."
# As frases da cobrança são as do servidor MCP (services/mcp-server/README.md).
JA_PAGA = "Este agendamento já está pago."
NAO_COBRADO = "Esse serviço não é cobrado: não há pagamento a fazer."
COBRANCA_GERADA = "Pronto! A cobrança foi gerada. A equipe envia o código de pagamento por aqui."
# O que fica no histórico no lugar do código Pix: ele vai ao cliente, mas não é guardado.
CODIGO_NAO_GUARDADO = "[código Pix enviado ao cliente; não fica guardado]"
SEM_PRECO = (
    "Não consegui conferir o preço desse serviço no catálogo. "
    'Para pagar, fale com a equipe: escreva "atendente".'
)
SITUACOES_DA_COBRANCA = {"pendente", "paga", "cancelada"}
# Cancelar um horário já pago: a devolução é feita pela equipe, fora do sistema.
JA_PAGO_CANCELAR = "Esse horário já está pago; a equipe combina a devolução com você."
CANCELADO = "Pronto, o agendamento foi cancelado."
# O mesmo teto do aplicativo: R$ 1 milhão. Acima disso, o valor está fora do contrato.
VALOR_MAXIMO = 100_000_000


class ArgumentoInvalido(Exception):
    """O modelo propôs argumentos fora do formato. A mensagem volta para o modelo."""


class Recusada(Exception):
    """A agenda não confirma o que o modelo pediu (horário ocupado, agendamento de outro).

    A mensagem volta para o modelo e nenhuma pendência é criada.
    """


# --- Conferência dos argumentos propostos pelo modelo ---

_SERVICO = re.compile(r"[^\W\d_][\w .'-]{0,59}")
_DIA = re.compile(r"\d{4}-\d{2}-\d{2}")
_INICIO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def _servico(valor: str) -> str:
    if not _SERVICO.fullmatch(valor.strip()):
        raise ArgumentoInvalido("servico: nome do serviço, só letras, até 60 caracteres.")
    return valor.strip()


def _dia(valor: str) -> str:
    try:
        if _DIA.fullmatch(valor):
            return date.fromisoformat(valor).isoformat()
    except ValueError:
        pass
    raise ArgumentoInvalido("dia: data válida no formato AAAA-MM-DD.")


def _inicio(valor: str) -> str:
    try:
        if _INICIO.fullmatch(valor):
            return datetime.fromisoformat(valor).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        pass
    raise ArgumentoInvalido("inicio: data e hora válidas no formato AAAA-MM-DDTHH:MM.")


def _id(valor: str) -> str:
    if not _ID.fullmatch(valor):
        raise ArgumentoInvalido("agendamento: o código do agendamento, como veio da consulta.")
    return valor


# --- Textos fixos das ações ---


def _quando(inicio: str) -> str:
    momento = datetime.strptime(inicio[:16], "%Y-%m-%dT%H:%M")
    return f"{momento:%d/%m/%Y} às {momento:%H:%M}"


def _curto(valor: object, tamanho: int = 60) -> str:
    return "".join(letra for letra in str(valor) if letra.isprintable())[:tamanho]


def _sucesso_agendar(argumentos: dict, resultado: dict) -> str:
    agendamento = resultado.get("agendamento") if isinstance(resultado, dict) else None
    try:
        servico = _curto(agendamento["servico"]) or argumentos["servico"]
        quando = _quando(str(agendamento["inicio"]))
    except (TypeError, KeyError, ValueError):
        servico, quando = argumentos["servico"], _quando(argumentos["inicio"])
    return f"Pronto! Seu horário de {servico} ficou marcado para {quando}."


def _reais(centavos: int) -> str:
    return "R$ " + f"{centavos // 100:,}".replace(",", ".") + f",{centavos % 100:02d}"


def _valor(valor: object) -> int | None:
    """Centavos vindos do servidor: inteiro de verdade, de 0 a VALOR_MAXIMO, ou nada."""
    if isinstance(valor, int) and not isinstance(valor, bool) and 0 <= valor <= VALOR_MAXIMO:
        return valor
    return None


def nome_no_catalogo(texto: str) -> str:
    """O nome como o servidor MCP compara (mcp_server/catalogo.py): sem acento, sem diferença
    de maiúsculas e de espaços repetidos. A pontuação fica: "Corte + Barba" não é "Corte Barba".
    """
    sem_acento = unicodedata.normalize("NFKD", texto)
    sem_acento = "".join(letra for letra in sem_acento if not unicodedata.combining(letra))
    return " ".join(sem_acento.casefold().split())


def _cobranca_de(resultado: dict) -> dict:
    cobranca = resultado.get("cobranca") if isinstance(resultado, dict) else None
    return cobranca if isinstance(cobranca, dict) else {}


def _pix(resultado: dict) -> str | None:
    """O código de pagamento da resposta de gerar_cobranca, quando há um."""
    pix = _cobranca_de(resultado).get("pix_copia_e_cola")
    limpo = _curto(pix, 512).strip() if isinstance(pix, str) else ""
    return limpo or None


def _sucesso_cobranca(argumentos: dict, resultado: dict) -> str:
    cobranca = _cobranca_de(resultado)
    if cobranca.get("situacao") == "paga":
        return JA_PAGA  # a mesma cobrança, sem código
    valor, pix = _valor(cobranca.get("valor_centavos")), _pix(resultado)
    if valor is None or pix is None or cobranca.get("situacao") != "pendente":
        return COBRANCA_GERADA
    return f"Pronto! Para pagar {_reais(valor)}, use este Pix copia e cola:\n{pix}"


@dataclass(frozen=True)
class Definicao:
    """O que o agente sabe de uma ferramenta: os argumentos que o modelo pode dar e os textos."""

    argumentos: dict[str, Callable[[str], str]]
    com_cliente: bool  # o código preenche `cliente` com o id da conversa
    # Só nas ações: a pergunta ao cliente e a frase de sucesso, ambas fixas em código. A
    # pergunta recebe a descrição montada pelo código com o que a agenda devolveu.
    confirmar: Callable[[str], str] | None = None
    sucesso: Callable[[dict, dict], str] | None = None

    @property
    def acao(self) -> bool:
        return self.confirmar is not None


REGISTRO: dict[str, Definicao] = {
    "consultar_servicos": Definicao({}, com_cliente=False),
    "consultar_horarios": Definicao({"servico": _servico, "dia": _dia}, com_cliente=False),
    "consultar_agendamentos": Definicao({}, com_cliente=True),
    "consultar_cobrancas": Definicao({}, com_cliente=True),
    "agendar": Definicao(
        {"servico": _servico, "inicio": _inicio},
        com_cliente=True,
        confirmar=lambda descricao: f"Confirma {descricao}? {_RESPONDA}",
        sucesso=_sucesso_agendar,
    ),
    "cancelar_agendamento": Definicao(
        {"agendamento": _id},
        com_cliente=True,
        confirmar=lambda descricao: f"Confirma o cancelamento de {descricao}? {_RESPONDA}",
        sucesso=lambda a, r: CANCELADO,
    ),
    "gerar_cobranca": Definicao(
        {"agendamento": _id},
        com_cliente=True,
        confirmar=lambda descricao: f"Posso gerar o Pix de {descricao}? {_RESPONDA}",
        sucesso=_sucesso_cobranca,
    ),
}


def conferir(nome: str, argumentos: object) -> dict[str, str]:
    """Os argumentos do modelo, conferidos. `cliente` é descartado: quem preenche é o código."""
    definicao = REGISTRO[nome]
    if not isinstance(argumentos, dict):
        raise ArgumentoInvalido("Os argumentos precisam ser um objeto.")
    propostos = {chave: valor for chave, valor in argumentos.items() if chave != "cliente"}
    if set(propostos) != set(definicao.argumentos):
        esperados = ", ".join(sorted(definicao.argumentos)) or "nenhum"
        raise ArgumentoInvalido(f"Argumentos esperados: {esperados}.")
    if not all(isinstance(valor, str) for valor in propostos.values()):
        raise ArgumentoInvalido("Todos os argumentos são texto.")
    return {
        chave: conferir_um(propostos[chave]) for chave, conferir_um in definicao.argumentos.items()
    }


def com_cliente(nome: str, argumentos: dict[str, str], conversa_id: str) -> dict[str, str]:
    """Os argumentos que saem para o servidor: `cliente` é sempre o id desta conversa."""
    if REGISTRO[nome].com_cliente:
        return {**argumentos, "cliente": conversa_id}
    return dict(argumentos)


def oferecidas(listadas: Sequence[Ferramenta]) -> list[Ferramenta]:
    """Só as do registro, e sem `cliente` no esquema: o modelo nem vê esse parâmetro."""
    return [
        Ferramenta(ferramenta.nome, ferramenta.descricao, _sem_cliente(ferramenta.esquema))
        for ferramenta in listadas
        if ferramenta.nome in REGISTRO
    ]


def _sem_cliente(esquema: dict) -> dict:
    propriedades = {
        nome: valor
        for nome, valor in (esquema.get("properties") or {}).items()
        if nome != "cliente"
    }
    obrigatorios = [nome for nome in esquema.get("required") or [] if nome != "cliente"]
    return {**esquema, "type": "object", "properties": propriedades, "required": obrigatorios}


# --- O laço ---


@dataclass(frozen=True)
class Respondida:
    texto: str
    fontes: list[Fonte]


@dataclass(frozen=True)
class Pedida:
    """O modelo pediu uma ação: o cliente recebe só a pergunta fixa de confirmação."""

    pendencia: Pendencia
    pergunta: str


@dataclass(frozen=True)
class Esgotada:
    """Passou do limite de chamadas sem chegar a uma resposta."""


@dataclass
class _Visto:
    """O que as consultas desta mensagem mostraram, para a pergunta de confirmação usar."""

    agendamentos: dict[str, dict] = field(default_factory=dict)  # pelo id
    horarios: dict[tuple[str, str], dict] = field(default_factory=dict)  # (serviço, dia)
    cobrancas: list[dict] | None = None  # None: ainda não consultadas
    servicos: list[dict] | None = None  # o catálogo, quando consultado
    aviso: str = ""  # acrescentado à pergunta de confirmação (ex.: horário já pago)


async def conduzir(
    pergunta: str,
    fontes: list[Fonte],
    falas: Sequence[Fala],
    llm: LLM,
    ferramentas: Ferramentas,
    disponiveis: Sequence[Ferramenta],
    conversa_id: str,
    agora: datetime,
    hoje: date,
) -> Respondida | Pedida | Esgotada:
    """O modelo decide entre responder e chamar uma ferramenta, até LIMITE_DE_CHAMADAS vezes.

    Falha de rede no servidor MCP (ErroDeBusca) e do modelo (ErroDoLLM) sobem para quem chamou.
    """
    nomes = {ferramenta.nome for ferramenta in disponiveis}
    passos: list[Passo] = []
    visto = _Visto()
    while True:
        # A chamada ao modelo bloqueia: roda fora do laço de eventos.
        decisao = await to_thread.run_sync(
            llm.decidir, pergunta, fontes, falas, disponiveis, passos, hoje
        )
        if not isinstance(decisao, Chamar):
            return Respondida(decisao.texto, fontes)
        if len(passos) >= LIMITE_DE_CHAMADAS:
            return Esgotada()
        if decisao.ferramenta not in nomes:  # fora do registro ou não oferecida pelo servidor
            passos.append(Passo(decisao, erro="Essa ferramenta não existe aqui."))
            continue
        try:
            argumentos = conferir(decisao.ferramenta, decisao.argumentos)
        except ArgumentoInvalido as erro:
            passos.append(Passo(decisao, erro=str(erro)))
            continue
        definicao = REGISTRO[decisao.ferramenta]
        if definicao.acao:
            try:
                descricao, argumentos, valor = await _descrever(
                    decisao.ferramenta, argumentos, ferramentas, conversa_id, nomes, visto
                )
            except (Recusada, ErroDeFerramenta) as erro:
                passos.append(Passo(decisao, erro=str(erro)))
                continue
            pendencia = Pendencia(decisao.ferramenta, argumentos, agora, valor)
            pergunta = definicao.confirmar(descricao)
            if visto.aviso:
                pergunta = pergunta.replace(_RESPONDA, f"{visto.aviso} {_RESPONDA}")
            return Pedida(pendencia, pergunta)
        enviados = com_cliente(decisao.ferramenta, argumentos, conversa_id)
        try:
            resultado = await ferramentas.chamar(decisao.ferramenta, enviados)
        except ErroDeFerramenta as erro:
            passos.append(Passo(decisao, erro=str(erro)))
            continue
        _anotar(decisao.ferramenta, argumentos, resultado, visto)
        passos.append(Passo(decisao, resultado=_para_o_modelo(decisao.ferramenta, resultado)))


# O que cada consulta devolve ao modelo: só estes campos (nega por padrão). O código de
# pagamento e qualquer campo que o servidor passe a mandar (link, QR code) ficam de fora.
_SERVICO_AO_MODELO = ("nome", "duracao_minutos", "preco_centavos")
_AO_MODELO: dict[str, dict[str, tuple[str, ...] | None]] = {
    "consultar_servicos": {"servicos": _SERVICO_AO_MODELO},
    "consultar_horarios": {"servico": _SERVICO_AO_MODELO, "dia": None, "horarios": None},
    "consultar_agendamentos": {"agendamentos": ("id", "servico", "inicio", "fim", "situacao")},
    "consultar_cobrancas": {
        "cobrancas": (
            "id",
            "agendamento",
            "servico",
            "valor_centavos",
            "situacao",
            "inicio",
            "agendamento_situacao",
        )
    },
}
ITENS_AO_MODELO = 50
TEXTO_AO_MODELO = 120


def _simples(valor: object) -> object:
    """Texto curto, número inteiro ou nada; o resto não vai ao modelo."""
    if isinstance(valor, str):
        return _curto(valor, TEXTO_AO_MODELO)
    if valor is None or (isinstance(valor, int) and not isinstance(valor, bool)):
        return valor
    return None


def _so_os_campos(item: object, campos: tuple[str, ...]) -> dict:
    if not isinstance(item, dict):
        return {}
    return {campo: _simples(item[campo]) for campo in campos if campo in item}


def _para_o_modelo(nome: str, resultado: dict) -> dict:
    """Só os campos da lista de cada consulta, com textos e listas limitados."""
    saida: dict = {}
    for chave, campos in _AO_MODELO.get(nome, {}).items():
        if chave not in resultado:
            continue
        valor = resultado[chave]
        if isinstance(valor, list):
            itens = valor[:ITENS_AO_MODELO]
            saida[chave] = [
                _so_os_campos(item, campos) if campos else _simples(item) for item in itens
            ]
        elif campos:
            saida[chave] = _so_os_campos(valor, campos)
        else:
            saida[chave] = _simples(valor)
    return saida


def _anotar(nome: str, argumentos: dict, resultado: dict, visto: _Visto) -> None:
    """Guarda o que uma consulta mostrou, para a pergunta de confirmação usar.

    Resultado fora do contrato numa consulta que o modelo vai ler é problema técnico.
    """
    if nome == "consultar_servicos":
        lista = resultado.get("servicos")
        if not isinstance(lista, list) or not all(_servico_do_catalogo(s) for s in lista):
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.")
        visto.servicos = lista
    elif nome == "consultar_agendamentos":
        lista = resultado.get("agendamentos")
        if not isinstance(lista, list):
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.")
        for agendamento in lista:
            if isinstance(agendamento, dict) and isinstance(agendamento.get("id"), str):
                visto.agendamentos[agendamento["id"]] = agendamento
    elif nome == "consultar_cobrancas":
        lista = resultado.get("cobrancas")
        if not isinstance(lista, list) or not all(cobranca_no_contrato(c) for c in lista):
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.")
        visto.cobrancas = lista
    elif nome == "consultar_horarios":
        visto.horarios[(argumentos["servico"].lower(), argumentos["dia"])] = resultado


def _servico_do_catalogo(servico: object) -> bool:
    """Um item de consultar_servicos: objeto com o nome do serviço em texto curto."""
    if not isinstance(servico, dict) or not isinstance(servico.get("nome"), str):
        return False
    nome = servico["nome"].strip()
    return 0 < len(nome) <= 60 and nome.isprintable()


def _texto_curto(valor: object, tamanho: int = 64) -> bool:
    return isinstance(valor, str) and 0 < len(valor) <= tamanho and valor.isprintable()


def cobranca_no_contrato(cobranca: object) -> bool:
    """Um item de consultar_cobrancas como o contrato do servidor MCP descreve."""
    if not isinstance(cobranca, dict):
        return False
    pix = cobranca.get("pix_copia_e_cola")
    return (
        _texto_curto(cobranca.get("id"))
        and _texto_curto(cobranca.get("agendamento"))
        and _texto_curto(cobranca.get("servico"), 120)
        and _valor(cobranca.get("valor_centavos")) is not None
        and isinstance(cobranca.get("situacao"), str)
        and cobranca["situacao"] in SITUACOES_DA_COBRANCA
        and (pix is None or isinstance(pix, str))
    )


async def _descrever(
    nome: str,
    argumentos: dict[str, str],
    ferramentas: Ferramentas,
    conversa_id: str,
    nomes: set[str],
    visto: _Visto,
) -> tuple[str, dict[str, str], int | None]:
    """Confere a ação na agenda: como ela aparece na pergunta, os argumentos da pendência e,
    na cobrança, o valor mostrado (guardado com a pendência para conferir a resposta).

    O que a agenda ainda não mostrou nesta mensagem o código consulta, uma vez por pendência e
    fora do limite de chamadas do modelo. O nome do serviço, o dia, a hora e o valor vêm do
    servidor, nunca do texto do modelo: o serviço da pendência passa a ser o nome do catálogo.
    Não confirmado: Recusada, e nada fica pendente.
    """
    if nome == "agendar":
        servico, inicio = argumentos["servico"], argumentos["inicio"]
        dia, hora = inicio[:10], inicio[11:16]
        consulta = visto.horarios.get((servico.lower(), dia))
        if consulta is None:
            pedido = {"servico": servico, "dia": dia}
            consulta = await ferramentas.chamar("consultar_horarios", pedido)
            _anotar("consultar_horarios", pedido, consulta, visto)
        livres, achado = consulta.get("horarios"), consulta.get("servico")
        nome_servico = achado.get("nome") if isinstance(achado, dict) else None
        if not isinstance(livres, list) or not isinstance(nome_servico, str):
            raise Recusada("Não consegui conferir esse horário na agenda.")
        if hora not in livres:
            outros = ", ".join(_curto(livre, 5) for livre in livres[:12]) or "nenhum"
            raise Recusada(f"Esse horário não está livre. Livres nesse dia: {outros}.")
        try:
            argumentos = {**argumentos, "servico": _servico(nome_servico)}
        except ArgumentoInvalido:
            pass  # nome do servidor fora do formato: fica o que o modelo mandou
        return f"{_curto(nome_servico) or servico} em {_quando(inicio)}", argumentos, None
    agendamento = argumentos["agendamento"]
    if agendamento not in visto.agendamentos:
        consulta = await ferramentas.chamar("consultar_agendamentos", {"cliente": conversa_id})
        _anotar("consultar_agendamentos", {}, consulta, visto)
    marcado = visto.agendamentos.get(agendamento)
    if marcado is None:
        raise Recusada("Não encontrei esse agendamento entre os do cliente.")
    try:
        descricao = f"{_curto(marcado['servico'])} de {_quando(str(marcado['inicio']))}"
    except (KeyError, ValueError):
        raise Recusada("Não consegui conferir esse agendamento na agenda.") from None
    if nome == "cancelar_agendamento":
        if await _paga_do_agendamento(agendamento, ferramentas, conversa_id, nomes, visto):
            visto.aviso = JA_PAGO_CANCELAR
        return descricao, argumentos, None
    if nome != "gerar_cobranca":
        return descricao, argumentos, None
    valor = await _valor_da_cobranca(marcado, ferramentas, conversa_id, nomes, visto)
    return f"{_reais(valor)} para pagar {descricao}", argumentos, valor


async def _paga_do_agendamento(
    agendamento: str, ferramentas: Ferramentas, conversa_id: str, nomes: set[str], visto: _Visto
) -> dict | None:
    """Na pergunta de cancelamento: a cobrança paga do agendamento, se a consulta mostrar.

    Só informa a pergunta. Falha na consulta não impede o cancelamento: quem decide é a
    consulta feita depois do "sim" (executar).
    """
    if "consultar_cobrancas" not in nomes:
        return None
    if visto.cobrancas is None:
        try:
            consulta = await ferramentas.chamar("consultar_cobrancas", {"cliente": conversa_id})
            _anotar("consultar_cobrancas", {}, consulta, visto)
        except (ErroDeBusca, ErroDeFerramenta):
            return None
    return _paga_de(visto.cobrancas or [], agendamento)


def _paga_de(cobrancas: list[dict], agendamento: str) -> dict | None:
    return next(
        (c for c in cobrancas if c["agendamento"] == agendamento and c["situacao"] == "paga"),
        None,
    )


async def _valor_da_cobranca(
    marcado: dict, ferramentas: Ferramentas, conversa_id: str, nomes: set[str], visto: _Visto
) -> int:
    """O valor que a pergunta mostra: o da cobrança que já existe ou o preço do catálogo.

    É uma previsão: o servidor decide o valor ao gerar (ele não recebe valor de ninguém), e o
    catálogo pode mudar até o "sim" ou a cobrança ativa pode não estar entre as consultadas.
    Por isso o valor fica com a pendência e executar() confere a resposta. Sem como conferir,
    ou com mais de um serviço de mesmo nome no catálogo, nada de pergunta: Recusada.
    """
    if visto.cobrancas is None and "consultar_cobrancas" in nomes:
        consulta = await ferramentas.chamar("consultar_cobrancas", {"cliente": conversa_id})
        _anotar("consultar_cobrancas", {}, consulta, visto)
    ativa = next(
        (
            c
            for c in visto.cobrancas or []
            if c["agendamento"] == marcado["id"] and c["situacao"] != "cancelada"
        ),
        None,
    )
    if ativa is not None:
        if ativa["situacao"] == "paga":
            raise Recusada(JA_PAGA)
        valor = _valor(ativa["valor_centavos"])
    else:
        if visto.servicos is None and "consultar_servicos" in nomes:
            consulta = await ferramentas.chamar("consultar_servicos", {})
            _anotar("consultar_servicos", {}, consulta, visto)
        procurado = nome_no_catalogo(str(marcado.get("servico", "")))
        achados = [s for s in visto.servicos or [] if nome_no_catalogo(s["nome"]) == procurado]
        if len(achados) != 1:
            raise Recusada(SEM_PRECO)
        valor = _valor(achados[0].get("preco_centavos"))
    if valor is None:
        raise Recusada("Não consegui conferir o valor desse serviço.")
    if valor == 0:
        raise Recusada(NAO_COBRADO)
    return valor


@dataclass(frozen=True)
class Executada:
    texto: str  # o que o cliente recebe
    registro: str  # o que fica na conversa, para a equipe
    # O que fica no histórico no lugar de `texto`: sem o código de pagamento.
    guardado: str | None = None
    # A ação aconteceu, mas a equipe precisa continuar a conversa (ex.: o valor mudou).
    transferir: bool = False

    @property
    def para_guardar(self) -> str:
        return self.texto if self.guardado is None else self.guardado


async def executar(
    pendencia: Pendencia, ferramentas: Ferramentas, conversa_id: str, agora: datetime
) -> Executada:
    """Roda a ação confirmada. Recusa da ferramenta chega ao cliente com a frase dela.

    Falha de rede sobe para quem chamou: ErroDeBusca quando o pedido não saiu daqui,
    ResultadoDesconhecido quando saiu e a resposta se perdeu (a ação pode ter acontecido).
    """
    definicao = REGISTRO.get(pendencia.ferramenta)
    if definicao is None or not definicao.acao:
        raise ArgumentoInvalido("A pendência não é de uma ação conhecida.")
    # Confere de novo: a pendência veio do banco, e o que sai para o servidor passa por aqui.
    argumentos = conferir(pendencia.ferramenta, pendencia.argumentos)
    enviados = com_cliente(pendencia.ferramenta, argumentos, conversa_id)
    try:
        resultado = await ferramentas.chamar(pendencia.ferramenta, enviados, LEITURA_DA_ACAO)
    except ErroDeFerramenta as erro:
        return Executada(str(erro), registro(pendencia, agora, f"falhou: {erro}"))
    if pendencia.ferramenta == "gerar_cobranca":
        return _cobrada(pendencia, argumentos, resultado, agora)
    texto = definicao.sucesso(argumentos, resultado)
    feito = f"concluída{_qual(resultado)}"
    if pendencia.ferramenta == "cancelar_agendamento":
        return await _cancelado(pendencia, argumentos, ferramentas, conversa_id, agora, feito)
    return Executada(texto, registro(pendencia, agora, feito))


async def _cancelado(
    pendencia: Pendencia,
    argumentos: dict[str, str],
    ferramentas: Ferramentas,
    conversa_id: str,
    agora: datetime,
    feito: str,
) -> Executada:
    """Depois do cancelamento: horário já pago vai para a equipe combinar a devolução.

    Quem decide é esta consulta, feita depois do "sim": ela vê também o pagamento que chegou
    entre a pergunta e o "sim". O cancelamento já aconteceu, então falha aqui não vira
    resultado desconhecido: a equipe confere se havia pagamento.
    """
    try:
        nomes = {ferramenta.nome for ferramenta in await ferramentas.listar()}
        if "consultar_cobrancas" not in nomes:
            return Executada(CANCELADO, registro(pendencia, agora, feito))
        consulta = await ferramentas.chamar("consultar_cobrancas", {"cliente": conversa_id})
        lista = consulta.get("cobrancas") if isinstance(consulta, dict) else None
        if not isinstance(lista, list) or not all(cobranca_no_contrato(c) for c in lista):
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.")
    except (ErroDeBusca, ErroDeFerramenta):
        conferir_pagamento = f"{feito}; conferir se havia pagamento"
        return Executada(CANCELADO, registro(pendencia, agora, conferir_pagamento), transferir=True)
    paga = _paga_de(lista, argumentos["agendamento"])
    if paga is None:
        return Executada(CANCELADO, registro(pendencia, agora, feito))
    texto = (
        f"{CANCELADO} Como ele já estava pago ({_reais(paga['valor_centavos'])}), chamei uma "
        "pessoa da equipe para combinar a devolução com você. Ela responde por aqui assim que "
        "puder."
    )
    devolucao = f"{feito}; cobrança paga {_curto(paga['id'], 64)}: devolução a combinar"
    return Executada(texto, registro(pendencia, agora, devolucao), transferir=True)


def cobranca_gerada_no_contrato(cobranca: object, agendamento: str) -> bool:
    """A resposta de gerar_cobranca: a cobrança deste agendamento, pendente ou paga."""
    if not cobranca_no_contrato(cobranca) or cobranca["agendamento"] != agendamento:
        return False
    pix = cobranca.get("pix_copia_e_cola")
    if pix is not None and (len(pix) > 512 or not pix.isprintable()):
        return False
    if cobranca["situacao"] == "paga":
        return pix is None or not pix.strip()  # paga não tem código
    return cobranca["situacao"] == "pendente"


def _cobrada(
    pendencia: Pendencia, argumentos: dict[str, str], resultado: dict, agora: datetime
) -> Executada:
    """O desfecho de gerar_cobranca, conferido. Fora do contrato: ResultadoDesconhecido (o
    pedido saiu e não dá para dizer ao cliente o que aconteceu; a equipe confere)."""
    cobranca = resultado.get("cobranca") if isinstance(resultado, dict) else None
    if not cobranca_gerada_no_contrato(cobranca, argumentos["agendamento"]):
        raise ResultadoDesconhecido("gerar_cobranca respondeu fora do contrato.")
    qual = _qual(resultado)
    if cobranca["situacao"] == "paga":
        return Executada(JA_PAGA, registro(pendencia, agora, f"já estava paga{qual}"))
    valor, mostrado = cobranca["valor_centavos"], _valor(pendencia.valor_centavos)
    if mostrado is not None and valor != mostrado:
        # O cliente disse sim a outro valor: nada de código. A equipe confere com ele.
        texto = (
            f"O valor mudou: a cobrança ficou em {_reais(valor)}, e não {_reais(mostrado)} "
            "como eu informei. Chamei uma pessoa da equipe para conferir com você antes do "
            "pagamento. Ela responde por aqui assim que puder."
        )
        diferenca = f"concluída com valor diferente do informado: cobrado {_reais(valor)}, "
        diferenca += f"informado {_reais(mostrado)}{qual}"
        return Executada(texto, registro(pendencia, agora, diferenca), transferir=True)
    pix = _pix(resultado)
    if pix is None:
        # Pendente sem código está no contrato: a equipe envia o código.
        sem_codigo = f"concluída sem código de pagamento; a equipe envia{qual}"
        return Executada(COBRANCA_GERADA, registro(pendencia, agora, sem_codigo), transferir=True)
    texto = _sucesso_cobranca(argumentos, resultado)
    # O código Pix vai ao cliente, mas nem o registro nem o histórico o guardam.
    guardado = texto.replace(pix, CODIGO_NAO_GUARDADO) if pix in texto else None
    return Executada(texto, registro(pendencia, agora, f"concluída{qual}"), guardado)


def registro(pendencia: Pendencia, agora: datetime, resultado: str) -> str:
    """A mensagem de sistema que a equipe vê no aplicativo: o quê, quando e o resultado."""
    # Na ordem do registro, e não na guardada: o Postgres (jsonb) devolve as chaves reordenadas.
    definicao = REGISTRO.get(pendencia.ferramenta)
    ordem = list(definicao.argumentos) if definicao else []
    chaves = ordem + sorted(chave for chave in pendencia.argumentos if chave not in ordem)
    argumentos = ", ".join(
        f"{chave}={_curto(pendencia.argumentos[chave])}"
        for chave in chaves
        if chave in pendencia.argumentos
    )
    quando = agora.isoformat(timespec="minutes")
    fim = "" if resultado.endswith((".", "!", "?")) else "."  # a frase do servidor já tem ponto
    return f"Ação {pendencia.ferramenta} ({argumentos}) confirmada em {quando}: {resultado}{fim}"


def _qual(resultado: dict) -> str:
    """O código do que a ação criou ou mudou, para a equipe achar depois."""
    for chave in ("agendamento", "cobranca"):
        item = resultado.get(chave)
        if isinstance(item, dict) and item.get("id"):
            return f" ({chave} {_curto(item['id'], 64)})"
    return ""
