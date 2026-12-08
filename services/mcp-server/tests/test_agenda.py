"""Regras da agenda, com o provedor em memória e no Postgres (ver conftest.py)."""

import uuid
from datetime import date, datetime, timedelta

import pytest
from mcp_server.agenda import Agenda, ErroDaAgenda, Limites, Situacao

from .conftest import AGORA, FUSO

QUARTA = date(2027, 3, 3)  # dia seguinte ao AGORA (terça, 10h05)
CLIENTE_A = str(uuid.uuid4())
CLIENTE_B = str(uuid.uuid4())


def _horarios(agenda: Agenda, servico: str, dia: date) -> list[str]:
    _, livres = agenda.horarios_livres(servico, dia)
    return [inicio.strftime("%H:%M") for inicio in livres]


def _em(dia: date, hora: str) -> datetime:
    """Como a ferramenta entrega: sem fuso, no horário do negócio."""
    return datetime.combine(dia, datetime.strptime(hora, "%H:%M").time())


def _grade(de: str, ate: str) -> list[str]:
    inicio = datetime.strptime(de, "%H:%M")
    fim = datetime.strptime(ate, "%H:%M")
    horarios = []
    while inicio <= fim:
        horarios.append(inicio.strftime("%H:%M"))
        inicio += timedelta(minutes=30)
    return horarios


# --- Consultar horários --------------------------------------------------------------------


def test_dia_livre_tem_a_grade_inteira_ate_o_ultimo_horario_que_cabe(agenda):
    # Corte feminino leva 60 minutos: o último começa às 18h e termina no fechamento.
    assert _horarios(agenda, "Corte feminino", QUARTA) == _grade("09:00", "18:00")
    # Corte masculino leva 30: cabe às 18h30.
    assert _horarios(agenda, "Corte masculino", QUARTA) == _grade("09:00", "18:30")


def test_horarios_que_ja_passaram_nao_aparecem(agenda):
    # Agora são 10h05 de terça: o das 10h já começou.
    assert _horarios(agenda, "Corte feminino", AGORA.date()) == _grade("10:30", "18:00")


@pytest.mark.parametrize(
    "dia",
    [
        date(2027, 3, 1),  # segunda: fechado
        date(2027, 3, 7),  # domingo: fechado
        date(2027, 2, 26),  # sexta já passada
        AGORA.date() + timedelta(days=61),  # além do prazo
        date(9999, 12, 31),
        date(1, 1, 1),
    ],
)
def test_dia_fechado_passado_ou_alem_do_prazo_nao_tem_horario(agenda, dia):
    assert _horarios(agenda, "Escova", dia) == []


def test_o_ultimo_dia_do_prazo_ainda_tem_horario(agenda):
    ultimo = AGORA.date() + timedelta(days=60)  # 1º de maio de 2027, um sábado
    assert _horarios(agenda, "Escova", ultimo) != []


@pytest.mark.parametrize(
    "pedido", ["Hidratação", "hidratacao", "HIDRATAÇÃO", "  hidratação  ", "HiDrAtAcAo"]
)
def test_servico_e_encontrado_sem_diferenciar_maiusculas_nem_acentos(agenda, pedido):
    servico, _ = agenda.horarios_livres(pedido, QUARTA)

    assert (servico.nome, servico.duracao_minutos, servico.preco_centavos) == (
        "Hidratação",
        60,
        7000,
    )


def test_servico_desconhecido_lista_os_nomes_do_catalogo(agenda):
    with pytest.raises(ErroDaAgenda) as erro:
        agenda.horarios_livres("Lavagem de carro", QUARTA)

    mensagem = str(erro.value)
    assert mensagem.startswith("Serviço não encontrado. Temos: Corte feminino, Corte masculino")
    assert "Maquiagem social" in mensagem and "Lavagem" not in mensagem


# --- Agendar, ocupar e cancelar ------------------------------------------------------------


def test_agendar_devolve_o_horario_marcado_no_fuso_do_negocio(agenda):
    marcado = agenda.agendar(CLIENTE_A, "escova", _em(QUARTA, "10:00"))

    assert marcado.servico == "Escova"
    assert marcado.situacao is Situacao.MARCADO
    assert marcado.inicio == datetime(2027, 3, 3, 10, 0, tzinfo=FUSO)
    assert marcado.fim == datetime(2027, 3, 3, 10, 45, tzinfo=FUSO)
    assert marcado.inicio.utcoffset() == FUSO.utcoffset(marcado.inicio)
    uuid.UUID(marcado.id)


