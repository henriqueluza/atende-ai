"""Arquivos do cliente: leitura do webhook, nome saneado, tipo pelo conteúdo e o download da Meta.

O download é o ponto delicado: o endereço vem de uma resposta externa e o pedido leva o token
do WhatsApp. Os testes conferem que endereço fora da lista é recusado sem nenhum pedido.
"""

import logging
import secrets

import httpx
import pytest
from agent.arquivos import (
    MB,
    ArquivoRecusado,
    Midia,
    Motivo,
    baixar_da_meta,
    conferir_conteudo,
    endereco_permitido,
    nome_seguro,
    tipo_pelo_conteudo,
)
from agent.canal import CanalFalso, CanalWhatsApp, Recebida, ler_notificacao

from .test_canal import NUMERO_ID, notificacao

PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
JPG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(64)
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(64)
HTML = b"<html><script>alert(1)</script></html>"

MIDIA_ID = "1003383421387256"
DOWNLOAD = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1003383421387256"
GRAPH = "https://graph.facebook.com/v23.0"


def documento(nome="exame.pdf", tipo="application/pdf", id="wamid.d", legenda=None):
    dados = {"id": MIDIA_ID, "mime_type": tipo, "sha256": "x", "filename": nome}
    if legenda:
        dados["caption"] = legenda
    return {"from": "5511999990001", "id": id, "type": "document", "document": dados}


def imagem(tipo="image/jpeg", id="wamid.i"):
    dados = {"id": MIDIA_ID, "mime_type": tipo, "sha256": "x", "caption": "  minha foto  "}
    return {"from": "5511999990001", "id": id, "type": "image", "image": dados}


# --- Leitura do webhook ---


def test_documento_e_imagem_viram_midia_e_o_resto_continua_sem_texto():
    audio = {"from": "5511999990001", "id": "wamid.a", "type": "audio", "audio": {"id": "9"}}
    figurinha = {"from": "5511999990001", "id": "wamid.f", "type": "sticker", "sticker": {}}

    doc, img, aud, fig = ler_notificacao(
        notificacao(documento(), imagem(tipo="image/png; x=1"), audio, figurinha), NUMERO_ID
    )

    assert doc == Recebida(
        "wamid.d", "5511999990001", None, Midia(MIDIA_ID, "application/pdf", "exame.pdf", None)
    )
    assert img.midia == Midia(MIDIA_ID, "image/png", None, "minha foto")
    assert (aud.midia, fig.midia) == (None, None)


@pytest.mark.parametrize(
    "dados",
    [None, "x", {}, {"id": "", "mime_type": "application/pdf"}, {"id": "1", "mime_type": 3}],
)
def test_midia_fora_do_formato_e_tratada_como_mensagem_sem_texto(dados):
    mensagem = {"from": "5511999990001", "id": "wamid.d", "type": "document", "document": dados}

    [recebida] = ler_notificacao(notificacao(mensagem), NUMERO_ID)

    assert (recebida.texto, recebida.midia) == (None, None)


# --- Nome e tipo ---


@pytest.mark.parametrize(
    ("nome", "tipo", "esperado"),
    [
        ("Exame de sangue.pdf", "application/pdf", "Exame de sangue.pdf"),
        ("Receita médica.PDF", "application/pdf", "Receita medica.pdf"),
        ("../../etc/passwd", "application/pdf", "passwd.pdf"),
        ("..\\..\\windows\\win.ini", "application/pdf", "win.pdf"),
        ('a"; filename="x.html', "application/pdf", "a_filename_x.pdf"),
        ("linha\r\nSet-Cookie: x=1.png", "image/png", "linha_Set-Cookie_x_1.png"),
        ("foto.php.jpg", "image/jpeg", "foto.php.jpg"),
        ("pagina.html", "application/pdf", "pagina.pdf"),
        ("...", "image/jpeg", "imagem.jpg"),
        (None, "application/pdf", "documento.pdf"),
        ("x" * 500 + ".pdf", "application/pdf", "x" * 80 + ".pdf"),
    ],
)
def test_nome_seguro_nao_deixa_caminho_aspas_nem_quebra_de_linha(nome, tipo, esperado):
    saneado = nome_seguro(nome, tipo)

    assert saneado == esperado
    assert not set(saneado) & set("/\\\"'\r\n;")


def test_tipo_e_conferido_pelos_primeiros_bytes():
    assert [tipo_pelo_conteudo(c) for c in (PDF, JPG, PNG, HTML, b"")] == [
        "application/pdf",
        "image/jpeg",
        "image/png",
        None,
        None,
    ]


@pytest.mark.parametrize(
    ("conteudo", "declarado"),
    [(HTML, "application/pdf"), (PNG, "image/jpeg"), (PDF, "image/png"), (b"", "image/png")],
)
def test_conteudo_que_nao_bate_com_o_tipo_declarado_e_recusado(conteudo, declarado):
    with pytest.raises(ArquivoRecusado) as recusa:
        conferir_conteudo(conteudo, declarado, MB)

    assert recusa.value.motivo == Motivo.TIPO


