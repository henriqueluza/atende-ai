import pytest
from agent.atendimento import Regras
from agent.cli import ErroDeUso
from agent.config import ler_regras, ler_whatsapp

META = {
    "WHATSAPP_PROVIDER": "meta",
    "WHATSAPP_NUMERO_ID": "106540352242922",
    "WHATSAPP_TOKEN": "token-de-teste",
    "WHATSAPP_APP_SECRET": "segredo-de-teste",
    "WHATSAPP_VERIFY_TOKEN": "verificacao-de-teste",
}


def test_sem_configuracao_o_canal_e_o_falso():
    assert ler_whatsapp({}) is None
    assert ler_whatsapp({"WHATSAPP_PROVIDER": "fake"}) is None


def test_meta_completo_usa_a_versao_padrao_da_api():
    whatsapp = ler_whatsapp(META)

    assert (whatsapp.numero_id, whatsapp.versao) == ("106540352242922", "v23.0")


@pytest.mark.parametrize(
    ("mudanca", "mensagem"),
    [
        ({"WHATSAPP_PROVIDER": "twilio"}, "desconhecido"),
        ({"WHATSAPP_TOKEN": ""}, "WHATSAPP_TOKEN"),
        ({"WHATSAPP_APP_SECRET": ""}, "WHATSAPP_APP_SECRET"),
        ({"WHATSAPP_NUMERO_ID": "../outro"}, "só dígitos"),
        ({"WHATSAPP_API_VERSAO": "v23.0/../x"}, "formato"),
        ({"WHATSAPP_VERIFY_TOKEN": "curto"}, "16 caracteres"),
    ],
)
def test_configuracao_invalida_impede_o_inicio_e_diz_o_que_corrigir(mudanca, mensagem):
    with pytest.raises(ErroDeUso, match=mensagem):
        ler_whatsapp({**META, **mudanca})


def test_erro_de_configuracao_nao_mostra_o_valor_das_credenciais():
    with pytest.raises(ErroDeUso) as erro:
        ler_whatsapp({**META, "WHATSAPP_NUMERO_ID": "abc"})

    assert "token-de-teste" not in str(erro.value) and "segredo-de-teste" not in str(erro.value)


def test_regras_tem_padroes_e_limpam_o_nome_do_negocio():
    assert ler_regras({}) == Regras()

    regras = ler_regras({"NEGOCIO_NOME": " Salão\x1b[31m Bela ", "RETENCAO_DIAS": "90"})

    assert (regras.negocio, regras.retencao_dias) == ("Salão[31m Bela", 90)


@pytest.mark.parametrize(
    "ambiente",
    [
        {"RETENCAO_DIAS": "0"},
        {"RETENCAO_DIAS": "abc"},
        {"TRANSFERIR_APOS": "99"},
        {"SCORE_MINIMO": "x"},
    ],
)
def test_regra_fora_do_intervalo_e_recusada(ambiente):
    with pytest.raises(ErroDeUso):
        ler_regras(ambiente)
