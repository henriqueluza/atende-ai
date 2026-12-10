"""O comando que prepara os tokens no .env (infra/gerar_tokens.py)."""

import importlib.util
import stat
from pathlib import Path

import pytest
from core_api.autenticacao import tokens_do_ambiente
from mcp_server.autenticacao import token_do_ambiente

_ARQUIVO = Path(__file__).parent.parent / "infra" / "gerar_tokens.py"
_spec = importlib.util.spec_from_file_location("gerar_tokens", _ARQUIVO)
gerar_tokens = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gerar_tokens)


def _ler(env: Path) -> dict[str, str]:
    pares = (linha.partition("=") for linha in env.read_text(encoding="utf-8").splitlines())
    return {chave: valor for chave, igual, valor in pares if igual and not chave.startswith("#")}


@pytest.fixture
def pasta(tmp_path):
    (tmp_path / ".env.example").write_text(
        "POSTGRES_PASSWORD=troque\nCORE_API_TOKEN_ADMIN=\nCORE_API_TOKEN_BUSCA=\n", encoding="utf-8"
    )
    return tmp_path


def test_cria_o_env_a_partir_do_exemplo_com_tokens_que_o_core_api_aceita(pasta, capsys):
    env = pasta / ".env"

    assert gerar_tokens.main(["--env", str(env)]) == 0

    valores = _ler(env)
    assert valores["POSTGRES_PASSWORD"] == "troque"
    tokens_do_ambiente(valores)  # não levanta: tamanho, formato e diferentes entre si
    # O valor fica só no arquivo, que só o dono lê.
    saida = capsys.readouterr().out
    for variavel in gerar_tokens.VARIAVEIS:
        assert len(valores[variavel]) >= 32 and valores[variavel] not in saida
    diferentes = {valores[variavel] for variavel in gerar_tokens.VARIAVEIS}
    assert len(diferentes) == len(gerar_tokens.VARIAVEIS)
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_nao_troca_token_que_ja_existe_nem_mexe_no_resto(pasta):
    env = pasta / ".env"
    antigo = "a" * 40
    env.write_text(f"# meu comentário\nOUTRA=1\nCORE_API_TOKEN_ADMIN={antigo}\n", encoding="utf-8")

    gerar_tokens.main(["--env", str(env)])
    primeira = env.read_text(encoding="utf-8")
    gerar_tokens.main(["--env", str(env)])

    valores = _ler(env)
    assert valores["CORE_API_TOKEN_ADMIN"] == antigo
    assert valores["OUTRA"] == "1" and "# meu comentário" in primeira
    assert len(valores["CORE_API_TOKEN_BUSCA"]) >= 32
    assert env.read_text(encoding="utf-8") == primeira  # rodar de novo não muda nada


def test_segredo_da_notificacao_sai_como_o_servidor_mcp_exige(pasta, capsys):
    """O servidor MCP com a agenda não sobe sem ele: >= 32 caracteres e diferente dos tokens."""
    env = pasta / ".env"

    gerar_tokens.main(["--env", str(env)])

    valores = _ler(env)
    segredo = token_do_ambiente("PAGAMENTO_SEGREDO", valores)  # não levanta
    tokens = {valores[v] for v in gerar_tokens.VARIAVEIS if v != "PAGAMENTO_SEGREDO"}
    assert segredo not in tokens
    assert segredo not in capsys.readouterr().out


def test_segredo_da_notificacao_so_muda_no_trocar(pasta):
    env = pasta / ".env"
    gerar_tokens.main(["--env", str(env)])
    antes = _ler(env)["PAGAMENTO_SEGREDO"]

    gerar_tokens.main(["--env", str(env)])
    mantido = _ler(env)["PAGAMENTO_SEGREDO"]
    gerar_tokens.main(["--env", str(env), "--trocar"])

    assert mantido == antes
    assert _ler(env)["PAGAMENTO_SEGREDO"] != antes


@pytest.mark.parametrize("exemplo", ["POSTGRES_USER=atende\nPOSTGRES_PASSWORD=\n", "OUTRA=1\n", ""])
def test_instalacao_nova_ganha_senha_do_banco_sorteada(tmp_path, exemplo, capsys):
    (tmp_path / ".env.example").write_text(exemplo, encoding="utf-8")
    env = tmp_path / ".env"

    assert gerar_tokens.main(["--env", str(env)]) == 0

    valores = _ler(env)
    senha = valores["POSTGRES_PASSWORD"]
    assert len(senha) >= 32
    assert env.read_text(encoding="utf-8").count("POSTGRES_PASSWORD=") == 1
    assert senha not in {valores[token] for token in gerar_tokens.VARIAVEIS}
    saida = capsys.readouterr()
    assert senha not in saida.out + saida.err and "POSTGRES_PASSWORD" in saida.out
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


