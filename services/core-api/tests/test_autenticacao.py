"""Quem pode chamar o núcleo: sem token nada passa, e o token de busca só busca o público."""

import logging

import pytest
from core_api.autenticacao import Autenticacao, Tokens, tokens_do_ambiente
from core_api.config import montar_acervo
from core_api.main import criar_app
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

SIGILOSO = "## Margem de lucro da diretoria\n\nMargem de lucro secreta: 62%."
PERGUNTA = {"pergunta": "margem de lucro da diretoria"}

# Uma chamada de cada rota que existe hoje. Rota nova entra aqui.
ROTAS = [
    ("POST", "/documentos"),
    ("POST", "/documentos/arquivo?nome=a.pdf&visibilidade=publico"),
    ("GET", "/documentos"),
    ("GET", "/documentos/00000000-0000-0000-0000-000000000000"),
    ("PATCH", "/documentos/00000000-0000-0000-0000-000000000000"),
    ("DELETE", "/documentos/00000000-0000-0000-0000-000000000000"),
    ("GET", "/busca?pergunta=oi"),
    ("POST", "/avaliacao/execucoes"),
    ("GET", "/avaliacao"),
    ("GET", "/docs"),
    ("GET", "/openapi.json"),
    ("GET", "/rota-que-nao-existe"),
]


@pytest.fixture
def app():
    return criar_app(montar_acervo({}))


@pytest.fixture
def anonimo(app):
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def admin(app, como_admin):
    return TestClient(app, base_url="http://localhost", headers=como_admin)


@pytest.fixture
def busca(app, como_busca):
    return TestClient(app, base_url="http://localhost", headers=como_busca)


@pytest.mark.parametrize(("metodo", "caminho"), ROTAS)
def test_sem_token_nenhuma_rota_responde(anonimo, metodo, caminho):
    resposta = anonimo.request(metodo, caminho)

    assert resposta.status_code == 401
    assert resposta.headers["www-authenticate"] == "Bearer"
    assert resposta.json() == {"detail": "Token ausente ou inválido."}


def test_health_continua_aberto(anonimo):
    assert anonimo.get("/health").status_code == 200


@pytest.mark.parametrize(
    "cabecalho",
    [
        "Bearer token-errado-token-errado-token-errado",
        "Bearer ",
        "Bearer",
        "Basic YWRtaW46YWRtaW4=",
        "bearer não-é-ascii-ção",
        "",
    ],
)
def test_token_errado_ou_mal_formado_e_recusado(anonimo, cabecalho):
    # Em bytes: é assim que um cabeçalho com acento chega pela rede.
    resposta = anonimo.get("/documentos", headers={"Authorization": cabecalho.encode()})

    assert resposta.status_code == 401


def test_token_quase_certo_e_recusado(anonimo, tokens_de_teste):
    quase = tokens_de_teste["admin"][:-1]

    for token in (quase, tokens_de_teste["admin"] + "x", f" {tokens_de_teste['admin']}"):
        resposta = anonimo.get("/documentos", headers={"Authorization": f"Bearer {token}"})
        assert resposta.status_code == 401


def test_esquema_bearer_aceita_maiuscula_e_minuscula(anonimo, tokens_de_teste):
    cabecalho = {"Authorization": f"bearer {tokens_de_teste['admin']}"}

    assert anonimo.get("/documentos", headers=cabecalho).status_code == 200


def test_token_de_admin_faz_tudo_inclusive_buscar_no_interno(admin):
    novo = {"nome": "margens.md", "conteudo": SIGILOSO, "visibilidade": "interno"}
    assert admin.post("/documentos", json=novo).status_code == 201

    interna = admin.get("/busca", params=PERGUNTA | {"visibilidade": "interno"})

    assert interna.status_code == 200
    assert "62%" in interna.json()["resultados"][0]["trecho"]
    assert admin.get("/documentos").status_code == 200


def test_token_de_busca_so_busca_no_publico(admin, busca):
    interno = {"nome": "margens.md", "conteudo": SIGILOSO, "visibilidade": "interno"}
    publico = {"nome": "faq.md", "conteudo": "## Horário\n\nÀs 9h.", "visibilidade": "publico"}
    admin.post("/documentos", json=interno)
    admin.post("/documentos", json=publico)

    sem_parametro = busca.get("/busca", params={"pergunta": "horário"})
    publica = busca.get("/busca", params={"pergunta": "horário", "visibilidade": "publico"})

    assert sem_parametro.status_code == 200 and publica.status_code == 200
    assert [r["documento"] for r in publica.json()["resultados"]] == ["faq.md"]


