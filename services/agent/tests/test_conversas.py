from datetime import UTC, datetime, timedelta

from agent.conversas import Autor, Mensagem, Situacao, mascarar
from agent.llm import Fonte

AGORA = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def _depois(minutos: int) -> datetime:
    return AGORA + timedelta(minutes=minutos)


def test_abrir_cria_uma_vez_e_depois_devolve_a_mesma(conversas):
    primeira, criou = conversas.abrir("5511999990001", AGORA)
    segunda, criou_de_novo = conversas.abrir("5511999990001", _depois(5))

    assert (criou, criou_de_novo) == (True, False)
    assert segunda.id == primeira.id
    assert primeira.situacao == Situacao.COM_AGENTE
    assert conversas.obter(primeira.id).telefone == "5511999990001"


def test_mensagens_voltam_em_ordem_com_as_fontes_e_ultimas_limita(conversas):
    conversa, _ = conversas.abrir("5511999990001", AGORA)
    fonte = Fonte("Abrimos das 9h às 19h.", "faq.md", 0.6)
    conversas.registrar(conversa.id, Mensagem(Autor.CLIENTE, "Que horas abrem?", _depois(1)))
    conversas.registrar(conversa.id, Mensagem(Autor.AGENTE, "Das 9h às 19h.", _depois(2), [fonte]))
    conversas.registrar(conversa.id, Mensagem(Autor.CLIENTE, "Obrigada", _depois(3)))

    todas = conversas.mensagens(conversa.id)

    assert [m.texto for m in todas] == ["Que horas abrem?", "Das 9h às 19h.", "Obrigada"]
    assert todas[1].fontes == [fonte]
    assert [m.texto for m in conversas.mensagens(conversa.id, 2)] == ["Das 9h às 19h.", "Obrigada"]
    assert conversas.obter(conversa.id).atualizada_em == _depois(3)


def test_entrega_repetida_da_mesma_mensagem_nao_e_guardada_de_novo(conversas):
    conversa, _ = conversas.abrir("5511999990001", AGORA)
    mensagem = Mensagem(Autor.CLIENTE, "oi", AGORA)

    assert conversas.registrar(conversa.id, mensagem, "wamid.1") is True
    assert conversas.registrar(conversa.id, mensagem, "wamid.1") is False
    assert len(conversas.mensagens(conversa.id)) == 1


def test_lista_poe_primeiro_quem_aguarda_uma_pessoa_e_depois_as_recentes(conversas):
    antiga, _ = conversas.abrir("5511999990001", AGORA)
    recente, _ = conversas.abrir("5511999990002", AGORA)
    esperando, _ = conversas.abrir("5511999990003", AGORA)
    conversas.registrar(antiga.id, Mensagem(Autor.CLIENTE, "a", _depois(1)))
    conversas.registrar(recente.id, Mensagem(Autor.CLIENTE, "b", _depois(9)))
    conversas.mudar(esperando.id, Situacao.AGUARDANDO_HUMANO, 0)

    lista = conversas.listar()

    assert [resumo.conversa.id for resumo in lista] == [esperando.id, recente.id, antiga.id]
    assert (lista[0].mensagens, lista[0].ultima) == (0, None)
    assert (lista[1].mensagens, lista[1].ultima.texto) == (1, "b")


def test_apagar_leva_as_mensagens_e_o_telefone_volta_como_conversa_nova(conversas):
    conversa, _ = conversas.abrir("5511999990001", AGORA)
    conversas.registrar(conversa.id, Mensagem(Autor.CLIENTE, "oi", AGORA), "wamid.1")

    assert conversas.apagar(conversa.id) is True
    assert conversas.apagar(conversa.id) is False
    assert conversas.obter(conversa.id) is None
    assert conversas.mensagens(conversa.id) == []
    assert conversas.abrir("5511999990001", AGORA)[1] is True


def test_apagar_antigas_tira_mensagens_velhas_e_conversas_paradas(conversas):
    parada, _ = conversas.abrir("5511999990001", _depois(-100))
    ativa, _ = conversas.abrir("5511999990002", _depois(-100))
    conversas.registrar(parada.id, Mensagem(Autor.CLIENTE, "velha", _depois(-90)))
    conversas.registrar(ativa.id, Mensagem(Autor.CLIENTE, "velha", _depois(-90)))
    conversas.registrar(ativa.id, Mensagem(Autor.CLIENTE, "nova", AGORA))

    assert conversas.apagar_antigas(_depois(-30)) == 1

    assert conversas.obter(parada.id) is None
    assert [m.texto for m in conversas.mensagens(ativa.id)] == ["nova"]


