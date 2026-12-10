import { readFileSync } from 'node:fs';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

// @ts-expect-error módulo JavaScript do processo principal, sem tipos
import { criarBackend } from '../electron/backend.mjs';
import { ErroDoServidor, type AgendaDaConversa, type CobrancaDoCliente } from '../src/api';
import { criarServidorDeExemplo } from '../src/api/exemplo';
import {
  LIMITE_DA_LISTA_DA_AGENDA,
  criarServidorReal,
  horarioValido,
  lerAgenda,
  lerCobranca,
  lerHorario,
  type Ponte,
} from '../src/api/real';
import {
  HorariosECobrancas,
  INTERVALO_DA_AGENDA,
  PainelDaAgenda,
  aDevolver,
  situacaoDesconhecida,
  linhasDaAgenda,
  mesmaAgenda,
  totalADevolver,
} from '../src/screens/AgendaDaConversa';
import { diaDoHorario, faixaDoHorario, horaDoHorario, reais } from '../src/texto';

const CONVERSA = '00000000-0000-4000-9000-000000000001';
const H1 = '00000000-0000-4000-b000-000000000001';
const H2 = '00000000-0000-4000-b000-000000000002';
const H3 = '00000000-0000-4000-b000-000000000003';
// Obviamente falso: nunca um código de pagamento de verdade.
const PIX_FALSO = 'PIX-DE-MENTIRA-0000';

/**
 * Como o serviço do agente responde (nomes do JSON, em snake_case). A lista de horários só traz os
 * futuros e marcados; o horário cancelado (H2) e o que já passou só aparecem pela cobrança.
 */
const RESPOSTA = {
  disponivel: true,
  agendamentos: [
    { id: H1, servico: 'Coloração', inicio: '2026-12-12T10:00', fim: '2026-12-12T12:00', situacao: 'marcado' },
    { id: H3, servico: 'Escova', inicio: '2026-12-09T09:00', fim: '2026-12-09T09:45', situacao: 'marcado' },
  ],
  cobrancas: [
    { id: 'c1', agendamento: H1, servico: 'Coloração', valor_centavos: 16_000, situacao: 'pendente', inicio: '2026-12-12T10:00', agendamento_situacao: 'marcado', pix_copia_e_cola: PIX_FALSO },
    // paga de um horário cancelado, que não está na lista de horários: tem de destacar
    { id: 'c2', agendamento: H2, servico: 'Corte feminino', valor_centavos: 8_000, situacao: 'paga', inicio: '2026-12-11T15:00', agendamento_situacao: 'cancelado' },
    // servidor que ainda não manda os campos novos
    { id: 'c3', agendamento: null, servico: 'Hidratação', valor_centavos: 7_000, situacao: 'cancelada' },
    // horário que já passou
    { id: 'c4', agendamento: 'horario-que-ja-passou', servico: 'Manicure', valor_centavos: 3_500, situacao: 'paga', inicio: '2026-11-20T11:00', agendamento_situacao: 'marcado' },
    // paga, com a situação do horário desconhecida: sem destaque
    { id: 'c5', agendamento: 'horario-antigo', servico: 'Pedicure', valor_centavos: 4_000, situacao: 'paga', inicio: null, agendamento_situacao: null },
  ],
};
const AGENDA = lerAgenda(RESPOSTA)!;

// --- Rede: processo principal ---

const TOKEN_DO_AGENTE = 'a'.repeat(40);
const ENDERECOS = { coreApi: 'http://localhost:8000', mcp: 'http://localhost:8001', agente: 'http://localhost:8002' };

function redeFalsa(status: number, corpo: unknown) {
  const chamadas: { url: string; metodo: string; autorizacao?: string }[] = [];
  const buscar = async (url: URL, opcoes: RequestInit) => {
    chamadas.push({
      url: String(url),
      metodo: opcoes.method ?? 'GET',
      autorizacao: (opcoes.headers as Record<string, string>).authorization,
    });
    return new Response(JSON.stringify(corpo), { status });
  };
  return { chamadas, backend: criarBackend(ENDERECOS, buscar, { coreApi: 't'.repeat(40), agente: TOKEN_DO_AGENTE }) };
}

