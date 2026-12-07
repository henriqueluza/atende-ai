"""A pergunta do cliente vai na URL da busca e não pode ficar no log de acesso."""

import logging

import pytest
from core_api import log_de_acesso
from core_api.config import montar_acervo
from core_api.main import criar_app
from uvicorn.logging import AccessFormatter

# Exatamente como o uvicorn registra uma chamada.
FORMATO = '%s - "%s %s HTTP/%s" %d'
BUSCA = "/busca?pergunta=meu+cpf+%C3%A9+123.456.789-00&k=3"


@pytest.fixture
def acesso():
    criar_app(montar_acervo({}))  # é a aplicação que instala o filtro
    return logging.getLogger(log_de_acesso.REGISTRADOR)


def test_linha_de_acesso_fica_sem_a_pergunta(acesso, caplog):
    with caplog.at_level(logging.INFO, logger=log_de_acesso.REGISTRADOR):
        acesso.info(FORMATO, "172.18.0.1:63814", "GET", BUSCA, "1.1", 200)

    [registro] = caplog.records
    assert registro.getMessage() == '172.18.0.1:63814 - "GET /busca HTTP/1.1" 200'
    assert "cpf" not in caplog.text and "123.456" not in caplog.text


def test_o_formatador_do_servidor_continua_funcionando(acesso, caplog):
    with caplog.at_level(logging.INFO, logger=log_de_acesso.REGISTRADOR):
        acesso.info(FORMATO, "172.18.0.1:63814", "GET", BUSCA, "1.1", 200)

    formatador = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s')
    linha = formatador.format(caplog.records[0])

    assert "GET /busca HTTP/1.1" in linha and "cpf" not in linha


def test_chamada_sem_query_passa_igual(acesso, caplog):
    with caplog.at_level(logging.INFO, logger=log_de_acesso.REGISTRADOR):
        acesso.info(FORMATO, "127.0.0.1:1", "GET", "/documentos", "1.1", 200)

    assert caplog.records[0].getMessage() == '127.0.0.1:1 - "GET /documentos HTTP/1.1" 200'


def test_formato_desconhecido_tambem_perde_a_pergunta(acesso, caplog):
    with caplog.at_level(logging.INFO, logger=log_de_acesso.REGISTRADOR):
        acesso.info("pedido %s respondeu %d", f"GET {BUSCA}", 200)
        acesso.info(f'"GET {BUSCA} HTTP/1.1" sem argumentos')

    primeira, segunda = (registro.getMessage() for registro in caplog.records)
    assert primeira == "pedido GET /busca respondeu 200"
    assert segunda == '"GET /busca HTTP/1.1" sem argumentos'


def test_criar_a_aplicacao_varias_vezes_instala_um_filtro_so(acesso):
    criar_app(montar_acervo({}))
    criar_app(montar_acervo({}))

    filtros = [f for f in acesso.filters if isinstance(f, log_de_acesso.SemQuery)]
    assert len(filtros) == 1
