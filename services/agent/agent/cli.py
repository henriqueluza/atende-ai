"""Linha de comando do agente.

python -m agent.cli ingest exemplos/faq-salao.md --visibilidade publico
python -m agent.cli ask "Qual o horário de funcionamento?"
python -m agent.cli avaliar ml/avaliacao/perguntas.jsonl --nota "Busca híbrida"
python -m agent.cli conversar        # o atendimento do WhatsApp, simulado no terminal
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import httpx

from agent.atendente import (
    SCORE_MINIMO,
    Buscar,
    ErroDeBusca,
    Ferramentas,
    Resposta,
    busca_por_mcp,
    ferramentas_por_mcp,
    responder,
)
from agent.llm import LLM, MODELO_PADRAO, ErroDoLLM, LLMClaude, LLMFalso


def main(argumentos: list[str] | None = None) -> int:
    carregar_env()
    opcoes = _ler_argumentos(argumentos)
    try:
        if opcoes.comando == "ingest":
            print(ingerir(Path(opcoes.arquivo), opcoes.visibilidade, _core_api()))
        elif opcoes.comando == "avaliar":
            print(avaliar(Path(opcoes.arquivo), opcoes.versao, opcoes.nota, _core_api()))
        elif opcoes.comando == "conversar":
            asyncio.run(conversar())
        else:
            buscar = buscar_no_mcp()
            minimo = float(os.environ.get("SCORE_MINIMO") or SCORE_MINIMO)
            resposta = responder(opcoes.pergunta, buscar, escolher_llm(), opcoes.k, minimo)
            print(formatar(asyncio.run(resposta)))
    except (ErroDeBusca, ErroDoLLM, ErroDeUso, ValueError) as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    return 0


class ErroDeUso(Exception):
    """Problema que a pessoa resolve: arquivo, configuração ou serviço fora do ar."""


# Estes formatos passam pela fila do core-api, que lê o texto (com OCR quando é imagem).
FORMATOS_DE_ARQUIVO = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


def ingerir(arquivo: Path, visibilidade: str, core_api: httpx.Client) -> str:
    if arquivo.suffix.lower() in FORMATOS_DE_ARQUIVO:
        return _enviar_arquivo(arquivo, visibilidade, core_api)
    try:
        conteudo = arquivo.read_text(encoding="utf-8-sig")  # aceita arquivo com BOM
    except (OSError, UnicodeDecodeError) as erro:
        raise ErroDeUso(f"Não consegui ler {arquivo} como texto UTF-8.") from erro
    corpo = {"nome": arquivo.name, "conteudo": conteudo, "visibilidade": visibilidade}
    dados = _pedir(core_api, "POST", "/documentos", 201, "o documento", json=corpo)
    return (
        f"Documento {dados['nome']} indexado como {dados['visibilidade']}: "
        f"{dados['trechos']} trecho(s)."
    )


def _enviar_arquivo(arquivo: Path, visibilidade: str, core_api: httpx.Client) -> str:
    try:
        conteudo = arquivo.read_bytes()
    except OSError as erro:
        raise ErroDeUso(f"Não consegui ler {arquivo}.") from erro
    parametros = {"nome": arquivo.name, "visibilidade": visibilidade}
    dados = _pedir(
        core_api,
        "POST",
        "/documentos/arquivo",
        202,
        "o arquivo",
        params=parametros,
        content=conteudo,
    )
    return (
        f"Arquivo {dados['nome']} recebido como {dados['visibilidade']} e colocado na fila. "
        "Ele entra na busca quando o processamento terminar."
    )


def avaliar(arquivo: Path, versao: str, nota: str | None, core_api: httpx.Client) -> str:
    """Envia o conjunto de perguntas (uma por linha, em JSON) e mostra o resultado."""
    try:
        linhas = arquivo.read_text(encoding="utf-8").splitlines()
        perguntas = [json.loads(linha) for linha in linhas if linha.strip()]
    except (OSError, UnicodeDecodeError, ValueError) as erro:
        raise ErroDeUso(f"Não consegui ler {arquivo} como JSON, uma pergunta por linha.") from erro
    corpo = {"perguntas": perguntas, "versao": versao, "nota": nota}
    dados = _pedir(core_api, "POST", "/avaliacao/execucoes", 201, "a avaliação", json=corpo)
    return (
        f"{dados['acertos']} de {dados['perguntas']} perguntas trouxeram o documento certo "
        f"(busca {dados['modo']}, MRR {dados['mrr']:.2f})."
    )


async def conversar(ler=input, escrever=print) -> None:
    """Simula no terminal uma conversa do WhatsApp: mesmo fluxo, sem enviar nada a ninguém.

    Vale o aviso de privacidade, o histórico, "atendente" e "apagar meus dados". As conversas
    ficam só na memória deste comando. "/arquivo caminho [legenda]" envia um arquivo da sua
    máquina como se fosse o cliente (PDF, JPG ou PNG), pelo mesmo caminho do WhatsApp.

    Como no WhatsApp, as ações (agenda e cobrança) valem quando o servidor MCP as oferece, com
    a mesma confirmação decidida por código. O que for marcado fica na agenda do servidor.
    """
    # Importados aqui porque estes módulos dependem deste (ErroDeUso, escolher_llm).
    from agent.atendimento import Atendimento
    from agent.canal import CanalFalso, Recebida
    from agent.config import ler_regras
    from agent.conversas_memoria import ConversasMemoria

    canal = CanalFalso()
    buscar = buscar_no_mcp()
    regras = ler_regras(os.environ)
    atendimento = Atendimento(
        ConversasMemoria(), canal, buscar, escolher_llm(), regras, ferramentas=ferramentas_no_mcp()
    )
    escrever("Escreva como se fosse um cliente no WhatsApp. Linha vazia ou Ctrl+D encerra.")
    numero = 0
    while True:
        try:
            texto = ler("você> ")
        except EOFError:
            break
        if not texto.strip():
            break
        numero += 1
        midia = None
        if texto.startswith("/arquivo "):
            midia = _midia_do_terminal(texto, f"{numero}", canal, regras.arquivo_maximo_mb)
            if midia is None:
                escrever("(não encontrei esse arquivo)")
                continue
        recebida = Recebida(f"terminal-{numero}", "5500000000000", None if midia else texto, midia)
        await atendimento.receber(recebida)
        if not canal.enviadas:
            escrever("(sem resposta: a conversa está com a equipe)")
        while canal.enviadas:
            escrever(f"atendente> {_sem_controle(canal.enviadas.popleft()[1])}")


_TIPOS_PELA_EXTENSAO = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def _midia_do_terminal(linha: str, id: str, canal, maximo_mb: int):
    """Põe o arquivo no canal falso, como se a Meta o guardasse, e devolve a mídia recebida."""
    from agent.arquivos import MB, Midia

    caminho, _, legenda = linha.removeprefix("/arquivo ").strip().partition(" ")
    arquivo = Path(caminho).expanduser()
    if not arquivo.is_file():
        return None
    with arquivo.open("rb") as entrada:
        canal.midias[id] = entrada.read(maximo_mb * MB + 1)  # um byte a mais: o corte aparece
    tipo = _TIPOS_PELA_EXTENSAO.get(arquivo.suffix.lower(), "application/octet-stream")
    return Midia(id, tipo, arquivo.name, legenda.strip() or None)


def _pedir(core_api: httpx.Client, metodo: str, caminho: str, esperado: int, o_que: str, **kw):
    try:
        resposta = core_api.request(metodo, caminho, **kw)
    except httpx.HTTPError as erro:
        raise ErroDeUso("Não consegui falar com o core-api. Rodou docker compose up?") from erro
    try:
        dados = resposta.json()
    except ValueError:
        dados = {}
    if resposta.status_code != esperado or not isinstance(dados, dict):
        detalhe = dados.get("detail") if isinstance(dados, dict) else None
        motivo = f": {detalhe}" if isinstance(detalhe, str) else "."
        raise ErroDeUso(f"O core-api recusou {o_que} (HTTP {resposta.status_code}){motivo}")
    return dados


def escolher_llm(ambiente: dict[str, str] | None = None) -> LLM:
    ambiente = os.environ if ambiente is None else ambiente
    provedor = ambiente.get("LLM_PROVIDER") or "fake"
    if provedor == "fake":
        return LLMFalso()
    if provedor == "anthropic":
        if not ambiente.get("ANTHROPIC_API_KEY"):
            raise ErroDeUso("LLM_PROVIDER=anthropic exige ANTHROPIC_API_KEY no .env.")
        return LLMClaude(ambiente.get("LLM_MODEL") or MODELO_PADRAO)
    raise ErroDeUso(f"LLM_PROVIDER desconhecido: {provedor!r}. Use 'fake' ou 'anthropic'.")


def formatar(resposta: Resposta) -> str:
    linhas = ["Resposta:"] + [f"  {linha}" for linha in _sem_controle(resposta.texto).splitlines()]
    if resposta.fontes:
        linhas += ["", "Fontes:"]
    for numero, fonte in enumerate(resposta.fontes, start=1):
        linhas.append(f"  [{numero}] {_sem_controle(fonte.documento)} (score {fonte.score:.2f})")
        trecho = _sem_controle(fonte.trecho)
        linhas += [f"      {linha}" for linha in trecho.splitlines() if linha.strip()]
    return "\n".join(linhas)


def _sem_controle(texto: str) -> str:
    """Tira caracteres de controle (menos quebra de linha e tab) antes de imprimir.

    O texto vem de documentos enviados por pessoas e poderia trazer códigos que mexem no terminal.
    """
    return "".join(letra for letra in texto if letra in "\n\t" or letra.isprintable())


# Só estas variáveis são lidas do .env. Um .env desconhecido na pasta atual não consegue,
# por exemplo, desviar as chamadas da Anthropic para outro endereço.
VARIAVEIS_DO_ENV = {
    "LLM_PROVIDER",
    "LLM_MODEL",
    "ANTHROPIC_API_KEY",
    "CORE_API_URL",
    "CORE_API_TOKEN_ADMIN",
    "MCP_SERVER_URL",
    "MCP_SERVER_TOKEN",
    "AGENT_TOKEN",
    "SCORE_MINIMO",
    "DATABASE_URL",
    "WHATSAPP_PROVIDER",
    "WHATSAPP_NUMERO_ID",
    "WHATSAPP_TOKEN",
    "WHATSAPP_APP_SECRET",
    "WHATSAPP_VERIFY_TOKEN",
    "WHATSAPP_API_VERSAO",
    "NEGOCIO_NOME",
    "RETENCAO_DIAS",
    "TRANSFERIR_APOS",
    "LIMITE_POR_MINUTO",
    "NEGOCIO_FUSO",
    "CONFIRMACAO_MINUTOS",
    "ARQUIVO_MAXIMO_MB",
    "ARQUIVOS_POR_CONVERSA",
}


def carregar_env(arquivo: Path = Path(".env")) -> None:
    """Lê linhas CHAVE=valor do .env. Variável já definida no terminal tem prioridade."""
    if not arquivo.is_file():
        return
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        chave, separador, valor = linha.partition("=")
        if separador and chave.strip() in VARIAVEIS_DO_ENV:
            os.environ.setdefault(chave.strip(), valor.strip().strip("\"'"))


def buscar_no_mcp(ambiente: Mapping[str, str] | None = None) -> Buscar:
    """A busca pelo servidor MCP do ambiente, com o token que ele exige de quem o chama.

    É por aqui que o terminal, o serviço do agente e o webhook chegam ao acervo.
    """
    return busca_por_mcp(*_mcp_do_ambiente(ambiente))


def ferramentas_no_mcp(ambiente: Mapping[str, str] | None = None) -> Ferramentas:
    """As outras ferramentas do mesmo servidor MCP (agenda e cobrança), para o atendimento do
    WhatsApp e para o `conversar`, que o simula no terminal.

    O `ask` e o /perguntas não usam: lá o atendente só busca e redige. O serviço HTTP usa na
    rota da equipe com a agenda da conversa.
    """
    return ferramentas_por_mcp(*_mcp_do_ambiente(ambiente))


def _mcp_do_ambiente(ambiente: Mapping[str, str] | None) -> tuple[str, str]:
    ambiente = os.environ if ambiente is None else ambiente
    endereco = ambiente.get("MCP_SERVER_URL") or "http://localhost:8001/mcp"
    token = ambiente.get("MCP_SERVER_TOKEN") or ""
    if not token:
        raise ErroDeUso(
            "Falta MCP_SERVER_TOKEN no .env. Gere os tokens com: python infra/gerar_tokens.py"
        )
    if not (token.isascii() and token.isprintable() and " " not in token):
        raise ErroDeUso("MCP_SERVER_TOKEN não pode ter espaço nem acento.")
    return endereco, token


def _core_api(ambiente: dict[str, str] | None = None) -> httpx.Client:
    """Cliente do núcleo para `ingest` e `avaliar`, com o token de quem administra o acervo."""
    ambiente = os.environ if ambiente is None else ambiente
    endereco = ambiente.get("CORE_API_URL") or "http://localhost:8000"
    token = ambiente.get("CORE_API_TOKEN_ADMIN") or ""
    if not token:
        raise ErroDeUso(
            "Falta CORE_API_TOKEN_ADMIN no .env. Gere os tokens com: python infra/gerar_tokens.py"
        )
    if not (token.isascii() and token.isprintable() and " " not in token):
        raise ErroDeUso("CORE_API_TOKEN_ADMIN não pode ter espaço nem acento.")
    # O token dá acesso total ao acervo: sem https ele só viaja dentro desta máquina.
    url = httpx.URL(endereco)
    local = url.host in ("localhost", "127.0.0.1", "::1")
    if url.scheme != "https" and not (url.scheme == "http" and local):
        raise ErroDeUso("CORE_API_URL fora desta máquina precisa começar com https://.")
    return httpx.Client(base_url=url, timeout=60, headers={"Authorization": f"Bearer {token}"})


def _ler_argumentos(argumentos: list[str] | None) -> argparse.Namespace:
    leitor = argparse.ArgumentParser(prog="python -m agent.cli", description="Agente do atende-ai")
    comandos = leitor.add_subparsers(dest="comando", required=True)
    ingest = comandos.add_parser(
        "ingest", help="envia um documento ao acervo (texto, markdown, PDF ou imagem)"
    )
    ingest.add_argument("arquivo")
    ingest.add_argument("--visibilidade", required=True, choices=["publico", "interno"])
    avalia = comandos.add_parser("avaliar", help="mede a busca com um conjunto de perguntas")
    avalia.add_argument("arquivo")
    avalia.add_argument("--versao", default="", help="identifica a execução (ex.: o commit)")
    avalia.add_argument("--nota", default=None, help="o que mudou desde a última execução")
    comandos.add_parser("conversar", help="simula no terminal uma conversa do WhatsApp")
    ask = comandos.add_parser("ask", help="faz uma pergunta ao acervo público")
    ask.add_argument("pergunta")
    ask.add_argument(
        "-k",
        type=int,
        default=3,
        choices=range(1, 11),
        metavar="K",
        help="trechos a buscar (1 a 10)",
    )
    return leitor.parse_args(argumentos)


if __name__ == "__main__":
    sys.exit(main())