describe('agendaDaConversa (processo principal)', () => {
  it('pede ao serviço do atendente, na rota do contrato, com o token dele', async () => {
    const { backend, chamadas } = redeFalsa(200, RESPOSTA);
    expect(await backend.agendaDaConversa(CONVERSA)).toEqual(RESPOSTA);
    expect(chamadas).toEqual([
      { url: `http://localhost:8002/conversas/${CONVERSA}/agenda`, metodo: 'GET', autorizacao: `Bearer ${TOKEN_DO_AGENTE}` },
    ]);
  });

  it('id malformado é recusado antes de qualquer pedido', async () => {
    const { backend, chamadas } = redeFalsa(200, RESPOSTA);
    for (const ruim of ['../documentos', 'abc', `${CONVERSA}/agenda`, `${CONVERSA}?x=1`, 7, null, undefined]) {
      await expect(backend.agendaDaConversa(ruim)).rejects.toMatchObject({ tipo: 'invalido' });
    }
    expect(chamadas).toEqual([]);
  });

  it('servidor antigo (rota inexistente) vira "ainda não oferece"; conversa inexistente, 503 e 401 dizem o que houve', async () => {
    await expect(redeFalsa(404, { detail: 'Not Found' }).backend.agendaDaConversa(CONVERSA)).rejects.toMatchObject({ tipo: 'nao_disponivel' });
    await expect(redeFalsa(404, { detail: 'Conversa não encontrada.' }).backend.agendaDaConversa(CONVERSA)).rejects.toMatchObject({
      tipo: 'recusado',
      message: 'Conversa não encontrada.',
    });
    await expect(redeFalsa(503, { detail: 'Agenda indisponível no momento.' }).backend.agendaDaConversa(CONVERSA)).rejects.toMatchObject({
      tipo: 'fora_do_ar',
      message: 'Agenda indisponível no momento.',
    });
    const recusado = redeFalsa(401, { detail: 'Token inválido.' }).backend.agendaDaConversa(CONVERSA);
    await expect(recusado).rejects.toMatchObject({ tipo: 'recusado' });
    await expect(recusado).rejects.not.toHaveProperty('message', expect.stringContaining(TOKEN_DO_AGENTE));
  });

  it('a tela pode pedir a agenda: a operação está na lista fixa do processo principal', () => {
    const main = readFileSync(new URL('../electron/main.mjs', import.meta.url), 'utf8');
    const lista = /const METODOS = new Set\(\[([\s\S]*?)\]\)/.exec(main)?.[1] ?? '';
    expect(lista).toContain("'agendaDaConversa'");
  });
});

// --- Rede: cliente da tela (real.ts) ---

function ponteFalsa(responder: () => { ok: true; dados: unknown } | { ok: false; erro: { tipo: 'nao_disponivel' | 'fora_do_ar' | 'recusado'; mensagem: string } }) {
  const chamadas: [string, unknown][] = [];
  const ponte: Ponte = {
    plataforma: 'teste',
    chamar: async (metodo, argumento) => {
      chamadas.push([metodo, argumento]);
      return responder() as never;
    },
    enderecos: async () => ({ ok: true, dados: ENDERECOS }),
    salvarEnderecos: async (novos) => ({ ok: true, dados: novos }),
    salvarArquivo: async () => ({ ok: true, dados: {} }),
  };
  return { chamadas, servidor: criarServidorReal(ponte) };
}

