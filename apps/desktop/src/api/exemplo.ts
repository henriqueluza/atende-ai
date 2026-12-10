// Servidor de exemplo, em memória: o acervo de um salão fictício (o mesmo dos arquivos em exemplos/).
// Serve para ver todas as telas sem subir o Docker e para as funções que o servidor ainda não tem.
// Nada aqui é digitado duas vezes: contagens e totais saem sempre das linhas abaixo.

import { ehTexto, formatoDe } from './formatos';
import {
  ErroDoServidor,
  type AgendaDaConversa,
  type ArquivoDaConversa,
  type Avaliacao,
  type Conversa,
  type MensagemDaConversa,
  type ResumoDaConversa,
  type DetalheDoDocumento,
  type Documento,
  type ModoDeBusca,
  type PassoDoProcessamento,
  type ResultadoDeBusca,
  type Servidor,
  type Visibilidade,
} from './tipos';

interface Registro {
  documento: Documento;
  trechos: { texto: string; pagina?: number }[];
}

const SCORE_MINIMO = 0.2; // mesmo corte do agente (services/agent/agent/atendente.py)
export const SEM_RESPOSTA = 'Não encontrei essa informação no acervo.';

function registro(
  numero: number,
  dados: Omit<Documento, 'id' | 'trechos' | 'formato'>,
  trechos: Registro['trechos'],
): Registro {
  const id = `00000000-0000-4000-8000-${String(numero).padStart(12, '0')}`;
  return {
    documento: {
      ...dados,
      id,
      formato: formatoDe(dados.nome) ?? 'texto',
      trechos: dados.situacao === 'indexado' ? trechos.length : null,
    },
    trechos,
  };
}

function acervoInicial(): Registro[] {
  return [
    registro(1, { nome: 'faq-salao.md', visibilidade: 'publico', situacao: 'indexado', criadoEm: '2026-11-12T14:05:00-03:00' }, [
      { texto: 'Horário de funcionamento\nAbrimos de terça a sábado, das 9h às 19h. Fechamos aos domingos, segundas e feriados.' },
      { texto: 'Endereço e estacionamento\nEstamos na Rua das Acácias, 120, no Centro. Há estacionamento gratuito para clientes nos fundos.' },
      { texto: 'Agendamento\nAtendemos com hora marcada. O agendamento é feito pelo WhatsApp ou no balcão. Encaixes dependem da agenda do dia.' },
      { texto: 'Formas de pagamento\nAceitamos Pix, dinheiro e cartão de débito ou crédito. Parcelamos em até 3 vezes sem juros para valores acima de R$ 150.' },
      { texto: 'Cancelamento e atraso\nCancelamentos devem ser avisados com 4 horas de antecedência. A tolerância para atraso é de 15 minutos.' },
      { texto: 'Preços\nCorte feminino: R$ 80. Corte masculino: R$ 45. Escova: R$ 50. Coloração: a partir de R$ 160.' },
    ]),
    registro(2, { nome: 'tabela-de-precos-2026.pdf', visibilidade: 'publico', situacao: 'indexado', criadoEm: '2026-11-14T09:40:00-03:00', paginas: 2 }, [
      { pagina: 1, texto: 'Cabelo\nCorte feminino R$ 80. Corte masculino R$ 45. Corte infantil (até 10 anos) R$ 35. Escova R$ 50. Hidratação R$ 70.' },
      { pagina: 1, texto: 'Coloração e química\nColoração a partir de R$ 160. Mechas a partir de R$ 280. Progressiva a partir de R$ 220. O valor final depende do comprimento.' },
      { pagina: 2, texto: 'Unhas\nManicure R$ 35. Pedicure R$ 40. Manicure e pedicure juntas R$ 68. Esmaltação em gel R$ 90.' },
      { pagina: 2, texto: 'Pacotes\nDia da noiva (cabelo, maquiagem e unhas) R$ 520, com teste incluso. Pacote de 4 escovas no mês R$ 170.' },
    ]),
    registro(3, { nome: 'politica-de-cancelamento.md', visibilidade: 'publico', situacao: 'indexado', criadoEm: '2026-11-14T09:52:00-03:00' }, [
      { texto: 'Remarcação\nVocê pode remarcar sem custo até 4 horas antes do horário. Depois disso, a remarcação depende de vaga na agenda.' },
      { texto: 'Falta sem aviso\nDepois de duas faltas sem aviso, novos agendamentos passam a exigir um sinal de 30% por Pix.' },
      { texto: 'Devolução do sinal\nO sinal é devolvido integralmente quando o cancelamento é avisado com 4 horas de antecedência.' },
    ]),
    registro(4, { nome: 'quadro-de-servicos.jpg', visibilidade: 'publico', situacao: 'indexado', criadoEm: '2026-11-17T16:21:00-03:00', ocr: true, paginas: 1 }, [
      { pagina: 1, texto: 'Sobrancelha\nDesign de sobrancelha R$ 40. Design com henna R$ 55. Buço R$ 20.' },
      { pagina: 1, texto: 'Maquiagem\nMaquiagem social R$ 130. Maquiagem para noivas R$ 260, com teste agendado à parte.' },
    ]),
    registro(5, { nome: 'custos-internos.md', visibilidade: 'interno', situacao: 'indexado', criadoEm: '2026-11-12T14:11:00-03:00' }, [
      { texto: 'Margem por serviço\nCorte feminino: custo de R$ 22 e margem de 72%. Coloração: custo de R$ 95 e margem de 41%.' },
      { texto: 'Comissão da equipe\nCabeleireiros recebem 40% de comissão sobre o valor do serviço.' },
    ]),
    registro(6, { nome: 'escala-da-equipe-novembro.pdf', visibilidade: 'interno', situacao: 'extraindo', criadoEm: '2026-11-22T08:47:00-03:00', ocr: true, paginas: 3, andamento: 'Lendo a página 2 de 3' }, []),
    registro(7, { nome: 'contrato-fornecedor-tintas.pdf', visibilidade: 'interno', situacao: 'falhou', criadoEm: '2026-11-21T18:02:00-03:00', erro: 'O PDF está protegido por senha. Envie uma cópia sem senha.' }, []),
    registro(8, { nome: 'promocoes-de-dezembro.txt', visibilidade: 'publico', situacao: 'na_fila', criadoEm: '2026-11-22T08:49:00-03:00' }, []),
  ];
}

