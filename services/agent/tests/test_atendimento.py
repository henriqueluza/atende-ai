from datetime import UTC, datetime, timedelta

import pytest
from agent.atendente import ErroDeBusca
from agent.atendimento import (
    DADOS_APAGADOS,
    DE_NADA,
    MUITO_LONGA,
    NAO_SEI,
    NAO_SEI_TRANSFERIDA,
    OLA,
    PROBLEMA,
    SO_TEXTO,
    TRANSFERIDA,
    Atendimento,
    ConversaNaoEncontrada,
    Regras,
    aviso_de_privacidade,
    sem_citacoes,
)
from agent.canal import CanalFalso, ErroDeCanal, Recebida
from agent.conversas import Autor, Situacao
from agent.llm import Fala, Fonte, LLMFalso

pytestmark = pytest.mark.anyio

TELEFONE = "5511999990001"
HORARIO = Fonte("## Horário\n\nAbrimos das 9h às 19h.", "faq.md", 0.6)
REGRAS = Regras(negocio="Salão Bela", limite_por_minuto=50)


class Relogio:
    def __init__(self) -> None:
        self.agora = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.agora += timedelta(seconds=1)  # cada mensagem ganha um horário diferente
        return self.agora

    def avancar(self, **quanto) -> None:
        self.agora += timedelta(**quanto)


class Cenario:
    """Um atendimento montado com peças falsas, e atalhos para o que os testes conferem."""

    def __init__(self, conversas, regras=REGRAS, llm=None) -> None:
        self.conversas = conversas
        self.canal = CanalFalso()
        self.relogio = Relogio()
        self.perguntas: list[str] = []
        self.acervo = {"abrem": [HORARIO], "sabado": [HORARIO]}
        self.atendimento = Atendimento(
            conversas, self.canal, self._buscar, llm or LLMFalso(), regras, self.relogio
        )
        self._numero = 0

    async def _buscar(self, pergunta: str, k: int) -> list[Fonte]:
        self.perguntas.append(pergunta)
        return next((f for palavra, f in self.acervo.items() if palavra in pergunta.lower()), [])

    async def cliente(self, texto: str | None, id: str | None = None) -> list[str]:
        """Entrega uma mensagem do cliente e devolve o que foi enviado em resposta."""
        self._numero += 1
        self.canal.enviadas.clear()
        await self.atendimento.receber(Recebida(id or f"wamid.{self._numero}", TELEFONE, texto))
        return [texto for _, texto in self.canal.enviadas]

    @property
    def conversa(self):
        [resumo] = self.conversas.listar()
        return resumo.conversa

    def guardadas(self) -> list[tuple[Autor, str]]:
        return [(m.autor, m.texto) for m in self.conversas.mensagens(self.conversa.id)]


@pytest.fixture
def cenario(conversas) -> Cenario:
    return Cenario(conversas)


async def test_primeira_mensagem_recebe_o_aviso_de_privacidade_e_depois_a_resposta(cenario):
    enviadas = await cenario.cliente("Que horas abrem?")

    aviso = aviso_de_privacidade(REGRAS)
    assert enviadas == [aviso, "Abrimos das 9h às 19h."]
    assert "Salão Bela" in aviso and "30 dias" in aviso and "apagar meus dados" in aviso
    assert cenario.guardadas() == [
        (Autor.CLIENTE, "Que horas abrem?"),
        (Autor.SISTEMA, aviso),
        (Autor.AGENTE, "Abrimos das 9h às 19h."),
    ]
    # A fonte não vai ao cliente, mas fica guardada para quem administra conferir.
    assert cenario.conversas.mensagens(cenario.conversa.id)[-1].fontes == [HORARIO]


async def test_o_aviso_de_privacidade_vai_so_uma_vez(cenario):
    await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente("Que horas abrem mesmo?") == ["Abrimos das 9h às 19h."]


async def test_entrega_repetida_do_whatsapp_nao_gera_segunda_resposta(cenario):
    await cenario.cliente("Que horas abrem?", id="wamid.repetida")

    assert await cenario.cliente("Que horas abrem?", id="wamid.repetida") == []
    assert len(cenario.guardadas()) == 3


