"""O catálogo de serviços: o de exemplo é coerente, e arquivo inválido não deixa subir."""

import re
import secrets
from datetime import time
from pathlib import Path

import pytest
from mcp_server.catalogo import ErroDeCatalogo, ler_catalogo

from .conftest import CATALOGO_DE_EXEMPLO

EXEMPLOS = CATALOGO_DE_EXEMPLO.parent

VALIDO = """
[funcionamento]
dias = ["terça", "Sábado"]
abertura = "09:00"
fechamento = "12:00"
intervalo_minutos = 30

[[servicos]]
nome = "Corte"
duracao_minutos = 30
preco_centavos = 4500
"""


def _escrever(pasta: Path, conteudo: str | bytes) -> Path:
    arquivo = pasta / "servicos.toml"
    if isinstance(conteudo, str):
        arquivo.write_text(conteudo, encoding="utf-8")
    else:
        arquivo.write_bytes(conteudo)
    return arquivo


def test_o_exemplo_tem_o_funcionamento_do_faq():
    funcionamento = ler_catalogo(CATALOGO_DE_EXEMPLO).funcionamento
    faq = (EXEMPLOS / "faq-salao.md").read_text("utf-8")

    assert "terça a sábado, das 9h às 19h" in faq
    assert funcionamento.dias == {1, 2, 3, 4, 5}  # terça a sábado
    assert (funcionamento.abertura, funcionamento.fechamento) == (time(9), time(19))


def test_os_precos_do_exemplo_sao_os_da_tabela_de_servicos():
    tabela = (EXEMPLOS / "servicos-e-precos.md").read_text("utf-8")
    precos = {
        nome.strip().casefold(): int(reais) * 100
        for nome, reais in re.findall(r"([A-Za-zÀ-ú ]+)(?: \([^)]*\))?: R\$ (\d+)", tabela)
    }
    renomeados = {
        "manicure e pedicure": "manicure e pedicure juntas",
        "design de sobrancelha com henna": "design com henna",
    }

    for servico in ler_catalogo(CATALOGO_DE_EXEMPLO).servicos:
        if servico.preco_centavos == 0:
            assert "gratuita" in tabela  # a avaliação de coloração e química
            continue
        nome = servico.nome.casefold()
        assert precos[renomeados.get(nome, nome)] == servico.preco_centavos, servico.nome


def test_dias_com_acento_e_maiusculas_sao_aceitos(tmp_path):
    catalogo = ler_catalogo(_escrever(tmp_path, VALIDO))

    assert catalogo.funcionamento.dias == {1, 5}
    assert catalogo.buscar("CORTE").nome == "Corte"


def test_nome_do_servico_com_acento_e_encontrado_de_qualquer_jeito():
    catalogo = ler_catalogo(CATALOGO_DE_EXEMPLO)

    for pedido in ("Esmaltação em gel", "esmaltacao em gel", "ESMALTAÇÃO  EM  GEL", "Buco"):
        assert catalogo.buscar(pedido) is not None, pedido
    assert catalogo.buscar("Esmaltação") is None  # nome pela metade não vale


def test_sem_o_arquivo_o_erro_diz_qual_variavel_conferir(tmp_path):
    with pytest.raises(ErroDeCatalogo, match="SERVICOS_ARQUIVO: não foi possível ler"):
        ler_catalogo(tmp_path / "nao-existe.toml")


SEGREDO = "segredo-" + secrets.token_hex(8)

INVALIDOS = {
    "toml quebrado": f'[funcionamento\nsenha = "{SEGREDO}"',
    "texto solto": f"{SEGREDO} = = =",
    "sem serviços": VALIDO.split("[[servicos]]")[0],
    "preço negativo": VALIDO.replace("4500", "-1"),
    "preço em texto": VALIDO.replace("4500", f'"{SEGREDO}"'),
    "preço quebrado": VALIDO.replace("4500", "45.5"),
    "preço como verdadeiro": VALIDO.replace("4500", "true"),
    "duração zero": VALIDO.replace("duracao_minutos = 30", "duracao_minutos = 0"),
    "nome vazio": VALIDO.replace('"Corte"', '"  "'),
    "nome enorme": VALIDO.replace('"Corte"', f'"{SEGREDO * 10}"'),
    "nome com controle": VALIDO.replace('"Corte"', f'"{SEGREDO}\\u0007"'),
    "dia desconhecido": VALIDO.replace('"Sábado"', f'"{SEGREDO}"'),
    "dia repetido": VALIDO.replace('"Sábado"', '"terca"'),
    "sem dias": VALIDO.replace('["terça", "Sábado"]', "[]"),
    "hora inválida": VALIDO.replace('"12:00"', f'"{SEGREDO}"'),
    "fecha antes de abrir": VALIDO.replace('"12:00"', '"08:00"'),
    "intervalo zero": VALIDO.replace("intervalo_minutos = 30", "intervalo_minutos = 0"),
    "campo a mais": VALIDO + f'{SEGREDO} = "{SEGREDO}"\n',
    "serviço repetido": VALIDO
    + "[[servicos]]"
    + VALIDO.split("[[servicos]]")[1].replace("Corte", "CÓRTE"),
    "sem funcionamento": "[[servicos]]" + VALIDO.split("[[servicos]]")[1],
}


@pytest.mark.parametrize("conteudo", INVALIDOS.values(), ids=INVALIDOS.keys())
def test_catalogo_invalido_nao_sobe_e_a_mensagem_nao_repete_o_conteudo(tmp_path, conteudo):
    with pytest.raises(ErroDeCatalogo) as erro:
        ler_catalogo(_escrever(tmp_path, conteudo))

    mensagem = str(erro.value)
    assert mensagem.startswith("SERVICOS_ARQUIVO:")
    assert SEGREDO not in mensagem and "segredo" not in mensagem
    # Nem o erro original (que pode citar o conteúdo) aparece no traceback de quem sobe.
    assert erro.value.__cause__ is None
    assert erro.value.__context__ is None or erro.value.__suppress_context__


def test_arquivo_grande_demais_ou_fora_do_utf8_nao_sobe(tmp_path):
    with pytest.raises(ErroDeCatalogo, match="passa de 64 KB"):
        ler_catalogo(_escrever(tmp_path, VALIDO + "#" * 70_000))
    with pytest.raises(ErroDeCatalogo, match="UTF-8"):
        ler_catalogo(_escrever(tmp_path, VALIDO.encode("latin-1")))