const HORA = 3_600_000;
const JANELA_DO_WHATSAPP = 24 * HORA; // o WhatsApp só aceita resposta livre até 24h depois da última mensagem do cliente
const AVISO_DE_PRIVACIDADE =
  'Oi! Eu sou o atendente virtual do Salão Bela Vista. Guardamos esta conversa só para atender você; para apagá-la, é só pedir aqui.';
const AVISO_DE_TRANSFERENCIA = 'Conversa transferida para a equipe. Alguém responde por aqui em breve.';

const FONTE_HORARIO = {
  documento: 'faq-salao.md',
  trecho: 'Horário de funcionamento\nAbrimos de terça a sábado, das 9h às 19h. Fechamos aos domingos, segundas e feriados.',
  score: 0.82,
};
const FONTE_PRECOS = {
  documento: 'tabela-de-precos-2026.pdf',
  trecho: 'Coloração e química\nColoração a partir de R$ 160. Mechas a partir de R$ 280. Progressiva a partir de R$ 220. O valor final depende do comprimento.',
  score: 0.77,
};
const FONTE_SINAL = {
  documento: 'politica-de-cancelamento.md',
  trecho: 'Falta sem aviso\nDepois de duas faltas sem aviso, novos agendamentos passam a exigir um sinal de 30% por Pix.',
  score: 0.64,
};

