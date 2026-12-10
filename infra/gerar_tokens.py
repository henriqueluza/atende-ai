"""Gera no .env os tokens que os serviços exigem (ADR 0011) e as senhas do banco.

python infra/gerar_tokens.py            # completa o .env desta pasta
python infra/gerar_tokens.py --trocar   # sorteia tokens novos (depois: docker compose up -d)

Só escreve o que falta: token que já existe fica como está. O valor nunca é impresso.
Se o .env ainda não existe, ele nasce como cópia do .env.example.

O segredo da notificação de pagamento (PAGAMENTO_SEGREDO, ADR 0012) é sorteado como os
tokens e trocado junto com eles no --trocar. Depois de trocá-lo, o provedor de pagamento
precisa receber o novo.

A senha do banco só é sorteada quando falta, e nem o --trocar mexe nela: o Postgres fixa
a senha ao criar o volume, e uma senha nova no .env deixaria os serviços sem acesso aos dados.
A senha do papel da agenda (o único acesso do servidor MCP ao banco, ADR 0012) segue o mesmo
molde: sorteada quando falta, nunca trocada sozinha.
"""

import argparse
import os
import secrets
import sys
import tempfile
from pathlib import Path

VARIAVEIS = (
    "CORE_API_TOKEN_ADMIN",
    "CORE_API_TOKEN_BUSCA",
    "MCP_SERVER_TOKEN",
    "AGENT_TOKEN",
    "PAGAMENTO_SEGREDO",
)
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

    for variavel, titulo in SENHAS:
        if _completar_senha(linhas, variavel, titulo):
            escritas.append(variavel)

    if escritas or not env.exists():
        _gravar(env, "\n".join(linhas) + "\n")
    return escritas


SENHA_DO_BANCO = "POSTGRES_PASSWORD"
TITULO_DA_SENHA = "# --- Senha do banco (sorteada por infra/gerar_tokens.py) ---"
# A que o .env.example trazia. Está publicada no repositório, então quem ainda a usa é avisado.
SENHA_DE_EXEMPLO = "troque-esta-senha-local"
# O papel mcp_agenda, que só alcança o esquema da agenda. O preparo do banco no docker compose
# acerta a senha do papel com a deste arquivo a cada subida.
SENHA_DA_AGENDA = "MCP_AGENDA_DB_PASSWORD"
TITULO_DA_SENHA_DA_AGENDA = (
    "# --- Senha do papel da agenda no banco (sorteada por infra/gerar_tokens.py) ---"
)
SENHAS = ((SENHA_DO_BANCO, TITULO_DA_SENHA), (SENHA_DA_AGENDA, TITULO_DA_SENHA_DA_AGENDA))


def _completar_senha(linhas: list[str], variavel: str, titulo: str) -> bool:
    """Sorteia a senha se ela falta ou está vazia. Nunca troca uma que já existe."""
    posicoes = [i for i, linha in enumerate(linhas) if _chave(linha) == variavel]
    if any(_valor(linhas[i]) for i in posicoes):
        return False
    nova = f"{variavel}={secrets.token_urlsafe(32)}"
    if posicoes:
        linhas[posicoes[0]] = nova
        for repetida in reversed(posicoes[1:]):
            del linhas[repetida]
    else:
        linhas += ["", titulo, nova]
    return True


def usa_senha_de_exemplo(env: Path) -> bool:
    """O banco deste .env ainda está com a senha que vinha no exemplo?"""
    linhas = env.read_text(encoding="utf-8").splitlines()
    return any(
        _chave(linha) == SENHA_DO_BANCO and _valor(linha) == SENHA_DE_EXEMPLO for linha in linhas
    )


def _valor(linha: str) -> str:
    return linha.partition("=")[2].strip().strip("\"'")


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
        print(f"Gravado em {env}: {', '.join(escritas)}.")
        print("Se os serviços já estavam no ar, recrie-os: docker compose up -d")
    else:
        print(f"Nada a fazer: os tokens já estão em {env}.")
    if usa_senha_de_exemplo(env):
        print(
            f"Aviso: o banco em {env} ainda usa a senha de exemplo, que é pública. "
            'Veja como trocar em "Senha do banco" no README.',
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
