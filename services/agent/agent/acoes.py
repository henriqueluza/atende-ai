"""Ferramentas pela conversa: o que o modelo pode pedir e o que o código confirma. ADR 0012.

O registro é fechado (nega por padrão): ferramenta que o servidor MCP lista e não está aqui é
ignorada. Consultas rodam direto; ações viram uma pendência e só rodam depois do "sim" do
cliente, decidido em código. O `cliente` nunca vem do modelo: é sempre o id da conversa.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from anyio import to_thread

from agent.atendente import LEITURA_DA_ACAO, ErroDeBusca, ErroDeFerramenta, Ferramentas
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


def _sucesso_cobranca(argumentos: dict, resultado: dict) -> str:
    cobranca = resultado.get("cobranca") if isinstance(resultado, dict) else None
    try:
        valor = int(cobranca["valor_centavos"])
        pix = _curto(cobranca["pix_copia_e_cola"], 512)
    except (TypeError, KeyError, ValueError):
        return "Pronto! A cobrança foi gerada. A equipe envia o código de pagamento por aqui."
    reais = f"{valor // 100:,}".replace(",", ".") + f",{valor % 100:02d}"
    return f"Pronto! Para pagar R$ {reais}, use este Pix copia e cola:\n{pix}"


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
        sucesso=lambda a, r: "Pronto, o agendamento foi cancelado.",
    ),
    "gerar_cobranca": Definicao(
        {"agendamento": _id},
        com_cliente=True,
        confirmar=lambda descricao: f"Posso gerar o Pix para pagar {descricao}? {_RESPONDA}",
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
    vistos: dict[str, dict] = {}  # agendamentos que as consultas mostraram, pelo id
    horarios: dict[tuple[str, str], dict] = {}  # consultas de horário, por (serviço, dia)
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
                descricao, argumentos = await _descrever(
                    decisao.ferramenta, argumentos, ferramentas, conversa_id, vistos, horarios
                )
            except (Recusada, ErroDeFerramenta) as erro:
                passos.append(Passo(decisao, erro=str(erro)))
                continue
            pendencia = Pendencia(decisao.ferramenta, argumentos, agora)
            return Pedida(pendencia, definicao.confirmar(descricao))
        enviados = com_cliente(decisao.ferramenta, argumentos, conversa_id)
        try:
            resultado = await ferramentas.chamar(decisao.ferramenta, enviados)
        except ErroDeFerramenta as erro:
            passos.append(Passo(decisao, erro=str(erro)))
            continue
        _anotar(decisao.ferramenta, argumentos, resultado, vistos, horarios)
        passos.append(Passo(decisao, resultado=resultado))


def _anotar(nome: str, argumentos: dict, resultado: dict, vistos: dict, horarios: dict) -> None:
    """Guarda o que uma consulta mostrou, para a pergunta de confirmação usar.

    Resultado fora do contrato numa consulta que o modelo vai ler é problema técnico.
    """
    if nome == "consultar_servicos":
        lista = resultado.get("servicos")
        if not isinstance(lista, list) or not all(_servico_do_catalogo(s) for s in lista):
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.")
    elif nome == "consultar_agendamentos":
        lista = resultado.get("agendamentos")
        if not isinstance(lista, list):
            raise ErroDeBusca("O servidor MCP respondeu fora do contrato.")
        for agendamento in lista:
            if isinstance(agendamento, dict) and isinstance(agendamento.get("id"), str):
                vistos[agendamento["id"]] = agendamento
    elif nome == "consultar_horarios":
        horarios[(argumentos["servico"].lower(), argumentos["dia"])] = resultado


def _servico_do_catalogo(servico: object) -> bool:
    """Um item de consultar_servicos: objeto com o nome do serviço em texto curto."""
    if not isinstance(servico, dict) or not isinstance(servico.get("nome"), str):
        return False
    nome = servico["nome"].strip()
    return 0 < len(nome) <= 60 and nome.isprintable()


async def _descrever(
    nome: str,
    argumentos: dict[str, str],
    ferramentas: Ferramentas,
    conversa_id: str,
    vistos: dict[str, dict],
    horarios: dict[tuple[str, str], dict],
) -> tuple[str, dict[str, str]]:
    """Confere a ação na agenda: como ela aparece na pergunta e os argumentos da pendência.

    O que a agenda ainda não mostrou nesta mensagem o código consulta, no máximo uma vez por
    pendência (fora do limite de chamadas do modelo). O nome do serviço, o dia e a hora vêm
    do servidor, nunca do texto do modelo: o serviço da pendência passa a ser o nome do
    catálogo. Não confirmado: Recusada, e nada fica pendente.
    """
    if nome == "agendar":
        servico, inicio = argumentos["servico"], argumentos["inicio"]
        dia, hora = inicio[:10], inicio[11:16]
        consulta = horarios.get((servico.lower(), dia))
        if consulta is None:
            pedido = {"servico": servico, "dia": dia}
            consulta = await ferramentas.chamar("consultar_horarios", pedido)
            _anotar("consultar_horarios", pedido, consulta, vistos, horarios)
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
        return f"{_curto(nome_servico) or servico} em {_quando(inicio)}", argumentos
    agendamento = argumentos["agendamento"]
    if agendamento not in vistos:
        consulta = await ferramentas.chamar("consultar_agendamentos", {"cliente": conversa_id})
        _anotar("consultar_agendamentos", {}, consulta, vistos, horarios)
    visto = vistos.get(agendamento)
    if visto is None:
        raise Recusada("Não encontrei esse agendamento entre os do cliente.")
    try:
        return f"{_curto(visto['servico'])} de {_quando(str(visto['inicio']))}", argumentos
    except (KeyError, ValueError):
        raise Recusada("Não consegui conferir esse agendamento na agenda.") from None


@dataclass(frozen=True)
class Executada:
    texto: str  # o que o cliente recebe
    registro: str  # o que fica na conversa, para a equipe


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
    texto = definicao.sucesso(argumentos, resultado)
    return Executada(texto, registro(pendencia, agora, f"concluída{_qual(resultado)}"))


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