/** Conversas fictícias do salão. Os horários são relativos ao "agora" do servidor, para a janela de 24h fazer sentido. */
function conversasIniciais(agora: number): Conversa[] {
  type Linha = [MensagemDaConversa['autor'], string, number, MensagemDaConversa['fontes']?];
  type Anexo = [nome: string, tipo: ArquivoDaConversa['tipo'], tamanho: number, atras: number];
  const montar = (
    numero: number,
    telefone: string,
    situacao: Conversa['situacao'],
    linhas: Linha[],
    anexos: Anexo[] = [],
  ): Conversa => {
    const mensagens = linhas.map(([autor, texto, atras, fontes]) => ({
      autor,
      texto,
      criadaEm: new Date(agora - atras).toISOString(),
      fontes: fontes ?? [],
    }));
    return {
      id: `00000000-0000-4000-9000-${String(numero).padStart(12, '0')}`,
      telefone,
      situacao,
      criadaEm: mensagens[0].criadaEm,
      atualizadaEm: mensagens.at(-1)!.criadaEm,
      mensagens,
      arquivos: anexos.map(([nome, tipo, tamanho, atras], i) => ({
        id: `00000000-0000-4000-a${String(numero).padStart(3, '0')}-${String(i + 1).padStart(12, '0')}`,
        nome,
        tipo,
        tamanho,
        criadoEm: new Date(agora - atras).toISOString(),
      })),
    };
  };
  const min = 60_000;
  return [
    montar(1, '•••••••••4821', 'aguardando_humano', [
      ['sistema', AVISO_DE_PRIVACIDADE, 40 * min],
      ['cliente', 'Boa tarde! Tenho coloração marcada para sábado, mas preciso passar para quinta. Dá?', 38 * min],
      ['agente', 'Boa tarde! Não consigo mexer na agenda por aqui. Posso passar para a equipe? Enquanto isso, a coloração começa em R$ 160 e o valor final depende do comprimento.', 37 * min, [FONTE_PRECOS]],
      ['cliente', 'Pode sim. E se eu remarcar, perco o sinal que já paguei?', 36 * min],
      ['sistema', AVISO_DE_TRANSFERENCIA, 36 * min],
      // Como o serviço do atendente registra um arquivo recebido: o nome saneado e a legenda.
      ['cliente', '(enviou um arquivo: comprovante-do-sinal.pdf) Este é o comprovante do Pix do sinal.', 12 * min],
      ['cliente', '(enviou um arquivo: referencia-da-cor.jpg) E a cor que eu quero.', 11 * min],
      ['cliente', 'Alguém me responde?\nMinha coloração é às 10h de sábado.', 9 * min],
    ], [
      ['comprovante-do-sinal.pdf', 'application/pdf', 186_412, 12 * min],
      ['referencia-da-cor.jpg', 'image/jpeg', 1_482_115, 11 * min],
    ]),
    montar(2, '•••••••••0377', 'aguardando_humano', [
      ['sistema', AVISO_DE_PRIVACIDADE, 3 * HORA],
      ['cliente', 'Vocês fazem o dia da noiva para 3 pessoas no mesmo horário? Seria em janeiro.', 3 * HORA - 2 * min],
      ['sistema', AVISO_DE_TRANSFERENCIA, 3 * HORA - 3 * min],
    ]),
    montar(3, '•••••••••9150', 'com_humano', [
      ['sistema', AVISO_DE_PRIVACIDADE, 5 * HORA],
      ['cliente', 'Tenho alergia a amônia. Vocês têm tinta sem amônia?', 5 * HORA - 2 * min],
      ['sistema', AVISO_DE_TRANSFERENCIA, 5 * HORA - 3 * min],
      ['humano', 'Oi, Camila! Aqui é a Renata, do salão. Temos sim, uma linha sem amônia. Posso te encaixar para um teste de mecha na quarta?', 4.5 * HORA],
      ['cliente', 'Pode! De manhã é melhor para mim 🙏', 4.4 * HORA],
    ]),
    montar(4, '•••••••••6632', 'com_agente', [
      ['sistema', AVISO_DE_PRIVACIDADE, 70 * min],
      ['cliente', 'Que horas vocês abrem amanhã?', 68 * min],
      ['agente', 'Abrimos de terça a sábado, das 9h às 19h. Fechamos aos domingos, segundas e feriados.', 68 * min, [FONTE_HORARIO]],
      ['cliente', 'Obrigada!', 66 * min],
    ]),
    montar(5, '•••••••••1204', 'com_agente', [
      ['sistema', AVISO_DE_PRIVACIDADE, 50 * HORA],
      ['cliente', 'Se eu faltar duas vezes eu preciso pagar sinal?', 50 * HORA - 2 * min],
      ['agente', 'Sim. Depois de duas faltas sem aviso, novos agendamentos passam a exigir um sinal de 30% por Pix.', 50 * HORA - 3 * min, [FONTE_SINAL]],
      ['cliente', 'Entendi, vou avisar com antecedência então.', 49 * HORA],
    ]),
  ];
}

