import { readFileSync } from 'node:fs';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

// @ts-expect-error módulo JavaScript do processo principal, sem tipos
import { criarBackend } from '../electron/backend.mjs';
import { ErroDoServidor, type AgendaDaConversa } from '../src/api';
import { criarServidorDeExemplo } from '../src/api/exemplo';
import { criarServidorReal, horarioValido, lerAgenda, lerCobranca, lerHorario, type Ponte } from '../src/api/real';
import {
  HorariosECobrancas,
  PainelDaAgenda,
  linhasDaAgenda,
  mesmaAgenda,
  totalADevolver,
} from '../src/screens/AgendaDaConversa';
import { diaDoHorario, faixaDoHorario, reais } from '../src/texto';

const CONVERSA = '00000000-0000-4000-9000-000000000001';
const H1 = '00000000-0000-4000-b000-000000000001';
const H2 = '00000000-0000-4000-b000-000000000002';
const H3 = '00000000-0000-4000-b000-000000000003';
// Obviamente falso: nunca um código de pagamento de verdade.
const PIX_FALSO = 'PIX-DE-MENTIRA-0000';

/** Como o serviço do agente responde (nomes do JSON, em snake_case). */
const RESPOSTA = {
  disponivel: true,
  agendamentos: [
    { id: H1, servico: 'Coloração', inicio: '2026-12-12T10:00', fim: '2026-12-12T12:00', situacao: 'marcado' },
    { id: H2, servico: 'Corte feminino', inicio: '2026-12-11T15:00', fim: '2026-12-11T16:00', situacao: 'cancelado' },
    { id: H3, servico: 'Escova', inicio: '2026-12-09T09:00', fim: '2026-12-09T09:45', situacao: 'marcado' },
  ],
  cobrancas: [
    { id: 'c1', agendamento: H1, servico: 'Coloração', valor_centavos: 16_000, situacao: 'pendente', pix_copia_e_cola: PIX_FALSO },
    { id: 'c2', agendamento: H2, servico: 'Corte feminino', valor_centavos: 8_000, situacao: 'paga' },
    { id: 'c3', agendamento: null, servico: 'Hidratação', valor_centavos: 7_000, situacao: 'cancelada' },
    { id: 'c4', agendamento: 'horario-que-nao-esta-na-lista', servico: 'Manicure', valor_centavos: 3_500, situacao: 'paga' },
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
    expect(agenda.agendamentos).toHaveLength(3);
    expect(agenda.cobrancas[0]).toEqual({ id: 'c1', agendamento: H1, servico: 'Coloração', valorCentavos: 16_000, situacao: 'pendente' });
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

  it('um item ruim não derruba a lista: só ele sai', () => {
    const agenda = lerAgenda({
      ...RESPOSTA,
      agendamentos: [...RESPOSTA.agendamentos, { id: 'x', servico: 'Corte', inicio: 'amanhã', fim: 'depois', situacao: 'marcado' }],
      cobrancas: [...RESPOSTA.cobrancas, { id: 'y', servico: 'Corte', valor_centavos: 'muito', situacao: 'paga' }],
    })!;
    expect(agenda.agendamentos.map((h) => h.id)).toEqual([H1, H2, H3]);
    expect(agenda.cobrancas.map((c) => c.id)).toEqual(['c1', 'c2', 'c3', 'c4']);
  });
});

// --- Linhas, valores e datas ---