def test_horario_ocupado_some_da_consulta_e_volta_quando_cancelado(agenda):
    marcado = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))  # 10h00 a 10h45

    # Um corte de 60 minutos não cabe às 9h30, 10h nem 10h30. Às 9h termina às 10h: cabe.
    livres = _horarios(agenda, "Corte feminino", QUARTA)
    assert livres[:2] == ["09:00", "11:00"]
    assert not {"09:30", "10:00", "10:30"} & set(livres)

    agenda.cancelar(CLIENTE_A, marcado.id)

    assert _horarios(agenda, "Corte feminino", QUARTA) == _grade("09:00", "18:00")


@pytest.mark.parametrize(("servico", "hora"), [("Escova", "10:00"), ("Corte feminino", "09:30")])
def test_horario_ocupado_nao_pode_ser_marcado_de_novo(agenda, servico, hora):
    agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))

    with pytest.raises(ErroDaAgenda, match="^Esse horário não está mais livre.$"):
        agenda.agendar(CLIENTE_B, servico, _em(QUARTA, hora))


def test_servico_pode_comecar_quando_o_anterior_termina(agenda):
    agenda.agendar(CLIENTE_A, "Corte masculino", _em(QUARTA, "10:00"))  # 10h00 a 10h30

    seguinte = agenda.agendar(CLIENTE_B, "Corte masculino", _em(QUARTA, "10:30"))

    assert seguinte.situacao is Situacao.MARCADO


def test_horario_cancelado_pode_ser_marcado_de_novo(agenda):
    primeiro = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))
    agenda.cancelar(CLIENTE_A, primeiro.id)

    segundo = agenda.agendar(CLIENTE_B, "Escova", _em(QUARTA, "10:00"))

    assert segundo.id != primeiro.id


def test_consultar_agendamentos_traz_so_os_futuros_e_marcados_em_ordem(agenda, relogio):
    tarde = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "15:00"))
    manha = agenda.agendar(CLIENTE_A, "Manicure", _em(QUARTA, "09:00"))
    cancelado = agenda.agendar(CLIENTE_A, "Buço", _em(QUARTA, "12:00"))
    agenda.cancelar(CLIENTE_A, cancelado.id)

    assert [a.id for a in agenda.agendamentos(CLIENTE_A)] == [manha.id, tarde.id]

    relogio.agora = datetime(2027, 3, 3, 9, 0, tzinfo=FUSO)  # o da manhã começa agora
    assert [a.id for a in agenda.agendamentos(CLIENTE_A)] == [tarde.id]


def test_cancelar_de_novo_e_idempotente(agenda):
    marcado = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))

    primeiro = agenda.cancelar(CLIENTE_A, marcado.id)
    segundo = agenda.cancelar(CLIENTE_A, marcado.id)

    assert primeiro.situacao is segundo.situacao is Situacao.CANCELADO
    assert (primeiro.id, primeiro.inicio, primeiro.fim) == (segundo.id, segundo.inicio, segundo.fim)
    assert agenda.agendamentos(CLIENTE_A) == []


def test_horario_que_ja_passou_nao_pode_ser_cancelado(agenda, relogio):
    marcado = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))
    relogio.agora = datetime(2027, 3, 3, 10, 0, tzinfo=FUSO)

    with pytest.raises(ErroDaAgenda, match="já passou"):
        agenda.cancelar(CLIENTE_A, marcado.id)


# --- Um cliente não enxerga o outro --------------------------------------------------------


def test_cliente_nao_ve_os_horarios_de_outro(agenda):
    agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))

    assert agenda.agendamentos(CLIENTE_B) == []
    assert len(agenda.agendamentos(CLIENTE_A)) == 1


def test_cancelar_o_de_outro_cliente_responde_como_se_nao_existisse(agenda):
    do_a = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))

    respostas = []
    # O último passa pelo uuid.UUID (hífen em qualquer posição), mas o Postgres o recusaria
    # como texto: tem de dar a mesma resposta, e não "agenda indisponível".
    malformado = "1-2345678123456781234567812345678"
    for id in (do_a.id, str(uuid.uuid4()), "nao-e-um-uuid", malformado):
        with pytest.raises(ErroDaAgenda) as erro:
            agenda.cancelar(CLIENTE_B, id)
        respostas.append(str(erro.value))

    assert respostas == ["Agendamento não encontrado."] * 4
    [continua] = agenda.agendamentos(CLIENTE_A)
    assert continua.situacao is Situacao.MARCADO