/**
 * "AAAA-MM-DDTHH:MM" do próximo dia da semana pedido (0 = domingo), como o servidor MCP devolve.
 * Com `semanas` negativo, o da semana anterior: um horário que já passou.
 */
function proximo(agora: number, diaDaSemana: number, hora: number, minuto = 0, semanas = 0): string {
  const dia = new Date(agora);
  dia.setDate(dia.getDate() + (((diaDaSemana - dia.getDay() + 7) % 7) || 7) + 7 * semanas);
  const dois = (n: number) => String(n).padStart(2, '0');
  return `${dia.getFullYear()}-${dois(dia.getMonth() + 1)}-${dois(dia.getDate())}T${dois(hora)}:${dois(minuto)}`;
}

/**
 * Horários e cobranças do salão, por conversa, como o servidor manda: a lista de horários só traz
 * os futuros e marcados; o horário cancelado ou que já passou só aparece pela cobrança (com o
 * início e a situação dele). Uma conversa com horário marcado e cobrança pendente (e uma cobrança
 * paga de um horário que já passou), uma com cobrança paga e uma com o horário cancelado depois
 * de pago (a equipe precisa devolver). As outras não têm nada: a tela não mostra seção nenhuma.
 */
function agendasIniciais(agora: number): Record<string, AgendaDaConversa> {
  const conversa = (numero: number) => `00000000-0000-4000-9000-${String(numero).padStart(12, '0')}`;
  const horario = (numero: number) => `00000000-0000-4000-b000-${String(numero).padStart(12, '0')}`;
  const cobranca = (numero: number) => `00000000-0000-4000-c000-${String(numero).padStart(12, '0')}`;
  const SABADO = 6;
  const QUARTA = 3;
  const SEXTA = 5;
  const coloracao = proximo(agora, SABADO, 10);
  const mecha = proximo(agora, QUARTA, 9, 30);
  const escovaPassada = proximo(agora, SABADO, 14, 0, -2);
  const corteCancelado = proximo(agora, SEXTA, 15);
  return {
    // A cliente da coloração de sábado: o sinal já foi pago.
    [conversa(1)]: {
      disponivel: true,
      agendamentos: [{ id: horario(1), servico: 'Coloração', inicio: coloracao, fim: proximo(agora, SABADO, 12), situacao: 'marcado' }],
      cobrancas: [
        { id: cobranca(1), agendamento: horario(1), servico: 'Coloração', valorCentavos: 16_000, situacao: 'paga', inicio: coloracao, agendamentoSituacao: 'marcado' },
      ],
    },
    // O teste de mecha sem amônia, marcado pela equipe e ainda não pago; e a escova de duas semanas atrás, paga.
    [conversa(3)]: {
      disponivel: true,
      agendamentos: [{ id: horario(2), servico: 'Teste de mecha', inicio: mecha, fim: proximo(agora, QUARTA, 10), situacao: 'marcado' }],
      cobrancas: [
        { id: cobranca(2), agendamento: horario(2), servico: 'Teste de mecha', valorCentavos: 2_500, situacao: 'pendente', inicio: mecha, agendamentoSituacao: 'marcado' },
        { id: cobranca(4), agendamento: horario(4), servico: 'Escova', valorCentavos: 5_000, situacao: 'paga', inicio: escovaPassada, agendamentoSituacao: 'marcado' },
      ],
    },
    // Pagou o corte e depois cancelou: o horário saiu da lista e o dinheiro precisa ser devolvido.
    [conversa(5)]: {
      disponivel: true,
      agendamentos: [],
      cobrancas: [
        { id: cobranca(3), agendamento: horario(3), servico: 'Corte feminino', valorCentavos: 8_000, situacao: 'paga', inicio: corteCancelado, agendamentoSituacao: 'cancelado' },
      ],
    },
  };
}