describe('agendaDaConversa (cliente da tela)', () => {
  it('lê horários e cobranças e deixa de fora o código de pagamento', async () => {
    const { servidor, chamadas } = ponteFalsa(() => ({ ok: true, dados: RESPOSTA }));
    const agenda = await servidor.agendaDaConversa(CONVERSA);
    expect(chamadas).toEqual([['agendaDaConversa', CONVERSA]]);
    expect(agenda.disponivel).toBe(true);
    expect(agenda.agendamentos).toHaveLength(2);
    expect(agenda.cobrancas[0]).toEqual({
      id: 'c1',
      agendamento: H1,
      servico: 'Coloração',
      valorCentavos: 16_000,
      situacao: 'pendente',
      inicio: '2026-12-12T10:00',
      agendamentoSituacao: 'marcado',
    });
    expect(JSON.stringify(agenda)).not.toContain(PIX_FALSO);
    expect(JSON.stringify(agenda)).not.toContain('pix');
  });

  it('id malformado é recusado antes de atravessar a ponte', async () => {
    const { servidor, chamadas } = ponteFalsa(() => ({ ok: true, dados: RESPOSTA }));
    for (const ruim of ['', 'abc', '../x', `${CONVERSA}/agenda`, `${CONVERSA} `]) {
      await expect(servidor.agendaDaConversa(ruim)).rejects.toMatchObject({ tipo: 'invalido' });
    }
    expect(chamadas).toEqual([]);
  });

  it('resposta inteira fora do contrato vira erro; o erro do processo principal chega como veio', async () => {
    for (const ruim of [null, [], 'texto', {}, { disponivel: 'sim', agendamentos: [], cobrancas: [] }, { disponivel: true, agendamentos: [] }, { disponivel: true, agendamentos: {}, cobrancas: [] }]) {
      await expect(ponteFalsa(() => ({ ok: true, dados: ruim })).servidor.agendaDaConversa(CONVERSA)).rejects.toMatchObject({ tipo: 'erro' });
    }
    const antigo = ponteFalsa(() => ({ ok: false, erro: { tipo: 'nao_disponivel', mensagem: 'O servidor ainda não oferece esta função.' } }));
    await expect(antigo.servidor.agendaDaConversa(CONVERSA)).rejects.toMatchObject({ tipo: 'nao_disponivel' });
  });

  it('sem agenda no servidor (disponivel: false), nada das listas é aproveitado', () => {
    expect(lerAgenda({ disponivel: false, agendamentos: [], cobrancas: [] })).toEqual({ disponivel: false, agendamentos: [], cobrancas: [] });
    expect(lerAgenda({ ...RESPOSTA, disponivel: false })).toEqual({ disponivel: false, agendamentos: [], cobrancas: [] });
  });

  it('agenda sem cobrança: cobranças vazias e disponivel continua true', () => {
    expect(lerAgenda({ ...RESPOSTA, cobrancas: [] })).toMatchObject({ disponivel: true, cobrancas: [] });
  });

  it('horário fora do contrato é descartado: situação, data que não existe, formato, fim antes do início', () => {
    const base = RESPOSTA.agendamentos[0];
    expect(lerHorario(base)).toEqual(base);
    for (const ruim of [
      { ...base, situacao: 'remarcado' },
      { ...base, id: '' },
      { ...base, id: 42 },
      { ...base, id: 'x'.repeat(101) },
      { ...base, servico: '   ' },
      { ...base, servico: 'x'.repeat(121) },
      { ...base, inicio: '2026-02-31T10:00' },
      { ...base, inicio: '2026-12-12T25:00' },
      { ...base, inicio: '2026-12-12T10:00:00' },
      { ...base, inicio: '2026-12-12T10:00-03:00' },
      { ...base, inicio: '12/12/2026 10:00' },
      { ...base, fim: '2026-12-12T09:00' },
      { ...base, fim: undefined },
      null,
      'texto',
    ]) {
      expect(lerHorario(ruim)).toBeNull();
    }
    expect(horarioValido('2028-02-29T23:59')).toBe(true);
    expect(horarioValido('2026-02-29T10:00')).toBe(false);
  });

  it('cobrança fora do contrato é descartada: valor que não é centavo inteiro, situação, horário de tipo errado', () => {
    const base = RESPOSTA.cobrancas[1];
    expect(lerCobranca(base)).toMatchObject({ valorCentavos: 8_000, situacao: 'paga', agendamento: H2 });
    expect(lerCobranca({ ...base, agendamento: undefined })).toMatchObject({ agendamento: null });
    for (const ruim of [
      { ...base, valor_centavos: 80.5 },
      { ...base, valor_centavos: -1 },
      { ...base, valor_centavos: '8000' },
      { ...base, valor_centavos: Number.NaN },
      { ...base, valor_centavos: 1e12 },
      { ...base, situacao: 'estornada' },
      { ...base, agendamento: 7 },
      { ...base, agendamento: '' },
      { ...base, servico: null },
    ]) {
      expect(lerCobranca(ruim)).toBeNull();
    }
  });

  it('início e situação do horário da cobrança: lidos quando estão no contrato, null quando não (a cobrança fica)', () => {
    const base = RESPOSTA.cobrancas[1];
    expect(lerCobranca(base)).toMatchObject({ inicio: '2026-12-11T15:00', agendamentoSituacao: 'cancelado' });
    // servidor que ainda não manda os campos
    const { inicio: _i, agendamento_situacao: _s, ...antigo } = base;
    expect(lerCobranca(antigo)).toMatchObject({ id: 'c2', inicio: null, agendamentoSituacao: null });
    for (const inicio of ['2026-02-31T10:00', '2026-12-11T24:00', '2026-12-11T15:00:00', '2026-12-11T15:00Z', 'sexta', 20261211, '']) {
      expect(lerCobranca({ ...base, inicio })).toMatchObject({ id: 'c2', inicio: null });
    }
    for (const situacao of ['CANCELADO', 'remarcado', 'paga', true, 1, '']) {
      expect(lerCobranca({ ...base, agendamento_situacao: situacao })).toMatchObject({ id: 'c2', agendamentoSituacao: null });
    }
    expect(lerCobranca({ ...base, agendamento_situacao: 'marcado' })).toMatchObject({ agendamentoSituacao: 'marcado' });
  });

  it('um item ruim não derruba a lista: só ele sai', () => {
    const agenda = lerAgenda({
      ...RESPOSTA,
      agendamentos: [...RESPOSTA.agendamentos, { id: 'x', servico: 'Corte', inicio: 'amanhã', fim: 'depois', situacao: 'marcado' }],
      cobrancas: [...RESPOSTA.cobrancas, { id: 'y', servico: 'Corte', valor_centavos: 'muito', situacao: 'paga' }],
    })!;
    expect(agenda.agendamentos.map((h) => h.id)).toEqual([H1, H3]);
    expect(agenda.cobrancas.map((c) => c.id)).toEqual(['c1', 'c2', 'c3', 'c4', 'c5']);
  });
});