@pytest.mark.parametrize("opcoes", [[], ["--trocar"]])
def test_senha_do_banco_que_ja_existe_nunca_e_trocada(pasta, opcoes, capsys):
    """O Postgres fixa a senha ao criar o volume: uma nova no .env trancaria os dados."""
    env = pasta / ".env"
    env.write_text("POSTGRES_PASSWORD=a-senha-que-o-volume-conhece\n", encoding="utf-8")

    gerar_tokens.main(["--env", str(env), *opcoes])

    assert _ler(env)["POSTGRES_PASSWORD"] == "a-senha-que-o-volume-conhece"
    saida = capsys.readouterr()
    assert "POSTGRES_PASSWORD" not in saida.out and saida.err == ""


@pytest.mark.parametrize("exemplo", ["MCP_AGENDA_DB_PASSWORD=\n", "OUTRA=1\n", ""])
def test_instalacao_nova_ganha_senha_do_papel_da_agenda_sorteada(tmp_path, exemplo, capsys):
    (tmp_path / ".env.example").write_text(exemplo, encoding="utf-8")
    env = tmp_path / ".env"

    assert gerar_tokens.main(["--env", str(env)]) == 0

    valores = _ler(env)
    senha = valores["MCP_AGENDA_DB_PASSWORD"]
    assert len(senha) >= 32
    assert env.read_text(encoding="utf-8").count("MCP_AGENDA_DB_PASSWORD=") == 1
    outras = {valores[token] for token in gerar_tokens.VARIAVEIS} | {valores["POSTGRES_PASSWORD"]}
    assert senha not in outras
    saida = capsys.readouterr()
    assert senha not in saida.out + saida.err and "MCP_AGENDA_DB_PASSWORD" in saida.out


@pytest.mark.parametrize("opcoes", [[], ["--trocar"]])
def test_senha_do_papel_da_agenda_que_ja_existe_nunca_e_trocada(pasta, opcoes, capsys):
    env = pasta / ".env"
    env.write_text("MCP_AGENDA_DB_PASSWORD=a-senha-que-o-papel-conhece\n", encoding="utf-8")

    gerar_tokens.main(["--env", str(env), *opcoes])

    assert _ler(env)["MCP_AGENDA_DB_PASSWORD"] == "a-senha-que-o-papel-conhece"
    assert "MCP_AGENDA_DB_PASSWORD" not in capsys.readouterr().out


def test_o_exemplo_do_repositorio_nao_traz_senha_do_papel_da_agenda():
    exemplo = _ler(Path(__file__).parent.parent / ".env.example")

    assert exemplo["MCP_AGENDA_DB_PASSWORD"] == ""


def test_quem_ainda_usa_a_senha_de_exemplo_e_avisado_sem_que_ela_seja_trocada(pasta, capsys):
    env = pasta / ".env"
    env.write_text(f"POSTGRES_PASSWORD={gerar_tokens.SENHA_DE_EXEMPLO}\n", encoding="utf-8")

    for _ in range(2):  # o aviso continua aparecendo enquanto a senha não for trocada
        assert gerar_tokens.main(["--env", str(env)]) == 0
        assert _ler(env)["POSTGRES_PASSWORD"] == gerar_tokens.SENHA_DE_EXEMPLO
        assert "Senha do banco" in capsys.readouterr().err


def test_o_exemplo_do_repositorio_nao_traz_senha_do_banco():
    exemplo = _ler(Path(__file__).parent.parent / ".env.example")

    assert exemplo["POSTGRES_PASSWORD"] == ""


def test_trocar_sorteia_tokens_novos_sem_deixar_linha_repetida(pasta):
    env = pasta / ".env"
    env.write_text("CORE_API_TOKEN_ADMIN=antigo\nCORE_API_TOKEN_ADMIN=repetido\n", encoding="utf-8")

    gerar_tokens.main(["--env", str(env), "--trocar"])

    texto = env.read_text(encoding="utf-8")
    assert texto.count("CORE_API_TOKEN_ADMIN=") == 1 and texto.count("CORE_API_TOKEN_BUSCA=") == 1
    assert "antigo" not in texto and "repetido" not in texto


def test_linha_comentada_nao_conta_como_token(pasta):
    env = pasta / ".env"
    env.write_text("# CORE_API_TOKEN_ADMIN=exemplo-comentado\n", encoding="utf-8")

    gerar_tokens.main(["--env", str(env)])

    assert len(_ler(env)["CORE_API_TOKEN_ADMIN"]) >= 32


def test_o_exemplo_do_repositorio_nao_traz_token_pronto():
    exemplo = _ler(Path(__file__).parent.parent / ".env.example")

    for variavel in gerar_tokens.VARIAVEIS:
        assert exemplo[variavel] == "", f"{variavel} não pode vir preenchido no exemplo"