const resumoDe = (c: Conversa): ResumoDaConversa => {
  const ultima = c.mensagens.at(-1);
  return {
    id: c.id,
    telefone: c.telefone,
    situacao: c.situacao,
    criadaEm: c.criadaEm,
    atualizadaEm: c.atualizadaEm,
    mensagens: c.mensagens.length,
    ultimaMensagem: ultima ? { autor: ultima.autor, texto: ultima.texto, criadaEm: ultima.criadaEm } : null,
  };
};

/** As que aguardam uma pessoa primeiro, depois as mais recentes (a ordem do serviço do atendente). */
const ordenar = (lista: ResumoDaConversa[]) =>
  [...lista].sort(
    (a, b) =>
      Number(b.situacao === 'aguardando_humano') - Number(a.situacao === 'aguardando_humano') ||
      b.atualizadaEm.localeCompare(a.atualizadaEm),
  );

const PARADAS = new Set('a o e de da do das dos em no na nos nas um uma para por com que qual quais como é ser são tem têm vocês voces os as ao à se'.split(' '));

// Um embedding de verdade aproxima "abrem" de "funcionamento". O exemplo imita isso com uma
// lista curta de sinônimos e cortando as palavras no radical.
const SINONIMOS: Record<string, string> = {
  abrem: 'funcionamento',
  abre: 'funcionamento',
  aberto: 'funcionamento',
  fecham: 'funcionamento',
  custa: 'preco',
  custam: 'preco',
  valor: 'preco',
  marcar: 'agendamento',
  agendar: 'agendamento',
  desmarcar: 'cancelamento',
  cancelar: 'cancelamento',
  fica: 'endereco',
};

function normalizar(texto: string): string[] {
  return texto
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .split(/[^a-z0-9$]+/)
    .filter((palavra) => palavra.length > 1 && !PARADAS.has(palavra));
}

/** As palavras que contam de um texto, sem acento, já reduzidas ao radical. */
export function palavras(texto: string): string[] {
  return normalizar(texto).map((palavra) => (/^\d/.test(palavra) ? palavra : palavra.slice(0, 4)));
}

/** A pergunta ganha os sinônimos; os trechos ficam como estão. */
function termosDaPergunta(pergunta: string): string[] {
  const normais = normalizar(pergunta);
  const extras = normais.flatMap((palavra) => (SINONIMOS[palavra] ? [SINONIMOS[palavra]] : []));
  return palavras([...normais, ...extras].join(' '));
}

/** Semelhança por palavras em comum (cosseno sobre conjuntos): o que o embedder falso faz. */
function semelhanca(pergunta: string[], trecho: string[]): number {
  const a = new Set(pergunta);
  const b = new Set(trecho);
  if (!a.size || !b.size) return 0;
  let comuns = 0;
  for (const palavra of a) if (b.has(palavra)) comuns += 1;
  return comuns / Math.sqrt(a.size * b.size);
}

/** Na busca por palavras-chave só conta quanto da pergunta aparece no trecho. */
function cobertura(pergunta: string[], trecho: string[]): number {
  const b = new Set(trecho);
  const unicas = [...new Set(pergunta)];
  return unicas.length ? unicas.filter((palavra) => b.has(palavra)).length / unicas.length : 0;
}

function pontuar(modo: ModoDeBusca, pergunta: string[], trecho: string[]): number {
  if (modo === 'semantica') return semelhanca(pergunta, trecho);
  if (modo === 'palavras') return cobertura(pergunta, trecho);
  return (semelhanca(pergunta, trecho) + cobertura(pergunta, trecho)) / 2;
}