describe('agenda grande ou repetida', () => {
  const horario = (i: number, id = `h${i}`) => ({ id, servico: 'Corte', inicio: '2026-12-11T10:00', fim: '2026-12-11T11:00', situacao: 'cancelado' });
  const cobranca = (i: number, agendamento: string, id = `c${i}`) => ({
    id, agendamento, servico: 'Corte', valor_centavos: 16_000, situacao: 'paga', inicio: '2026-12-11T10:00', agendamento_situacao: 'cancelado',
  });

  it(`cada lista para em ${LIMITE_DA_LISTA_DA_AGENDA} itens; o resto é descartado`, () => {
    const enorme = Array.from({ length: 20_000 }, (_, i) => i);
    const agenda = lerAgenda({ disponivel: true, agendamentos: enorme.map((i) => horario(i)), cobrancas: enorme.map((i) => cobranca(i, `h${i}`)) })!;
    expect(LIMITE_DA_LISTA_DA_AGENDA).toBe(200);
    expect(agenda.agendamentos).toHaveLength(200);
    expect(agenda.cobrancas).toHaveLength(200);
    expect(agenda.agendamentos.at(-1)!.id).toBe('h199');
    // item inválido não conta para o teto
    const comRuins = lerAgenda({ disponivel: true, agendamentos: [{ id: 'ruim' }, ...enorme.slice(0, 300).map((i) => horario(i))], cobrancas: [] })!;
    expect(comRuins.agendamentos[0].id).toBe('h0');
    expect(comRuins.agendamentos).toHaveLength(200);
  });

  it('id repetido é descartado (fica o primeiro): nada de valor dobrado nem chave repetida', () => {
    const agenda = lerAgenda({
      disponivel: true,
      agendamentos: [horario(1, 'X'), { ...horario(2, 'X'), servico: 'Outro' }],
      cobrancas: [cobranca(1, 'X', 'Y'), { ...cobranca(2, 'X', 'Y'), valor_centavos: 99_999 }],
    })!;
    expect(agenda.agendamentos.map((h) => h.servico)).toEqual(['Corte']);
    expect(agenda.cobrancas.map((c) => c.valorCentavos)).toEqual([16_000]);
    const linhas = linhasDaAgenda(agenda);
    expect(totalADevolver(linhas)).toBe(16_000);
    const html = renderToStaticMarkup(<HorariosECobrancas conversa={CONVERSA} agenda={agenda} erro={null} semConexao={false} />);
    expect(html).toMatch(/Devolver R\$\s160,00</);
    expect(html).not.toMatch(/320,00/);
  });

  it('cada cobrança vai para o seu horário, também no teto (índice por horário, sem busca aninhada)', () => {
    const ids = Array.from({ length: 200 }, (_, i) => i);
    const bruto = {
      disponivel: true,
      agendamentos: ids.map((i) => ({ ...horario(i), situacao: 'marcado' })),
      cobrancas: ids.map((i) => ({ ...cobranca(i, `h${199 - i}`), agendamento_situacao: 'marcado' })),
    };
    const comeco = performance.now();
    const linhas = linhasDaAgenda(lerAgenda(bruto)!);
    const html = renderToStaticMarkup(<HorariosECobrancas conversa={CONVERSA} agenda={lerAgenda(bruto)} erro={null} semConexao={false} />);
    const gasto = performance.now() - comeco;
    expect(linhas).toHaveLength(200);
    for (const linha of linhas) {
      expect(linha.tipo).toBe('horario');
      if (linha.tipo === 'horario') expect(linha.cobrancas.map((c) => c.agendamento)).toEqual([linha.horario.id]);
    }
    expect(html.match(/<li /g)).toHaveLength(200);
    // folga larga para máquina lenta de CI; com 20 mil itens sem teto, eram segundos
    expect(gasto).toBeLessThan(1_000);
  });
});

// --- Linhas, valores e datas ---