@pytest.mark.parametrize(
    "consulta",
    [
        "pergunta=margem&visibilidade=interno",
        # Parâmetro repetido: o FastAPI fica com o último, então qualquer `interno` reprova.
        "pergunta=margem&visibilidade=publico&visibilidade=interno",
        "pergunta=margem&visibilidade=interno&visibilidade=publico",
        "pergunta=margem&visibilidade=INTERNO",
        "pergunta=margem&visibilidade=",
    ],
)
def test_token_de_busca_nao_le_conteudo_interno(admin, busca, consulta):
    admin.post(
        "/documentos", json={"nome": "margens.md", "conteudo": SIGILOSO, "visibilidade": "interno"}
    )

    resposta = busca.get(f"/busca?{consulta}")

    assert resposta.status_code == 403
    assert "62%" not in resposta.text


@pytest.mark.parametrize(("metodo", "caminho"), [rota for rota in ROTAS if "/busca" not in rota[1]])
def test_token_de_busca_nao_alcanca_as_rotas_de_administracao(busca, metodo, caminho):
    assert busca.request(metodo, caminho).status_code == 403


@pytest.mark.parametrize(("metodo", "caminho"), [("POST", "/busca"), ("GET", "/busca/")])
def test_token_de_busca_so_vale_para_get_em_busca(busca, metodo, caminho):
    assert busca.request(metodo, caminho, params={"pergunta": "oi"}).status_code == 403


def test_recusa_nao_guarda_nada(anonimo, admin):
    novo = {"nome": "invasor.md", "conteudo": "## Oi\n\nTexto.", "visibilidade": "publico"}
    arquivo = {"nome": "invasor.pdf", "visibilidade": "publico"}

    assert anonimo.post("/documentos", json=novo).status_code == 401
    assert (
        anonimo.post("/documentos/arquivo", params=arquivo, content=b"%PDF-1.7").status_code == 401
    )
    assert admin.get("/documentos").json() == {"documentos": []}


def test_log_da_recusa_nao_traz_token_nem_pergunta(anonimo, caplog):
    caplog.set_level(logging.WARNING, logger="core_api")
    enviado = "token-do-invasor-token-do-invasor-1234"

    anonimo.get(
        "/busca",
        params={"pergunta": "meu cpf é 123.456.789-00"},
        headers={"Authorization": f"Bearer {enviado}"},
    )

    assert "Recusado sem token válido" in caplog.text
    assert enviado not in caplog.text
    assert "cpf" not in caplog.text


def test_caminho_com_quebra_de_linha_nao_forja_entrada_no_log(anonimo, caplog):
    caplog.set_level(logging.WARNING, logger="core_api")

    anonimo.get("/documentos/x%0AERROR%20entrada%20forjada")

    [registro] = caplog.records
    assert "\n" not in registro.getMessage()


@pytest.mark.parametrize(
    ("admin_", "busca_"),
    [
        ("", ""),
        ("a" * 31, "b" * 32),  # curto demais
        ("a" * 32, ""),
        ("a" * 32, "a" * 32),  # iguais: o MCP teria acesso de administração
        ("a" * 31 + " ", "b" * 32),
        ("ç" * 32, "b" * 32),
        ("a" * 31 + "\n", "b" * 32),
    ],
)
def test_configuracao_invalida_impede_o_inicio(admin_, busca_):
    ambiente = {"CORE_API_TOKEN_ADMIN": admin_, "CORE_API_TOKEN_BUSCA": busca_}

    with pytest.raises(RuntimeError) as erro:
        tokens_do_ambiente(ambiente)

    # A mensagem diz qual variável arrumar, sem repetir o valor.
    assert "CORE_API_TOKEN" in str(erro.value)
    assert (admin_ or "a" * 32) not in str(erro.value)


def test_app_nao_e_criada_sem_tokens_no_ambiente(monkeypatch):
    monkeypatch.delenv("CORE_API_TOKEN_ADMIN")

    with pytest.raises(RuntimeError, match="CORE_API_TOKEN_ADMIN"):
        criar_app(montar_acervo({}))


def test_tokens_nao_aparecem_ao_imprimir_o_objeto():
    tokens = Tokens(admin="a" * 32, busca="b" * 32)

    assert "aaaa" not in repr(tokens) and "bbbb" not in repr(tokens)


@pytest.mark.parametrize("host", ["localhost/health#", "localhost/health?", "localhost/busca?"])
def test_cabecalho_host_forjado_nao_muda_o_caminho_conferido(host, tokens_de_teste, como_busca):
    """Sem a conferência de Host na frente: a autenticação tem que se sustentar sozinha."""

    def sigiloso(_):
        return PlainTextResponse("margem secreta: 62%")

    rotas = [Route("/documentos", sigiloso), Route("/health", lambda _: PlainTextResponse("ok"))]
    tokens = Tokens(admin=tokens_de_teste["admin"], busca=tokens_de_teste["busca"])
    api = TestClient(Autenticacao(Starlette(routes=rotas), tokens))

    assert api.get("/documentos", headers={"Host": host}).status_code == 401
    assert api.get("/documentos", headers={"Host": host} | como_busca).status_code == 403
    assert api.get("/health", headers={"Host": host}).status_code == 200