describe('linhas da agenda', () => {
  it('cada horário leva as suas cobranças; cancelado e pago vem primeiro; avulsas no fim', () => {
    const linhas = linhasDaAgenda(AGENDA);
    expect(linhas.map((l) => (l.tipo === 'horario' ? l.horario.id : l.cobranca.id))).toEqual([H2, H3, H1, 'c3', 'c4']);
    const corte = linhas[0];
    expect(corte).toMatchObject({ tipo: 'horario', devolver: 8_000 });
    expect(corte.tipo === 'horario' && corte.cobrancas.map((c) => c.id)).toEqual(['c2']);
    expect(totalADevolver(linhas)).toBe(8_000);
  });

  it('horário marcado com cobrança paga, ou cancelado com cobrança pendente ou cancelada, não tem nada a devolver', () => {
    const agenda: AgendaDaConversa = {
      disponivel: true,
      agendamentos: [
        { id: 'a', servico: 'Corte', inicio: '2026-12-10T10:00', fim: '2026-12-10T11:00', situacao: 'marcado' },
        { id: 'b', servico: 'Corte', inicio: '2026-12-11T10:00', fim: '2026-12-11T11:00', situacao: 'cancelado' },
      ],
      cobrancas: [
        { id: '1', agendamento: 'a', servico: 'Corte', valorCentavos: 4_500, situacao: 'paga' },
        { id: '2', agendamento: 'b', servico: 'Corte', valorCentavos: 4_500, situacao: 'pendente' },
        { id: '3', agendamento: 'b', servico: 'Corte', valorCentavos: 4_500, situacao: 'cancelada' },
      ],
    };
    expect(totalADevolver(linhasDaAgenda(agenda))).toBe(0);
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
    expect(html).toContain('Cobrança sem horário nesta lista');
    expect(html).toContain('aria-expanded="true"');
    // a contagem sai das linhas: 3 horários e 2 cobranças sem horário na lista
    expect(html).toContain('<span class="conta num">5</span>');
  });

  it('cobrança paga de horário cancelado salta aos olhos: no cabeçalho e na linha, com o valor', () => {
    const html = desenhar();
    expect(html).toMatch(/class="pilula neg a-devolver num">Devolver R\$\s80,00</);
    expect(html).toMatch(/<strong>Devolver R\$\s80,00 ao cliente\.<\/strong> O horário foi cancelado e a cobrança já estava paga\./);
    expect(html).toContain('data-devolver="true"');
    // ela vem antes das outras
    expect(html.indexOf('Corte feminino')).toBeLessThan(html.indexOf('Escova'));
  });

  it('sem nada a devolver, não há aviso de devolução', () => {
    const semDevolver = lerAgenda({ ...RESPOSTA, cobrancas: [RESPOSTA.cobrancas[0]] })!;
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

  it('uma conversa com horário marcado e cobrança pendente, uma com cobrança paga e uma a devolver', async () => {
    const servidor = criarServidorDeExemplo(0);
    const agendas = await Promise.all([1, 2, 3, 4, 5].map((n) => servidor.agendaDaConversa(conversa(n))));
    const casos = agendas.map((agenda) => {
      const linhas = linhasDaAgenda(agenda);
      return linhas.flatMap((l) => (l.tipo === 'horario' ? l.cobrancas.map((c) => `${l.horario.situacao}/${c.situacao}`) : []));
    });
    expect(casos).toContainEqual(['marcado/pendente']);
    expect(casos).toContainEqual(['marcado/paga']);
    expect(casos).toContainEqual(['cancelado/paga']);
    expect(agendas.filter((a) => totalADevolver(linhasDaAgenda(a)) > 0)).toHaveLength(1);
    // as outras não têm nada: a tela não mostra seção nenhuma
    expect(agendas.filter((a) => a.agendamentos.length === 0 && a.cobrancas.length === 0).length).toBeGreaterThan(0);
    for (const agenda of agendas) {
      expect(agenda.disponivel).toBe(true);
      for (const h of agenda.agendamentos) expect(lerHorario(h)).not.toBeNull();
    }
  });

  it('o que sai do exemplo passa pela mesma validação do servidor de verdade', async () => {
    const servidor = criarServidorDeExemplo(0);
    const agenda = await servidor.agendaDaConversa(conversa(1));
    const comoNoFio = {
      disponivel: agenda.disponivel,
      agendamentos: agenda.agendamentos,
      cobrancas: agenda.cobrancas.map(({ valorCentavos, ...c }) => ({ ...c, valor_centavos: valorCentavos })),
    };
    expect(lerAgenda(comoNoFio)).toEqual(agenda);
  });

  it('conversa inexistente (ou apagada) dá recusa, como o 404 do servidor', async () => {
    const servidor = criarServidorDeExemplo(0);
    await expect(servidor.agendaDaConversa('00000000-0000-4000-9000-999999999999')).rejects.toMatchObject({ tipo: 'recusado' });
    await expect(servidor.agendaDaConversa('__proto__')).rejects.toMatchObject({ tipo: 'recusado' });
    await servidor.excluirConversa(conversa(1));
    await expect(servidor.agendaDaConversa(conversa(1))).rejects.toMatchObject({ tipo: 'recusado' });
  });
});