describe('linhas da agenda', () => {
  it('cada horário leva as suas cobranças; a cobrança a devolver vem primeiro; as outras sem horário na lista, por data, no fim', () => {
    const linhas = linhasDaAgenda(AGENDA);
    expect(linhas.map((l) => (l.tipo === 'horario' ? l.horario.id : l.cobranca.id))).toEqual(['c2', H3, H1, 'c4', 'c3', 'c5']);
    const coloracao = linhas[2];
    expect(coloracao.tipo === 'horario' && coloracao.cobrancas.map((c) => c.id)).toEqual(['c1']);
    expect(linhas.map((l) => l.devolver)).toEqual([8_000, 0, 0, 0, 0, 0]);
    expect(totalADevolver(linhas)).toBe(8_000);
  });

  it('o destaque sai só da cobrança: paga de horário cancelado, mesmo com o horário fora da lista', () => {
    const cobranca = (c: Partial<CobrancaDoCliente>): CobrancaDoCliente => ({
      id: 'x', agendamento: 'fora-da-lista', servico: 'Corte', valorCentavos: 4_500, situacao: 'paga', inicio: '2026-12-11T10:00', agendamentoSituacao: 'cancelado', ...c,
    });
    expect(aDevolver(cobranca({}))).toBe(true);
    expect(aDevolver(cobranca({ agendamentoSituacao: null }))).toBe(false); // não se sabe: não afirma nada
    expect(aDevolver(cobranca({ agendamentoSituacao: 'marcado' }))).toBe(false);
    expect(aDevolver(cobranca({ situacao: 'pendente' }))).toBe(false);
    expect(aDevolver(cobranca({ situacao: 'cancelada' }))).toBe(false);
    const soCancelado: AgendaDaConversa = { disponivel: true, agendamentos: [], cobrancas: [cobranca({})] };
    expect(totalADevolver(linhasDaAgenda(soCancelado))).toBe(4_500);
  });

  it('a cobrança não diz, mas o horário de mesmo id na lista está cancelado: também é devolução', () => {
    const cobranca = (c: Partial<CobrancaDoCliente>): CobrancaDoCliente => ({
      id: '1', agendamento: 'b', servico: 'Corte', valorCentavos: 4_500, situacao: 'paga', inicio: null, agendamentoSituacao: null, ...c,
    });
    const horario = (situacao: 'marcado' | 'cancelado') => ({ id: 'b', servico: 'Corte', inicio: '2026-12-11T10:00', fim: '2026-12-11T11:00', situacao });
    const total = (h: ReturnType<typeof horario>, c: CobrancaDoCliente) =>
      totalADevolver(linhasDaAgenda({ disponivel: true, agendamentos: [h], cobrancas: [c] }));
    expect(total(horario('cancelado'), cobranca({}))).toBe(4_500);
    expect(total(horario('cancelado'), cobranca({ situacao: 'pendente' }))).toBe(0);
    expect(total(horario('marcado'), cobranca({}))).toBe(0);
    expect(total(horario('marcado'), cobranca({ agendamentoSituacao: 'cancelado' }))).toBe(4_500);
    expect(aDevolver(cobranca({}), horario('cancelado'))).toBe(true);
  });

  it('valores em reais e datas como relógio de parede, sem converter fuso', () => {
    expect(reais(16_000)).toMatch(/^R\$\s160,00$/);
    expect(reais(0)).toMatch(/^R\$\s0,00$/);
    expect(reais(123_456)).toMatch(/^R\$\s1\.234,56$/);
    const agora = new Date(2026, 11, 8);
    expect(diaDoHorario('2026-12-10T23:30', agora)).toBe('qui., 10 de dez.');
    expect(diaDoHorario('2027-01-04T00:00', agora)).toBe('seg., 4 de jan. de 2027');
    expect(diaDoHorario('ontem', agora)).toBe('–');
    expect(faixaDoHorario('2026-12-10T23:30', '2026-12-10T23:59')).toBe('23:30 às 23:59');
    expect(faixaDoHorario('2026-12-10T10:00', 'x')).toBe('–');
    expect(horaDoHorario('2026-12-10T07:05')).toBe('07:05');
  });

  it('dia e hora são o texto do negócio: o fuso do computador não muda o que aparece', () => {
    const original = process.env.TZ;
    const visto = (fuso: string) => {
      process.env.TZ = fuso;
      const agora = new Date(2026, 11, 8, 12);
      return [
        diaDoHorario('2026-12-10T23:30', agora),
        diaDoHorario('2026-12-31T23:30', agora),
        diaDoHorario('2026-12-01T00:15', agora),
        faixaDoHorario('2026-12-10T23:30', '2026-12-10T23:59'),
        horaDoHorario('2026-12-01T00:15'),
        desenhar(),
      ];
    };
    try {
      const saoPaulo = visto('America/Sao_Paulo');
      expect(saoPaulo.slice(0, 5)).toEqual(['qui., 10 de dez.', 'qui., 31 de dez.', 'ter., 1 de dez.', '23:30 às 23:59', '00:15']);
      // Fusos dos dois extremos do planeta: +14 e -11 (a hora local de lá passaria a outro dia).
      for (const fuso of ['Pacific/Kiritimati', 'Pacific/Pago_Pago', 'Asia/Tokyo', 'UTC']) {
        expect(visto(fuso)).toEqual(saoPaulo);
      }
      // A troca de fuso vale de fato neste processo (senão o teste acima não provaria nada).
      process.env.TZ = 'Pacific/Kiritimati';
      expect(new Date(2026, 11, 10).getTimezoneOffset()).toBe(-840);
      {
      }
    } finally {
      if (original === undefined) delete process.env.TZ;
      else process.env.TZ = original;
    }
  });

  it('a atualização de 5 em 5 segundos só redesenha quando algo mudou', () => {
    expect(mesmaAgenda(AGENDA, lerAgenda(RESPOSTA)!)).toBe(true);
    const paga = lerAgenda({ ...RESPOSTA, cobrancas: [{ ...RESPOSTA.cobrancas[0], situacao: 'paga' }] })!;
    expect(mesmaAgenda(AGENDA, paga)).toBe(false);
  });
});