function passosDe(d: Documento): PassoDoProcessamento[] {
  const leitura = d.formato === 'imagem' || d.ocr ? 'Leitura do texto (OCR)' : 'Extração do texto';
  const nomes = ['Arquivo recebido', leitura, 'Divisão em trechos', 'Indexação para a busca'];
  const ateOnde = { na_fila: 1, extraindo: 1, indexando: 3, indexado: 4, falhou: 1 }[d.situacao];
  return nomes.map((nome, indice) => {
    if (indice < ateOnde) {
      const detalhe = indice === 2 && d.trechos !== null ? `${d.trechos} trechos` : undefined;
      return { nome, estado: 'feito', detalhe, quando: indice === 0 ? (d.criadoEm ?? undefined) : undefined };
    }
    if (indice === ateOnde && d.situacao === 'falhou') return { nome, estado: 'falhou', detalhe: d.erro };
    if (indice === ateOnde && d.situacao !== 'na_fila') return { nome, estado: 'em_andamento', detalhe: d.andamento };
    return { nome, estado: 'pendente', detalhe: indice === ateOnde ? 'Aguardando a vez na fila' : undefined };
  });
}

const AVALIACAO: Avaliacao = (() => {
  const k = 3;
  const perguntas = [
    ['Que horas vocês abrem?', 'faq-salao.md', 1],
    ['Vocês abrem no domingo?', 'faq-salao.md', 1],
    ['Onde fica o salão?', 'faq-salao.md', 1],
    ['Tem estacionamento?', 'faq-salao.md', 1],
    ['Como faço para marcar um horário?', 'faq-salao.md', 2],
    ['Posso pagar com Pix?', 'faq-salao.md', 1],
    ['Dá para parcelar a coloração?', 'faq-salao.md', 4, 'tabela-de-precos-2026.pdf'],
    ['Quanto custa o corte feminino?', 'tabela-de-precos-2026.pdf', 1],
    ['Qual o preço do corte para criança?', 'tabela-de-precos-2026.pdf', 1],
    ['Quanto fica mão e pé juntos?', 'tabela-de-precos-2026.pdf', 5, 'faq-salao.md'],
    ['Vocês fazem progressiva?', 'tabela-de-precos-2026.pdf', 1],
    ['Tem pacote para noiva?', 'tabela-de-precos-2026.pdf', 2],
    ['Quanto custa a esmaltação em gel?', 'tabela-de-precos-2026.pdf', 1],
    ['Até quando posso desmarcar?', 'politica-de-cancelamento.md', 1],
    ['Me atrasei 10 minutos, perco o horário?', 'faq-salao.md', null, 'politica-de-cancelamento.md'],
    ['Preciso pagar sinal para agendar?', 'politica-de-cancelamento.md', 1],
    ['Devolvem o sinal se eu cancelar?', 'politica-de-cancelamento.md', 1],
    ['O que acontece se eu faltar?', 'politica-de-cancelamento.md', 2],
    ['Fazem sobrancelha com henna?', 'quadro-de-servicos.jpg', 1],
    ['Quanto é para tirar o buço?', 'quadro-de-servicos.jpg', 6, 'tabela-de-precos-2026.pdf'],
    ['Quanto custa maquiagem para festa?', 'quadro-de-servicos.jpg', 4, 'tabela-de-precos-2026.pdf'],
    ['A maquiagem de noiva tem teste?', 'quadro-de-servicos.jpg', 2],
    ['Aceitam cartão de crédito?', 'faq-salao.md', 1],
    ['Atendem sem hora marcada?', 'faq-salao.md', 1],
  ] as const;
  const avaliadas = perguntas.map(([pergunta, esperado, posicao, primeiro]) => ({
    pergunta,
    esperado,
    posicao,
    primeiro: primeiro ?? esperado,
  }));
  const acertos = avaliadas.filter((p) => p.posicao !== null && p.posicao <= k).length;
  const mrr = avaliadas.reduce((soma, p) => soma + (p.posicao ? 1 / p.posicao : 0), 0) / avaliadas.length;
  const total = avaliadas.length;
  return {
    k,
    perguntas: avaliadas,
    execucoes: [
      { data: '2026-11-18T10:00:00-03:00', versao: '8d87d75', perguntas: total, acertos: 12, mrr: 0.41, nota: 'Etapa 1' },
      { data: '2026-11-19T10:00:00-03:00', versao: 'a41c0e2', perguntas: total, acertos: 12, mrr: 0.41 },
      { data: '2026-11-19T10:00:00-03:00', versao: 'c7f1b93', perguntas: total, acertos: 13, mrr: 0.44 },
      { data: '2026-11-20T10:00:00-03:00', versao: '2be6a10', perguntas: total, acertos: 16, mrr: 0.58, nota: 'Modelo de embedding real' },
      { data: '2026-11-20T10:00:00-03:00', versao: '5d0e7fa', perguntas: total, acertos: 16, mrr: 0.6 },
      { data: '2026-11-21T10:00:00-03:00', versao: '91ac3d4', perguntas: total, acertos: 15, mrr: 0.57 },
      { data: '2026-11-21T10:00:00-03:00', versao: 'e3b8c55', perguntas: total, acertos: 18, mrr: 0.69, nota: 'Busca híbrida' },
      { data: '2026-11-22T10:00:00-03:00', versao: 'f02d9a7', perguntas: total, acertos, mrr: Math.round(mrr * 100) / 100 },
    ],
  };
})();