async def test_pergunta_de_continuacao_busca_junto_com_a_anterior_e_leva_a_conversa_ao_modelo(
    conversas,
):
    class ModeloQueAnota(LLMFalso):
        conversa: list[Fala] = []

        def responder(self, pergunta, fontes, conversa=()):
            ModeloQueAnota.conversa = list(conversa)
            return super().responder(pergunta, fontes)

    cenario = Cenario(conversas, llm=ModeloQueAnota())
    cenario.acervo = {"abrem": [HORARIO]}
    await cenario.cliente("Que horas abrem?")

    enviadas = await cenario.cliente("E no domingo?")

    assert enviadas == ["Abrimos das 9h às 19h."]
    assert cenario.perguntas[-2:] == ["E no domingo?", "Que horas abrem? E no domingo?"]
    # O aviso de privacidade (sistema) e a própria pergunta ficam fora das falas anteriores.
    assert ModeloQueAnota.conversa == [
        Fala("cliente", "Que horas abrem?"),
        Fala("atendente", "Abrimos das 9h às 19h."),
    ]


async def test_cumprimento_e_agradecimento_nao_vao_a_busca_nem_contam_como_falha(cenario):
    assert await cenario.cliente("Oi, bom dia!") == [aviso_de_privacidade(REGRAS)]
    assert await cenario.cliente("Olá!!") == [OLA]
    assert await cenario.cliente("Muito obrigada") == [DE_NADA]

    assert cenario.perguntas == []
    assert cenario.conversa.sem_resposta == 0


async def test_nao_saber_duas_vezes_seguidas_transfere_para_a_equipe(cenario):
    await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente("Vocês vendem carro?") == [NAO_SEI]
    assert cenario.conversa.situacao == Situacao.COM_AGENTE
    assert await cenario.cliente("E moto?") == [NAO_SEI_TRANSFERIDA]
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


async def test_uma_resposta_boa_zera_a_contagem_de_falhas(cenario):
    await cenario.cliente("Vocês vendem carro?")
    await cenario.cliente("Que horas abrem?")

    assert cenario.conversa.sem_resposta == 0
    assert (await cenario.cliente("Vendem barco?"))[-1] == NAO_SEI


@pytest.mark.parametrize(
    "pedido",
    ["atendente", "Quero falar com um HUMANO", "posso falar com alguém?", "Pessoa de verdade"],
)
async def test_pedir_uma_pessoa_transfere_na_hora(cenario, pedido):
    await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente(pedido) == [TRANSFERIDA]
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


async def test_com_a_equipe_o_virtual_fica_calado_mas_a_mensagem_e_guardada(cenario):
    await cenario.cliente("atendente")

    assert await cenario.cliente("Que horas abrem?") == []
    assert cenario.guardadas()[-1] == (Autor.CLIENTE, "Que horas abrem?")
    assert cenario.perguntas == []


async def test_equipe_responde_assume_a_conversa_e_depois_devolve(cenario):
    await cenario.cliente("atendente")
    id = cenario.conversa.id

    mensagem = await cenario.atendimento.responder_como_equipe(id, "Oi, aqui é a Ana.")

    assert (mensagem.autor, list(cenario.canal.enviadas)[-1]) == (
        Autor.HUMANO,
        (TELEFONE, "Oi, aqui é a Ana."),
    )
    assert cenario.conversa.situacao == Situacao.COM_HUMANO
    assert await cenario.cliente("Que horas abrem?") == []

    assert cenario.atendimento.devolver(id).conversa.situacao == Situacao.COM_AGENTE
    assert await cenario.cliente("Que horas abrem?") == ["Abrimos das 9h às 19h."]


async def test_conversa_com_a_equipe_parada_ha_um_dia_volta_ao_virtual(cenario):
    await cenario.cliente("atendente")
    cenario.relogio.avancar(hours=23)
    assert await cenario.cliente("Alguém?") == []

    cenario.relogio.avancar(hours=25)

    assert await cenario.cliente("Que horas abrem?") == ["Abrimos das 9h às 19h."]
    assert cenario.conversa.situacao == Situacao.COM_AGENTE


async def test_se_o_envio_da_equipe_falha_nada_e_guardado_e_a_situacao_nao_muda(cenario):
    await cenario.cliente("atendente")
    antes = cenario.guardadas()

    async def recusar(telefone, texto):
        raise ErroDeCanal("O WhatsApp recusou o envio (erro 500).")

    cenario.canal.enviar = recusar
    with pytest.raises(ErroDeCanal):
        await cenario.atendimento.responder_como_equipe(cenario.conversa.id, "Oi")

    assert cenario.guardadas() == antes
    assert cenario.conversa.situacao == Situacao.AGUARDANDO_HUMANO