# --- Canal falso ---


@pytest.mark.anyio
async def test_canal_falso_devolve_o_conteudo_e_aplica_o_limite():
    canal = CanalFalso()
    canal.midias["1"] = PDF

    assert await canal.baixar(Midia("1", "application/pdf", None, None), MB) == PDF
    with pytest.raises(ArquivoRecusado) as grande:
        await canal.baixar(Midia("1", "application/pdf", None, None), 10)
    with pytest.raises(ArquivoRecusado) as sumiu:
        await canal.baixar(Midia("2", "application/pdf", None, None), MB)

    assert (grande.value.motivo, sumiu.value.motivo) == (Motivo.TAMANHO, Motivo.FALHA)


# --- Download pela API da Meta ---


class Meta:
    """A Graph API e o servidor de arquivos, de mentira. Anota cada pedido que chega."""

    def __init__(self, url=DOWNLOAD, conteudo=PDF, tamanho=None, extra=None) -> None:
        self.token = secrets.token_urlsafe(16)
        self.url = url
        self.conteudo = conteudo
        self.tamanho = len(conteudo) if tamanho is None else tamanho
        self.extra = extra or {}  # respostas especiais por endereço: {url: httpx.Response}
        self.pedidos: list[httpx.Request] = []

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        self.pedidos.append(pedido)
        if str(pedido.url) in self.extra:
            return self.extra[str(pedido.url)]
        if pedido.url.host == "graph.facebook.com":
            return httpx.Response(
                200,
                json={
                    "messaging_product": "whatsapp",
                    "url": self.url,
                    "mime_type": "application/pdf",
                    "sha256": "x",
                    "file_size": str(self.tamanho),
                    "id": MIDIA_ID,
                },
            )
        return httpx.Response(200, content=self.conteudo)

    @property
    def hosts(self) -> list[str]:
        return [pedido.url.host for pedido in self.pedidos]

    async def baixar(self, maximo=MB, midia_id=MIDIA_ID) -> bytes:
        cliente = httpx.AsyncClient(transport=httpx.MockTransport(self), base_url=GRAPH)
        return await baixar_da_meta(cliente, self.token, NUMERO_ID, midia_id, maximo)


@pytest.mark.anyio
async def test_baixa_em_duas_etapas_com_o_token_so_nos_dominios_da_meta():
    meta = Meta()

    assert await meta.baixar() == PDF

    consulta, download = meta.pedidos
    assert str(consulta.url) == f"{GRAPH}/{MIDIA_ID}?phone_number_id={NUMERO_ID}"
    assert str(download.url) == DOWNLOAD
    for pedido in meta.pedidos:
        assert pedido.headers["authorization"] == f"Bearer {meta.token}"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "url",
    [
        "http://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1",
        "https://usuario:senha@lookaside.fbsbx.com/attachments/?mid=1",
        "https://lookaside.fbsbx.com@atacante.example/attachments",
        "https://lookaside.fbsbx.com.atacante.example/attachments",
        "https://atacante.example/?lookaside.fbsbx.com",
        "https://atacante.example#@lookaside.fbsbx.com/",
        "https://lookaside.fbsbx.com:8443/attachments",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/admin",
        "https://10.0.0.5/",
        "https://[::1]/",
        "https://localhost/",
        "https://db:5432/",
        "file:///etc/passwd",
        "https://lookaside.fbsbx.com\\@atacante.example/",
        "https://lookaside.fbsbx.com/\r\nHost: atacante.example",
        "https://xn--lookaside-.fbsbx.com/",
        "",
        None,
        123,
    ],
)
async def test_endereco_fora_dos_dominios_da_meta_e_recusado_sem_pedido(url):
    meta = Meta(url=url)

    with pytest.raises(ArquivoRecusado) as recusa:
        await meta.baixar()

    assert recusa.value.motivo == Motivo.FALHA
    assert meta.hosts == ["graph.facebook.com"]  # só a consulta; o endereço não foi pedido
    assert endereco_permitido(url) is None


@pytest.mark.anyio
async def test_redirecionamento_para_fora_e_recusado_sem_levar_o_token():
    fora = "https://atacante.example/roubar"
    meta = Meta(extra={DOWNLOAD: httpx.Response(302, headers={"location": fora})})

    with pytest.raises(ArquivoRecusado):
        await meta.baixar()

    assert meta.hosts == ["graph.facebook.com", "lookaside.fbsbx.com"]


@pytest.mark.anyio
async def test_redirecionamento_dentro_dos_dominios_da_meta_e_seguido_com_limite():
    outro = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=2"
    meta = Meta(extra={DOWNLOAD: httpx.Response(302, headers={"location": outro})})

    assert await meta.baixar() == PDF

    em_circulo = Meta(extra={DOWNLOAD: httpx.Response(302, headers={"location": DOWNLOAD})})
    with pytest.raises(ArquivoRecusado):
        await em_circulo.baixar()
    assert len(em_circulo.pedidos) == 5  # a consulta, o download e três redirecionamentos


