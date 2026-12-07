import hashlib
import hmac
import json

import httpx
import pytest
from agent.canal import (
    CanalWhatsApp,
    ErroDeCanal,
    Recebida,
    assinatura_confere,
    ler_notificacao,
)

NUMERO_ID = "106540352242922"


def notificacao(*mensagens, numero_id=NUMERO_ID):
    """O corpo que a Meta envia ao webhook, no formato da Cloud API."""
    valor = {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "5511988887777", "phone_number_id": numero_id},
        "messages": list(mensagens),
    }
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "1", "changes": [{"field": "messages", "value": valor}]}],
    }


def texto(corpo, id="wamid.1", telefone="5511999990001"):
    return {"from": telefone, "id": id, "timestamp": "1", "type": "text", "text": {"body": corpo}}


def assinar(segredo: str, corpo: bytes) -> str:
    return "sha256=" + hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()


def test_assinatura_so_confere_com_o_segredo_e_o_corpo_certos():
    corpo = b'{"entry": []}'

    assert assinatura_confere("segredo", corpo, assinar("segredo", corpo)) is True
    assert assinatura_confere("segredo", corpo, assinar("outro", corpo)) is False
    assert assinatura_confere("segredo", corpo + b" ", assinar("segredo", corpo)) is False


@pytest.mark.parametrize("assinatura", [None, "", "sha256=", "sha1=abc", "abc", "sha256=çã"])
def test_assinatura_ausente_ou_malformada_e_recusada(assinatura):
    assert assinatura_confere("segredo", b"{}", assinatura) is False


def test_le_texto_e_marca_o_que_nao_e_texto():
    audio = {"from": "5511999990002", "id": "wamid.2", "type": "audio", "audio": {"id": "9"}}

    recebidas = ler_notificacao(notificacao(texto("Que horas abrem?"), audio), NUMERO_ID)

    assert recebidas == [
        Recebida("wamid.1", "5511999990001", "Que horas abrem?"),
        Recebida("wamid.2", "5511999990002", None),
    ]


def test_ignora_outro_numero_e_avisos_de_entrega():
    de_outro_numero = notificacao(texto("oi"), numero_id="999")
    so_status = notificacao()
    so_status["entry"][0]["changes"][0]["value"]["statuses"] = [{"id": "wamid.1"}]

    assert ler_notificacao(de_outro_numero, NUMERO_ID) == []
    assert ler_notificacao(so_status, NUMERO_ID) == []


@pytest.mark.parametrize(
    "dados",
    [
        None,
        [],
        "texto",
        {"entry": "x"},
        {"entry": [None, {"changes": [None, {"value": 1}]}]},
        notificacao(None, "x", {}, {"from": "abc", "id": "1", "type": "text"}),
        notificacao({"from": "5511999990001", "id": "", "type": "text"}),
        notificacao({"from": "1" * 21, "id": "wamid.1", "type": "text"}),
    ],
)
def test_corpo_fora_do_formato_e_ignorado_sem_erro(dados):
    assert ler_notificacao(dados, NUMERO_ID) == []


def _canal(responder) -> CanalWhatsApp:
    cliente = httpx.AsyncClient(
        transport=httpx.MockTransport(responder), base_url="https://graph.facebook.com/v23.0"
    )
    return CanalWhatsApp(NUMERO_ID, "token-de-teste", cliente)


@pytest.mark.anyio
async def test_envia_no_formato_da_cloud_api_com_a_credencial_no_cabecalho():
    pedidos = []

    def responder(pedido: httpx.Request) -> httpx.Response:
        pedidos.append(pedido)
        return httpx.Response(200, json={"messages": [{"id": "wamid.9"}]})

    await _canal(responder).enviar("5511999990001", "x" * 5000)

    [pedido] = pedidos
    corpo = json.loads(pedido.content)
    assert str(pedido.url) == f"https://graph.facebook.com/v23.0/{NUMERO_ID}/messages"
    assert pedido.headers["authorization"] == "Bearer token-de-teste"
    assert (corpo["to"], corpo["type"]) == ("5511999990001", "text")
    assert len(corpo["text"]["body"]) == 4096


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "codigo", "esperado"),
    [
        (400, 131047, "24 horas"),
        (401, 190, "WHATSAPP_TOKEN"),
        (429, 4, "Limite"),
        (500, None, "500"),
    ],
)
async def test_recusa_do_whatsapp_vira_mensagem_para_quem_administra(status, codigo, esperado):
    def responder(pedido: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": codigo, "message": "segredo"}})

    with pytest.raises(ErroDeCanal) as erro:
        await _canal(responder).enviar("5511999990001", "oi")

    assert esperado in str(erro.value)
    assert "segredo" not in str(erro.value)


@pytest.mark.anyio
async def test_falha_de_rede_nao_vaza_telefone_nem_credencial(caplog):
    def responder(pedido: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sem rede", request=pedido)

    with pytest.raises(ErroDeCanal):
        await _canal(responder).enviar("5511999990001", "texto do cliente")

    assert "5511999990001" not in caplog.text
    assert "token-de-teste" not in caplog.text
    assert "texto do cliente" not in caplog.text