@pytest.mark.parametrize(
    "pedido", ["apagar meus dados", "Quero EXCLUIR os meus dados!", "apaguem todos os meus dados"]
)
async def test_apagar_meus_dados_elimina_tudo_e_o_proximo_contato_comeca_do_zero(cenario, pedido):
    await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente(pedido) == [DADOS_APAGADOS]
    assert cenario.conversas.listar() == []

    assert (await cenario.cliente("Que horas abrem?"))[0] == aviso_de_privacidade(REGRAS)


async def test_apagar_meus_dados_vale_mesmo_com_a_conversa_na_equipe(cenario):
    await cenario.cliente("atendente")

    assert await cenario.cliente("apagar meus dados") == [DADOS_APAGADOS]
    assert cenario.conversas.listar() == []


async def test_mensagem_que_nao_e_texto_pede_texto_e_nao_guarda_midia(cenario):
    await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente(None) == [SO_TEXTO]
    assert cenario.guardadas()[-2] == (Autor.CLIENTE, "(mensagem que não é texto)")


async def test_mensagem_longa_demais_nao_vai_a_busca(cenario):
    await cenario.cliente("Que horas abrem?")
    buscas = len(cenario.perguntas)

    assert await cenario.cliente("abrem " * 200) == [MUITO_LONGA]
    assert len(cenario.perguntas) == buscas


async def test_acima_do_limite_por_minuto_a_mensagem_e_ignorada(conversas):
    cenario = Cenario(conversas, Regras(limite_por_minuto=3))
    for _ in range(3):
        await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente("Que horas abrem?") == []
    assert sum(autor == Autor.CLIENTE for autor, _ in cenario.guardadas()) == 3

    cenario.relogio.avancar(minutes=2)
    assert await cenario.cliente("Que horas abrem?") == ["Abrimos das 9h às 19h."]


async def test_apagar_meus_dados_nao_zera_o_limite_por_minuto(conversas):
    cenario = Cenario(conversas, Regras(limite_por_minuto=3))
    await cenario.cliente("Que horas abrem?")
    await cenario.cliente("apagar meus dados")
    await cenario.cliente("Que horas abrem?")

    assert await cenario.cliente("Que horas abrem?") == []
    assert await cenario.cliente("apagar meus dados") == []


async def test_falha_da_busca_vira_aviso_de_problema_e_nao_conta_como_nao_sei(cenario, caplog):
    async def busca_fora(pergunta, k):
        raise ErroDeBusca("Não consegui falar com o servidor MCP (ConnectError). Ele está no ar?")

    await cenario.cliente("Que horas abrem?")
    cenario.atendimento._buscar = busca_fora

    assert await cenario.cliente("Qual o preço do corte?") == [PROBLEMA]
    assert cenario.conversa.sem_resposta == 0
    # O log identifica a conversa pelo id: nem telefone, nem o que o cliente escreveu.
    assert TELEFONE not in caplog.text and "preço do corte" not in caplog.text


async def test_limpar_apaga_o_que_passou_do_prazo_de_guarda(cenario):
    await cenario.cliente("Que horas abrem?")
    cenario.relogio.avancar(days=29)
    assert cenario.atendimento.limpar() == 0

    cenario.relogio.avancar(days=2)

    assert cenario.atendimento.limpar() == 1
    assert cenario.conversas.listar() == []


async def test_conversa_que_nao_existe(cenario):
    with pytest.raises(ConversaNaoEncontrada):
        await cenario.atendimento.responder_como_equipe("nao-existe", "oi")
    with pytest.raises(ConversaNaoEncontrada):
        cenario.atendimento.devolver("nao-existe")
    with pytest.raises(ConversaNaoEncontrada):
        cenario.atendimento.apagar("nao-existe")


def test_sem_citacoes_tira_so_o_nome_dos_documentos_usados():
    fontes = [Fonte("t", "faq.md", 0.5), Fonte("t", "precos.md", 0.4)]

    assert sem_citacoes("Abrimos às 9h [faq.md]. Corte: R$ 80 [precos.md].", fontes) == (
        "Abrimos às 9h. Corte: R$ 80."
    )
    assert sem_citacoes("Traga o [documento] original.", fontes) == "Traga o [documento] original."