export function criarServidorDeExemplo(espera = 380, agora: () => number = Date.now): Servidor {
  let acervo = acervoInicial();
  let conversas = conversasIniciais(agora());
  const agendas = agendasIniciais(agora());
  const conversa = (id: string) => {
    const encontrada = conversas.find((c) => c.id === id);
    if (!encontrada) throw new ErroDoServidor('recusado', 'Conversa não encontrada.');
    return encontrada;
  };
  let proximo = acervo.length + 1;
  let avaliacao = AVALIACAO;
  const pausa = () => new Promise((resolver) => setTimeout(resolver, espera));
  const achar = (id: string) => {
    const encontrado = acervo.find((r) => r.documento.id === id);
    if (!encontrado) throw new ErroDoServidor('recusado', 'Documento não encontrado.');
    return encontrado;
  };

  function buscarNoAcervo(pergunta: string, k: number, visibilidade: Visibilidade, modo: ModoDeBusca) {
    const termos = termosDaPergunta(pergunta);
    const resultados: ResultadoDeBusca[] = acervo
      .filter((r) => r.documento.situacao === 'indexado' && r.documento.visibilidade === visibilidade)
      .flatMap((r) =>
        r.trechos.map((t) => ({
          trecho: t.texto,
          documento: r.documento.nome,
          score: pontuar(modo, termos, palavras(t.texto)),
        })),
      );
    return resultados
      .filter((r) => r.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, k);
  }

  return {
    async saude() {
      await pausa();
      return { coreApi: 'no_ar', mcp: 'no_ar', agente: 'no_ar' };
    },

    async listarDocumentos() {
      await pausa();
      return acervo.map((r) => ({ ...r.documento }));
    },

    async enviarDocumento(novo) {
      await pausa();
      const formato = formatoDe(novo.nome);
      if (!formato) throw new ErroDoServidor('recusado', 'Formato de arquivo não aceito.');
      const texto = ehTexto(formato) ? (novo.conteudo ?? '') : '';
      if (ehTexto(formato) && !texto.trim()) {
        throw new ErroDoServidor('recusado', 'O documento não tem texto para indexar.');
      }
      // Um trecho por título, como o chunking do core-api (ADR 0002).
      const trechos = texto
        .split(/\n(?=#{1,6} )/)
        .map((parte) => parte.replace(/^#{1,6} /, '').trim())
        .filter(Boolean)
        .map((parte) => ({ texto: parte }));
      const novoRegistro = registro(
        proximo++,
        {
          nome: novo.nome,
          visibilidade: novo.visibilidade,
          // Texto indexa na hora. PDF e imagem entram na fila de extração.
          situacao: ehTexto(formato) ? 'indexado' : 'na_fila',
          criadoEm: new Date().toISOString(),
        },
        trechos,
      );
      // O nome é a identidade: reenviar substitui o anterior (regra atual do core-api).
      acervo = [novoRegistro, ...acervo.filter((r) => r.documento.nome !== novo.nome)];
    },

    async excluirDocumento(id) {
      await pausa();
      achar(id);
      acervo = acervo.filter((r) => r.documento.id !== id);
    },

    async alterarVisibilidade(id, visibilidade) {
      await pausa();
      achar(id).documento.visibilidade = visibilidade;
    },

    async detalharDocumento(id): Promise<DetalheDoDocumento> {
      await pausa();
      const { documento, trechos } = achar(id);
      return {
        documento: { ...documento },
        trechos: trechos.map((t, posicao) => ({ posicao, ...t })),
        passos: passosDe(documento),
      };
    },

    async buscar({ pergunta, k, visibilidade, modo }) {
      await pausa();
      return buscarNoAcervo(pergunta, k, visibilidade, modo);
    },

    async perguntarAoAtendente(pergunta) {
      await pausa();
      // O atendente só enxerga conteúdo público, sempre.
      const fontes = buscarNoAcervo(pergunta, 3, 'publico', 'hibrida').filter((f) => f.score >= SCORE_MINIMO);
      if (!fontes.length) return { texto: SEM_RESPOSTA, fontes: [], respondeu: false };
      const corpo = fontes[0].trecho.split('\n').slice(1).join(' ') || fontes[0].trecho;
      return { texto: corpo, fontes, respondeu: true };
    },

    async listarConversas() {
      await pausa();
      return ordenar(conversas.map(resumoDe));
    },

    async detalharConversa(id) {
      await pausa();
      const c = conversa(id);
      return {
        ...c,
        mensagens: c.mensagens.map((m) => ({ ...m, fontes: [...m.fontes] })),
        arquivos: c.arquivos.map((a) => ({ ...a })),
      };
    },

    async enviarMensagem(id, texto) {
      await pausa();
      const c = conversa(id);
      if (!texto.trim() || [...texto].length > 4096) {
        throw new ErroDoServidor('recusado', 'A mensagem precisa ter de 1 a 4096 caracteres.');
      }
      const ultimaDoCliente = c.mensagens.findLast((m) => m.autor === 'cliente');
      if (!ultimaDoCliente || agora() - new Date(ultimaDoCliente.criadaEm).getTime() > JANELA_DO_WHATSAPP) {
        throw new ErroDoServidor(
          'recusado',
          'O WhatsApp não aceitou a mensagem: já passaram 24 horas desde a última mensagem do cliente. Só é possível responder dentro desse prazo.',
        );
      }
      const criada: MensagemDaConversa = { autor: 'humano', texto, criadaEm: new Date(agora()).toISOString(), fontes: [] };
      c.mensagens.push(criada);
      c.situacao = 'com_humano';
      c.atualizadaEm = criada.criadaEm;
      return { ...criada };
    },

    async devolverConversa(id) {
      await pausa();
      const c = conversa(id);
      c.situacao = 'com_agente';
      return resumoDe(c);
    },

    async excluirConversa(id) {
      await pausa();
      conversa(id);
      conversas = conversas.filter((c) => c.id !== id);
      delete agendas[id];
    },

    async salvarArquivo(id, arquivo) {
      await pausa();
      if (!conversa(id).arquivos.some((a) => a.id === arquivo)) {
        throw new ErroDoServidor('recusado', 'Este arquivo não está mais no servidor. A conversa ou o arquivo pode ter sido apagado.');
      }
      // Não há conteúdo de verdade para gravar: a tela diz que é um arquivo de exemplo.
      return { situacao: 'exemplo' };
    },

    async agendaDaConversa(id) {
      await pausa();
      conversa(id);
      const agenda = Object.hasOwn(agendas, id) ? agendas[id] : undefined;
      if (!agenda) return { disponivel: true, agendamentos: [], cobrancas: [] };
      return {
        disponivel: true,
        agendamentos: agenda.agendamentos.map((h) => ({ ...h })),
        cobrancas: agenda.cobrancas.map((c) => ({ ...c })),
      };
    },

    async avaliacao() {
      await pausa();
      return avaliacao;
    },

    async rodarAvaliacao() {
      await pausa();
      const ultima = avaliacao.execucoes.at(-1)!;
      const nova = { ...ultima, data: new Date().toISOString(), versao: 'exemplo', nota: null };
      avaliacao = { ...avaliacao, execucoes: [...avaliacao.execucoes, nova] };
    },
  };
}