// --- Tela ---

const desenhar = (propriedades: Partial<Parameters<typeof HorariosECobrancas>[0]> = {}) =>
  renderToStaticMarkup(<HorariosECobrancas conversa={CONVERSA} agenda={AGENDA} erro={null} semConexao={false} {...propriedades} />);

describe('horários e cobranças na conversa aberta', () => {
  it('mostra serviço, dia, hora, valor e situação em palavras, nunca só por cor', () => {
    const html = desenhar();
    expect(html).toContain('Horários e cobranças');
    expect(html).toContain('Coloração');
    expect(html).toContain(`<time dateTime="2026-12-12T10:00">${diaDoHorario('2026-12-12T10:00')}</time>`);
    expect(html).toContain('10:00 às 12:00');
    expect(html).toMatch(/R\$\s160,00/);
    for (const palavra of ['Marcado', 'Cancelado', 'Pendente', 'Paga', 'Cancelada']) expect(html).toContain(`>${palavra}<`);
    expect(html).toContain('aria-expanded="true"');
    // a contagem sai das linhas: 2 horários e 4 cobranças sem horário na lista
    expect(html).toContain('<span class="conta num">6</span>');
  });

  it('cobrança paga de horário cancelado salta aos olhos: no cabeçalho e na linha, com o valor', () => {
    const html = desenhar();
    expect(html).toMatch(/class="pilula neg a-devolver num">Devolver R\$\s80,00</);
    expect(html).toMatch(/<strong>Devolver R\$\s80,00 ao cliente\.<\/strong> O horário foi cancelado e a cobrança já estava paga\./);
    expect(html.match(/data-devolver="true"/g)).toHaveLength(1);
    // o horário cancelado não está na lista de horários: o dia e a hora vêm da cobrança
    expect(html).toContain(`<time dateTime="2026-12-11T15:00">${diaDoHorario('2026-12-11T15:00')}</time><span>15:00</span>`);
    // ela vem antes das outras
    expect(html.indexOf('Corte feminino')).toBeLessThan(html.indexOf('Escova'));
  });

  it('cobrança de horário que já passou mostra o dia e a hora dele, sem destaque', () => {
    const html = desenhar();
    const manicure = html.slice(html.indexOf('Manicure'), html.indexOf('</li>', html.indexOf('Manicure')));
    expect(manicure).toContain(`<time dateTime="2026-11-20T11:00">${diaDoHorario('2026-11-20T11:00')}</time><span>11:00</span>`);
    expect(manicure).toContain('>Paga<');
    expect(manicure).not.toContain('Devolver');
  });

  it('paga com a situação do horário desconhecida (servidor antigo): aparece normal, sem destaque e sem afirmar nada do horário', () => {
    const html = desenhar();
    const pedicure = html.slice(html.lastIndexOf('<li', html.indexOf('Pedicure')), html.indexOf('</li>', html.indexOf('Pedicure')));
    expect(pedicure).toContain('>Paga<');
    expect(pedicure).toContain('Sem horário informado');
    // diz que não sabe, em vez de parecer que está tudo certo
    expect(pedicure).toContain('Situação do horário não informada');
    expect(pedicure).not.toMatch(/Devolver|Cancelado|Marcado|data-situacao|data-devolver|pilula pos">.*Horário/);
    expect(situacaoDesconhecida(AGENDA.cobrancas.find((c) => c.id === 'c5')!)).toBe(true);
  });

  it('"situação não informada" só para cobrança paga cujo horário não se conhece', () => {
    const html = desenhar();
    expect(html.match(/Situação do horário não informada/g)).toHaveLength(1); // só a Pedicure
    // pendente ou cancelada sem a situação do horário: nada a dizer
    expect(situacaoDesconhecida({ ...AGENDA.cobrancas[0], situacao: 'pendente', agendamentoSituacao: null })).toBe(false);
    // horário na lista: a pílula dele já diz a situação, a linha da cobrança não repete
    const naLista = lerAgenda({ ...RESPOSTA, cobrancas: [{ ...RESPOSTA.cobrancas[0], situacao: 'paga', agendamento_situacao: null }] })!;
    expect(desenhar({ agenda: naLista })).not.toContain('Situação do horário não informada');
  });

  it('a pílula da direita diz ao leitor de tela que é a situação do horário', () => {
    const html = desenhar();
    expect(html).toContain('<span class="pilula pos"><span class="so-leitor">Horário: </span>Marcado</span>');
    expect(html).toContain('<span class="pilula"><span class="so-leitor">Horário: </span>Cancelado</span>');
  });

  it('sem nada a devolver, não há aviso de devolução', () => {
    const semDevolver = lerAgenda({ ...RESPOSTA, cobrancas: RESPOSTA.cobrancas.filter((c) => c.id !== 'c2') })!;
    const html = desenhar({ agenda: semDevolver });
    expect(html).not.toContain('Devolver');
    expect(html).not.toContain('data-devolver');
  });

  it('nome do serviço entra como texto, nunca como HTML; o código de pagamento nunca aparece', () => {
    const agenda = lerAgenda({
      ...RESPOSTA,
      agendamentos: [{ ...RESPOSTA.agendamentos[0], servico: '<img src=x onerror=alert(1)>' }],
    })!;
    const html = desenhar({ agenda });
    expect(html).not.toContain('<img');
    expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;');
    expect(desenhar()).not.toContain(PIX_FALSO);
  });

  it('sem horário nem cobrança, e enquanto carrega, não mostra seção nenhuma', () => {
    expect(desenhar({ agenda: { disponivel: true, agendamentos: [], cobrancas: [] } })).toBe('');
    expect(desenhar({ agenda: null })).toBe('');
  });

  it('sem agenda no servidor ou servidor antigo: uma linha discreta, sem erro vermelho nem dado', () => {
    const semAgenda = desenhar({ agenda: { disponivel: false, agendamentos: [], cobrancas: [] } });
    const antigo = desenhar({ agenda: null, erro: new ErroDoServidor('nao_disponivel', 'O servidor ainda não oferece esta função.') });
    // mesmo com uma lista velha na memória, servidor que deixou de oferecer não mostra dado
    const antigoComDados = desenhar({ erro: new ErroDoServidor('nao_disponivel', 'O servidor ainda não oferece esta função.') });
    for (const html of [semAgenda, antigo, antigoComDados]) {
      expect(html).toContain('A agenda não está ligada neste servidor.');
      expect(html).toContain('class="agenda-desligada"');
      expect(html).not.toMatch(/aviso-linha|neg|role="alert"|Coloração/);
    }
  });

  it('503: aviso de indisponível que diz que tenta de novo; a lista que já havia continua', () => {
    const erro = new ErroDoServidor('fora_do_ar', 'Agenda indisponível no momento.');
    const sem = desenhar({ agenda: null, erro });
    expect(sem).toContain('class="aviso-linha" role="status"');
    expect(sem).toContain('Agenda indisponível no momento.');
    expect(sem).toContain('Tentando de novo na próxima atualização.');
    expect(sem).not.toContain('Horários e cobranças');
    const com = desenhar({ erro });
    expect(com).toContain('Mostrando a última lista recebida.');
    expect(com).toContain('Coloração');
  });

  it('outro erro diz o que houve; com a conversa toda sem resposta, a agenda não repete o aviso', () => {
    const erro = new ErroDoServidor('recusado', 'Conversa não encontrada.');
    expect(desenhar({ agenda: null, erro })).toContain('Não foi possível ler a agenda. Conversa não encontrada.');
    expect(desenhar({ agenda: null, erro, semConexao: true })).toBe('');
    expect(desenhar({ erro: new ErroDoServidor('fora_do_ar', 'x'), semConexao: true })).not.toContain('aviso-linha');
  });

  it('só leitura: nada de marcar, cancelar ou pagar por aqui', () => {
    const html = desenhar();
    expect(html.match(/<button/g)).toHaveLength(1); // só o cabeçalho que recolhe a lista
    expect(html).not.toMatch(/<input|<form|<a /);
  });
});

// Sem DOM de teste no projeto (e sem dependência nova): o painel é dirigido como em tela-arquivos.test.tsx.
function* elementos(no: ReactNode): Generator<ReactElement<Record<string, unknown>>> {
  if (Array.isArray(no)) for (const filho of no) yield* elementos(filho);
  else if (isValidElement<Record<string, unknown>>(no)) {
    yield no;
    yield* elementos(no.props.children as ReactNode);
  }
}

describe('recolher a lista (interação)', () => {
  function painel(aberta: boolean, alternar = () => {}) {
    const arvore = PainelDaAgenda({ conversa: CONVERSA, agenda: AGENDA, erro: null, semConexao: false, aberta, alternar });
    const todos = [...elementos(arvore)];
    return {
      html: renderToStaticMarkup(arvore!),
      cabeca: todos.find((e) => e.type === 'button')!,
      lista: todos.find((e) => e.type === 'ul')!,
    };
  }

  it('o cabeçalho é um botão que abre e fecha a lista, e diz se está aberta', () => {
    let vezes = 0;
    const aberto = painel(true, () => vezes++);
    expect(aberto.cabeca.props['aria-expanded']).toBe(true);
    expect(aberto.cabeca.props['aria-controls']).toBe(aberto.lista.props.id);
    (aberto.cabeca.props.onClick as () => void)();
    expect(vezes).toBe(1);
    const fechado = painel(false);
    expect(fechado.cabeca.props['aria-expanded']).toBe(false);
    expect(fechado.lista.props.hidden).toBe(true);
    // fechada, a devolução continua à vista no cabeçalho
    expect(fechado.html).toMatch(/Devolver R\$\s80,00/);
  });

  it('a lista rolável recebe foco pelo teclado e tem nome', () => {
    const { lista, cabeca } = painel(true);
    expect(lista.props.tabIndex).toBe(0);
    expect(lista.props['aria-labelledby']).toBe(cabeca.props.id);
  });
});

// --- Dados de exemplo ---

describe('agenda de exemplo', () => {
  const conversa = (n: number) => `00000000-0000-4000-9000-${String(n).padStart(12, '0')}`;

  it('uma conversa com horário marcado e cobrança pendente, uma com cobrança paga e uma a devolver (com o horário fora da lista)', async () => {
    const servidor = criarServidorDeExemplo(0);
    const agendas = await Promise.all([1, 2, 3, 4, 5].map((n) => servidor.agendaDaConversa(conversa(n))));
    const casos = agendas.map((agenda) => agenda.cobrancas.map((c) => `${c.agendamentoSituacao}/${c.situacao}`));
    expect(casos.flat()).toEqual(expect.arrayContaining(['marcado/pendente', 'marcado/paga', 'cancelado/paga']));
    const aDevolverNoExemplo = agendas.filter((a) => totalADevolver(linhasDaAgenda(a)) > 0);
    expect(aDevolverNoExemplo).toHaveLength(1);
    // como o servidor de verdade: o horário cancelado não está na lista de horários
    expect(aDevolverNoExemplo[0].agendamentos).toEqual([]);
    // e há uma cobrança de horário que já passou (antes de hoje), fora da lista
    const hoje = new Date().toISOString().slice(0, 10);
    expect(agendas.flatMap((a) => a.cobrancas).some((c) => c.inicio !== null && c.inicio.slice(0, 10) < hoje)).toBe(true);
    // as outras não têm nada: a tela não mostra seção nenhuma
    expect(agendas.filter((a) => a.agendamentos.length === 0 && a.cobrancas.length === 0).length).toBeGreaterThan(0);
    for (const agenda of agendas) {
      expect(agenda.disponivel).toBe(true);
      for (const h of agenda.agendamentos) expect(h.situacao).toBe('marcado');
    }
  });

  it('o que sai do exemplo passa pela mesma validação do servidor de verdade', async () => {
    const servidor = criarServidorDeExemplo(0);
    for (const n of [1, 3, 5]) {
      const agenda = await servidor.agendaDaConversa(conversa(n));
      const comoNoFio = {
        disponivel: agenda.disponivel,
        agendamentos: agenda.agendamentos,
        cobrancas: agenda.cobrancas.map(({ valorCentavos, agendamentoSituacao, ...c }) => ({
          ...c,
          valor_centavos: valorCentavos,
          agendamento_situacao: agendamentoSituacao,
        })),
      };
      expect(lerAgenda(comoNoFio)).toEqual(agenda);
    }
  });

  it('conversa inexistente (ou apagada) dá recusa, como o 404 do servidor', async () => {
    const servidor = criarServidorDeExemplo(0);
    await expect(servidor.agendaDaConversa('00000000-0000-4000-9000-999999999999')).rejects.toMatchObject({ tipo: 'recusado' });
    await expect(servidor.agendaDaConversa('__proto__')).rejects.toMatchObject({ tipo: 'recusado' });
    await servidor.excluirConversa(conversa(1));
    await expect(servidor.agendaDaConversa(conversa(1))).rejects.toMatchObject({ tipo: 'recusado' });
  });
});

describe('ritmo da releitura', () => {
  it('a agenda é relida a cada 30 s; a conversa continua a cada 5 s', () => {
    expect(INTERVALO_DA_AGENDA).toBe(30_000);
    const conversas = readFileSync(new URL('../src/screens/Conversas.tsx', import.meta.url), 'utf8');
    const daAgenda = /useAtualizacao\(\(\) => servidor\.agendaDaConversa\(id\),[^;]*;/.exec(conversas)?.[0] ?? '';
    expect(daAgenda).toContain('intervalo: INTERVALO_DA_AGENDA');
    const daConversa = /useAtualizacao\(\(\) => servidor\.detalharConversa\(id\),[^;]*;/.exec(conversas)?.[0] ?? '';
    expect(daConversa).not.toBe('');
    expect(daConversa).not.toContain('intervalo');
    const contexto = readFileSync(new URL('../src/contexto.tsx', import.meta.url), 'utf8');
    expect(contexto).toContain('{ intervalo = 5000, igual }');
  });
});