@pytest.mark.anyio
async def test_tamanho_declarado_acima_do_limite_nem_e_baixado():
    meta = Meta(tamanho=11 * MB)

    with pytest.raises(ArquivoRecusado) as recusa:
        await meta.baixar(maximo=10 * MB)

    assert recusa.value.motivo == Motivo.TAMANHO
    assert meta.hosts == ["graph.facebook.com"]


@pytest.mark.anyio
async def test_tamanho_declarado_mentiroso_e_cortado_durante_o_download():
    lidos = []

    async def pedacos():
        for _ in range(100):
            lidos.append(1)
            yield b"%PDF-" + bytes(1019)

    grande = httpx.Response(200, content=pedacos())
    meta = Meta(tamanho=10, extra={DOWNLOAD: grande})

    with pytest.raises(ArquivoRecusado) as recusa:
        await meta.baixar(maximo=4096)

    assert recusa.value.motivo == Motivo.TAMANHO
    assert len(lidos) < 10  # parou logo depois de passar do limite, sem ler o resto


@pytest.mark.anyio
async def test_content_length_acima_do_limite_e_recusado_antes_de_ler():
    async def corpo_que_nao_pode_ser_lido():
        raise AssertionError("o corpo não deveria ser lido")
        yield b""  # pragma: no cover (faz desta função um gerador)

    grande = httpx.Response(
        200, headers={"content-length": "5000"}, content=corpo_que_nao_pode_ser_lido()
    )
    meta = Meta(tamanho=10, extra={DOWNLOAD: grande})

    with pytest.raises(ArquivoRecusado) as recusa:
        await meta.baixar(maximo=4096)

    assert recusa.value.motivo == Motivo.TAMANHO


@pytest.mark.anyio
@pytest.mark.parametrize(
    "resposta",
    [
        httpx.Response(404),
        httpx.Response(401, json={"error": {"code": 190}}),
        httpx.Response(200, content=b"nao e json"),
        httpx.Response(200, json=[1, 2]),
    ],
)
async def test_falha_na_consulta_vira_recusa(resposta):
    meta = Meta(extra={f"{GRAPH}/{MIDIA_ID}?phone_number_id={NUMERO_ID}": resposta})

    with pytest.raises(ArquivoRecusado) as recusa:
        await meta.baixar()

    assert recusa.value.motivo == Motivo.FALHA
    assert meta.hosts == ["graph.facebook.com"]


@pytest.mark.anyio
async def test_falha_de_rede_no_download_vira_recusa_sem_vazar_nada(caplog):
    meta = Meta()

    def sem_rede(pedido):
        meta.pedidos.append(pedido)
        if pedido.url.host == "graph.facebook.com":
            return Meta.__call__(meta, pedido)
        raise httpx.ConnectError("sem rede", request=pedido)

    cliente = httpx.AsyncClient(transport=httpx.MockTransport(sem_rede), base_url=GRAPH)
    with pytest.raises(ArquivoRecusado) as recusa:
        await baixar_da_meta(cliente, meta.token, NUMERO_ID, MIDIA_ID, MB)

    assert recusa.value.motivo == Motivo.FALHA
    assert meta.token not in caplog.text and "fbsbx" not in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize("midia_id", ["../me", "1/../../x", "1?x=1", "", "abc"])
async def test_id_de_midia_fora_do_formato_nao_vira_pedido(midia_id):
    meta = Meta()

    with pytest.raises(ArquivoRecusado):
        await meta.baixar(midia_id=midia_id)

    assert meta.pedidos == []


@pytest.mark.anyio
async def test_canal_do_whatsapp_baixa_pela_meta():
    meta = Meta()
    cliente = httpx.AsyncClient(transport=httpx.MockTransport(meta), base_url=GRAPH)
    canal = CanalWhatsApp(NUMERO_ID, meta.token, cliente)

    assert await canal.baixar(Midia(MIDIA_ID, "application/pdf", None, None), MB) == PDF


@pytest.mark.anyio
async def test_endereco_de_download_nao_vai_ao_log_mesmo_com_info_ligado(caplog):
    caplog.set_level(logging.INFO)
    meta = Meta()

    assert await meta.baixar() == PDF

    assert "mid=" not in caplog.text and "lookaside" not in caplog.text
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING


@pytest.mark.parametrize(
    "nome", ["x" * 79 + ".resto.pdf", "x" * 79 + " resto.pdf", "x" * 79 + "_resto.pdf"]
)
def test_nome_cortado_nao_termina_em_ponto_espaco_ou_sublinhado(nome):
    saneado = nome_seguro(nome, "application/pdf")

    assert saneado == "x" * 79 + ".pdf"
    assert nome_seguro(saneado, "application/pdf") == saneado  # sanear de novo não muda