@pytest.mark.parametrize("id", ["1-2345678123456781234567812345678", "nao-e-um-uuid", "-"])
def test_o_provedor_trata_id_malformado_como_inexistente(provedor, relogio, id):
    assert provedor.obter(CLIENTE_A, id) is None
    assert provedor.cancelar(CLIENTE_A, id, relogio()) is None


def test_o_dono_cancela_pelo_id_em_outra_grafia(agenda):
    """O id é comparado na forma canônica: maiúsculas ou sem hífens também valem."""
    marcado = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "10:00"))

    cancelado = agenda.cancelar(CLIENTE_A, marcado.id.upper().replace("-", ""))

    assert (cancelado.id, cancelado.situacao) == (marcado.id, Situacao.CANCELADO)


# --- Limites -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("inicio", "mensagem"),
    [
        (_em(AGORA.date(), "10:00"), "Esse horário já passou."),
        (datetime(2027, 1, 5, 10, 0), "Esse horário já passou."),
        (datetime(1, 1, 1, 0, 0), "Esse horário já passou."),
        (_em(AGORA.date() + timedelta(days=61), "10:00"), "Só marcamos com até 60 dias"),
        (datetime(9999, 12, 31, 23, 59), "Só marcamos com até 60 dias"),
        (_em(date(2027, 3, 8), "10:00"), "Não atendemos nesse horário"),  # segunda
        (_em(QUARTA, "08:30"), "Não atendemos nesse horário"),
        (_em(QUARTA, "19:00"), "Não atendemos nesse horário"),
        (_em(QUARTA, "10:15"), "Não atendemos nesse horário"),  # fora da grade de 30 minutos
        (_em(QUARTA, "18:30"), "não termina antes do fechamento, às 19:00"),
    ],
)
def test_limites_de_agendar(agenda, inicio, mensagem):
    with pytest.raises(ErroDaAgenda) as erro:
        agenda.agendar(CLIENTE_A, "Corte feminino", inicio)

    assert mensagem in str(erro.value)
    assert agenda.agendamentos(CLIENTE_A) == []


def test_fora_do_funcionamento_a_mensagem_diz_quando_abre(agenda):
    with pytest.raises(ErroDaAgenda) as erro:
        agenda.agendar(CLIENTE_A, "Escova", _em(date(2027, 3, 8), "10:00"))

    assert str(erro.value) == (
        "Não atendemos nesse horário. Abrimos terça, quarta, quinta, sexta, sábado, das 09:00 "
        "às 19:00, com horários a cada 30 minutos."
    )


def test_ultimo_dia_do_prazo_ainda_pode_ser_marcado(agenda):
    ultimo = AGORA.date() + timedelta(days=60)

    assert agenda.agendar(CLIENTE_A, "Escova", _em(ultimo, "10:00")).situacao is Situacao.MARCADO


def test_maximo_de_horarios_ativos_por_cliente(agenda):
    for hora in ("09:00", "11:00", "13:00"):
        agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, hora))

    with pytest.raises(ErroDaAgenda, match="^Você já tem 3 horários marcados"):
        agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "15:00"))

    # Outro cliente não é afetado.
    assert agenda.agendar(CLIENTE_B, "Escova", _em(QUARTA, "15:00"))


def test_cancelado_e_passado_nao_contam_no_maximo(agenda, relogio):
    primeiro = agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "09:00"))
    agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "11:00"))
    agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "13:00"))

    agenda.cancelar(CLIENTE_A, primeiro.id)
    agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "15:00"))

    relogio.agora = datetime(2027, 3, 3, 12, 0, tzinfo=FUSO)  # 11h já passou
    assert agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "17:00"))


def test_limites_configuraveis(provedor, relogio):
    from mcp_server.catalogo import ler_catalogo

    from .conftest import CATALOGO_DE_EXEMPLO

    agenda = Agenda(ler_catalogo(CATALOGO_DE_EXEMPLO), provedor, FUSO, Limites(2, 1), relogio)

    agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "09:00"))
    with pytest.raises(ErroDaAgenda, match="^Você já tem 1 horários marcados"):
        agenda.agendar(CLIENTE_A, "Escova", _em(QUARTA, "11:00"))
    with pytest.raises(ErroDaAgenda, match="até 2 dias"):
        agenda.agendar(CLIENTE_B, "Escova", _em(AGORA.date() + timedelta(days=3), "10:00"))