def test_id_que_nao_e_uuid_e_tratado_como_conversa_inexistente(conversas):
    assert conversas.obter("' OR 1=1 --") is None
    assert conversas.mensagens("nao-e-uuid") == []
    assert conversas.apagar("nao-e-uuid") is False


def test_telefone_mascarado_mostra_so_os_quatro_ultimos_digitos():
    assert mascarar("5511999991234") == "•••••••••1234"
    assert mascarar("123") == "123"


def test_pendencia_e_uma_por_conversa_e_sai_uma_vez_so(conversas):
    from agent.conversas import Pendencia

    conversa, _ = conversas.abrir("5511999990001", AGORA)
    primeira = Pendencia("agendar", {"servico": "corte", "inicio": "2026-11-28T14:00"}, AGORA)
    segunda = Pendencia("cancelar_agendamento", {"agendamento": "a-1"}, _depois(1))

    conversas.guardar_pendencia(conversa.id, primeira)
    conversas.guardar_pendencia(conversa.id, segunda)  # a nova substitui a anterior

    assert conversas.tomar_pendencia(conversa.id) == segunda
    assert conversas.tomar_pendencia(conversa.id) is None


def test_pendencia_guarda_o_valor_mostrado_na_pergunta(conversas):
    from agent.conversas import Pendencia

    conversa, _ = conversas.abrir("5511999990001", AGORA)
    cobranca = Pendencia("gerar_cobranca", {"agendamento": "a-1"}, AGORA, 4500)
    conversas.guardar_pendencia(conversa.id, cobranca)

    assert conversas.tomar_pendencia(conversa.id) == cobranca


def test_pendencias_de_instalacao_antiga_ganham_a_coluna_do_valor(url_postgres_limpo):
    import psycopg
    from agent.conversas import Pendencia
    from agent.conversas_postgres import ConversasPostgres

    antigas = ConversasPostgres(url_postgres_limpo)
    antigas.preparar()
    with psycopg.connect(url_postgres_limpo) as conexao:  # a tabela como o #53 criou
        conexao.execute("ALTER TABLE pendencias DROP COLUMN valor_centavos")
    conversas = ConversasPostgres(url_postgres_limpo)
    conversas.preparar()
    conversa, _ = conversas.abrir("5511999990001", AGORA)
    cobranca = Pendencia("gerar_cobranca", {"agendamento": "a-1"}, AGORA, 4500)
    conversas.guardar_pendencia(conversa.id, cobranca)

    assert conversas.tomar_pendencia(conversa.id) == cobranca


def test_pendencia_some_com_a_conversa_e_nao_existe_sem_ela(conversas):
    from agent.conversas import Pendencia

    conversa, _ = conversas.abrir("5511999990001", AGORA)
    pendencia = Pendencia("agendar", {"servico": "corte", "inicio": "2026-11-28T14:00"}, AGORA)
    conversas.guardar_pendencia(conversa.id, pendencia)

    conversas.apagar(conversa.id)
    nova, _ = conversas.abrir("5511999990001", _depois(1))
    conversas.guardar_pendencia("00000000-0000-0000-0000-000000000000", pendencia)

    assert conversas.tomar_pendencia(nova.id) is None
    assert conversas.tomar_pendencia("00000000-0000-0000-0000-000000000000") is None
    assert conversas.tomar_pendencia("nao-e-uuid") is None


def test_apagar_pendencias_tira_so_as_criadas_antes_da_data(conversas):
    from agent.conversas import Pendencia

    velha, _ = conversas.abrir("5511999990001", AGORA)
    nova, _ = conversas.abrir("5511999990002", AGORA)
    argumentos = {"servico": "corte", "inicio": "2026-11-28T14:00"}
    conversas.guardar_pendencia(velha.id, Pendencia("agendar", argumentos, AGORA))
    conversas.guardar_pendencia(nova.id, Pendencia("agendar", argumentos, _depois(20)))

    assert conversas.apagar_pendencias(_depois(10)) == 1

    assert conversas.tomar_pendencia(velha.id) is None
    assert conversas.tomar_pendencia(nova.id) is not None
