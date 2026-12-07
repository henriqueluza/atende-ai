"""Gera no .env os tokens que os serviços exigem de quem os chama (ADR 0011).

python infra/gerar_tokens.py            # completa o .env desta pasta
python infra/gerar_tokens.py --trocar   # sorteia tokens novos (depois: docker compose up -d)

Só escreve o que falta: token que já existe fica como está. O valor nunca é impresso.
Se o .env ainda não existe, ele nasce como cópia do .env.example.
"""

import argparse
import os
import secrets
import sys
import tempfile
from pathlib import Path

VARIAVEIS = ("CORE_API_TOKEN_ADMIN", "CORE_API_TOKEN_BUSCA", "MCP_SERVER_TOKEN")
TITULO = "# --- Tokens entre os serviços (gerados por infra/gerar_tokens.py) ---"


def completar(env: Path, exemplo: Path, trocar: bool = False) -> list[str]:
    """Garante um token para cada variável e devolve o nome das que foram escritas."""
    if env.exists():
        linhas = env.read_text(encoding="utf-8").splitlines()
    elif exemplo.exists():
        linhas = exemplo.read_text(encoding="utf-8").splitlines()
    else:
        linhas = []

    escritas = []
    for variavel in VARIAVEIS:
        posicoes = [i for i, linha in enumerate(linhas) if _chave(linha) == variavel]
        tem_valor = any(linhas[i].partition("=")[2].strip() for i in posicoes)
        if tem_valor and not trocar:
            continue
        # 32 bytes sorteados pelo sistema: 43 caracteres, só letras, números, "-" e "_".
        nova = f"{variavel}={secrets.token_urlsafe(32)}"
        if posicoes:
            linhas[posicoes[0]] = nova
            for repetida in reversed(posicoes[1:]):
                del linhas[repetida]
        else:
            if TITULO not in linhas:
                linhas += ["", TITULO]
            linhas.append(nova)
        escritas.append(variavel)

    if escritas or not env.exists():
        _gravar(env, "\n".join(linhas) + "\n")
    return escritas


def _chave(linha: str) -> str:
    """Nome da variável de uma linha CHAVE=valor. Comentário e linha solta não contam."""
    chave, igual, _ = linha.partition("=")
    return chave.strip() if igual and not chave.lstrip().startswith("#") else ""


def _gravar(arquivo: Path, texto: str) -> None:
    """Grava de uma vez só e com leitura apenas para o dono: o arquivo guarda segredos."""
    descritor, temporario = tempfile.mkstemp(dir=arquivo.parent, prefix=".env.")
    try:
        with os.fdopen(descritor, "w", encoding="utf-8") as saida:
            saida.write(texto)
        os.chmod(temporario, 0o600)
        os.replace(temporario, arquivo)
    except BaseException:
        Path(temporario).unlink(missing_ok=True)
        raise


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    leitor.add_argument("--env", default=".env", help="arquivo a completar (padrão: .env)")
    leitor.add_argument("--trocar", action="store_true", help="sorteia tokens novos")
    opcoes = leitor.parse_args(argumentos)
    env = Path(opcoes.env)
    try:
        escritas = completar(env, env.with_name(".env.example"), opcoes.trocar)
    except OSError as erro:
        print(f"Erro: não consegui gravar {env}: {erro.strerror}", file=sys.stderr)
        return 1
    if escritas:
        print(f"Tokens gravados em {env}: {', '.join(escritas)}.")
        print("Se os serviços já estavam no ar, recrie-os: docker compose up -d")
    else:
        print(f"Nada a fazer: os tokens já estão em {env}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
