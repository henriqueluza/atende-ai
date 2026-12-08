// Servidor de verdade: cada chamada atravessa o preload e é feita pelo processo principal.
import { ehTexto, formatoDe } from './formatos';
import {
  ErroDoServidor,
  type AgendaDaConversa,
  type ArquivoDaConversa,
  type CobrancaDoCliente,
  type HorarioDoCliente,
  type SituacaoDaCobranca,
  type SituacaoDoHorario,
  type AutorDaMensagem,
  type Avaliacao,
  type Conversa,
  type MensagemDaConversa,
  type ResumoDaConversa,
  type SituacaoDaConversa,
  type DetalheDoDocumento,
  type Enderecos,
  type Documento,
  type RespostaDoAtendente,
  type ResultadoDeBusca,
  type Saude,
  type Servidor,
  type Situacao,
  type TipoDeArquivo,
  type TipoDeErro,
  type Visibilidade,
} from './tipos';

type Envelope<T> = { ok: true; dados: T } | { ok: false; erro: { tipo: TipoDeErro; mensagem: string } };

export interface Ponte {
  plataforma: string;
  chamar(metodo: string, argumento?: unknown): Promise<Envelope<unknown>>;
  enderecos(): Promise<Envelope<Enderecos>>;
  salvarEnderecos(novos: Enderecos): Promise<Envelope<Enderecos>>;
  /** Só os dois ids atravessam; o processo principal baixa, pergunta onde salvar e grava. */
  salvarArquivo(conversa: string, arquivo: string): Promise<Envelope<unknown>>;
}

export function abrir<T>(envelope: Envelope<T>): T {
  if (envelope.ok) return envelope.dados;
  throw new ErroDoServidor(envelope.erro.tipo, envelope.erro.mensagem);
}

const SITUACOES: Situacao[] = ['na_fila', 'extraindo', 'indexando', 'indexado', 'falhou'];

/** O que vem do servidor é conferido campo a campo: nada entra na tela só por estar no JSON. */
export function lerDocumento(bruto: unknown): Documento | null {
  if (typeof bruto !== 'object' || bruto === null) return null;
  const d = bruto as Record<string, unknown>;
  if (typeof d.id !== 'string' || typeof d.nome !== 'string') return null;
  if (d.visibilidade !== 'publico' && d.visibilidade !== 'interno') return null;
  const situacao = SITUACOES.includes(d.situacao as Situacao) ? (d.situacao as Situacao) : 'indexado';
  return {
    id: d.id,
    nome: d.nome,
    visibilidade: d.visibilidade,
    trechos: typeof d.trechos === 'number' ? d.trechos : null,
    situacao,
    formato: formatoDe(d.nome) ?? 'texto',
    criadoEm: typeof d.criado_em === 'string' ? d.criado_em : null,
    andamento: typeof d.andamento === 'string' ? d.andamento : undefined,
    erro: typeof d.erro === 'string' ? d.erro : undefined,
    ocr: d.ocr === true ? true : undefined,
    paginas: typeof d.paginas === 'number' ? d.paginas : undefined,
  };
}

function lerResultados(bruto: unknown): ResultadoDeBusca[] {
  if (!Array.isArray(bruto)) return [];
  return bruto.flatMap((item) => {
    const r = item as Record<string, unknown> | null;
    return r && typeof r.trecho === 'string' && typeof r.documento === 'string' && typeof r.score === 'number'
      ? [{ trecho: r.trecho, documento: r.documento, score: r.score }]
      : [];
  });
}

const AUTORES: AutorDaMensagem[] = ['cliente', 'agente', 'humano', 'sistema'];
const SITUACOES_DA_CONVERSA: SituacaoDaConversa[] = ['com_agente', 'aguardando_humano', 'com_humano'];

const objeto = (bruto: unknown) => (typeof bruto === 'object' && bruto !== null ? (bruto as Record<string, unknown>) : null);

export function lerMensagem(bruto: unknown): MensagemDaConversa | null {
  const m = objeto(bruto);
  if (!m || typeof m.texto !== 'string' || typeof m.criada_em !== 'string') return null;
  if (!AUTORES.includes(m.autor as AutorDaMensagem)) return null;
  return { autor: m.autor as AutorDaMensagem, texto: m.texto, criadaEm: m.criada_em, fontes: lerResultados(m.fontes) };
}

export function lerResumoDaConversa(bruto: unknown): ResumoDaConversa | null {
  const c = objeto(bruto);
  if (!c || typeof c.id !== 'string' || typeof c.telefone !== 'string') return null;
  if (!SITUACOES_DA_CONVERSA.includes(c.situacao as SituacaoDaConversa)) return null;
  if (typeof c.criada_em !== 'string' || typeof c.atualizada_em !== 'string') return null;
  const ultima = lerMensagem({ fontes: [], ...objeto(c.ultima_mensagem) });
  return {
    id: c.id,
    telefone: c.telefone,
    situacao: c.situacao as SituacaoDaConversa,
    criadaEm: c.criada_em,
    atualizadaEm: c.atualizada_em,
    mensagens: typeof c.mensagens === 'number' ? c.mensagens : 0,
    ultimaMensagem: ultima && { autor: ultima.autor, texto: ultima.texto, criadaEm: ultima.criadaEm },
  };
}

const TIPOS_DE_ARQUIVO: TipoDeArquivo[] = ['application/pdf', 'image/jpeg', 'image/png'];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function lerArquivo(bruto: unknown): ArquivoDaConversa | null {
  const a = objeto(bruto);
  if (!a || typeof a.id !== 'string' || !UUID.test(a.id)) return null;
  if (typeof a.nome !== 'string' || !a.nome || typeof a.criado_em !== 'string') return null;
  if (!TIPOS_DE_ARQUIVO.includes(a.tipo as TipoDeArquivo)) return null;
  if (typeof a.tamanho !== 'number' || !Number.isFinite(a.tamanho) || a.tamanho < 0) return null;
  return { id: a.id, nome: a.nome, tipo: a.tipo as TipoDeArquivo, tamanho: a.tamanho, criadoEm: a.criado_em };
}

export function lerConversa(bruto: unknown): Conversa | null {
  const c = objeto(bruto);
  const resumo = lerResumoDaConversa({ ...c, mensagens: 0 });
  if (!c || !resumo || !Array.isArray(c.mensagens)) return null;
  const { mensagens: _contagem, ultimaMensagem: _ultima, ...base } = resumo;
  return {
    ...base,
    mensagens: c.mensagens.flatMap((m) => lerMensagem(m) ?? []),
    // Servidor de versão anterior não manda o campo: é o mesmo que nenhum arquivo.
    arquivos: Array.isArray(c.arquivos) ? c.arquivos.flatMap((a) => lerArquivo(a) ?? []) : [],
  };
}

const SITUACOES_DO_HORARIO: SituacaoDoHorario[] = ['marcado', 'cancelado'];
const SITUACOES_DA_COBRANCA: SituacaoDaCobranca[] = ['pendente', 'paga', 'cancelada'];
/** Como o servidor MCP devolve: AAAA-MM-DDTHH:MM, no fuso do negócio, sem segundos nem fuso. */
const HORARIO = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/;
const LIMITE_DO_ID = 100;
const LIMITE_DO_SERVICO = 120;
/** Teto de sanidade para uma cobrança (R$ 1 milhão): acima disso, é dado corrompido. */
const VALOR_MAXIMO_CENTAVOS = 100_000_000;

/** Um horário de relógio que existe de verdade (sem 31 de fevereiro nem 25h). */
export function horarioValido(texto: unknown): texto is string {
  if (typeof texto !== 'string') return false;
  const partes = HORARIO.exec(texto);
  if (!partes) return false;
  const [ano, mes, dia, hora, minuto] = partes.slice(1).map(Number);
  const data = new Date(Date.UTC(ano, mes - 1, dia));
  return data.getUTCMonth() === mes - 1 && data.getUTCDate() === dia && hora < 24 && minuto < 60;
}

const idValido = (valor: unknown): valor is string =>
  typeof valor === 'string' && valor.length > 0 && valor.length <= LIMITE_DO_ID;
const servicoValido = (valor: unknown): valor is string =>
  typeof valor === 'string' && valor.trim().length > 0 && valor.length <= LIMITE_DO_SERVICO;

export function lerHorario(bruto: unknown): HorarioDoCliente | null {
  const h = objeto(bruto);
  if (!h || !idValido(h.id) || !servicoValido(h.servico)) return null;
  if (!horarioValido(h.inicio) || !horarioValido(h.fim) || h.fim < h.inicio) return null;
  if (!SITUACOES_DO_HORARIO.includes(h.situacao as SituacaoDoHorario)) return null;
  return { id: h.id, servico: h.servico, inicio: h.inicio, fim: h.fim, situacao: h.situacao as SituacaoDoHorario };
}

/** Só os campos do contrato: o que mais vier (um código de pagamento, por exemplo) fica de fora. */
export function lerCobranca(bruto: unknown): CobrancaDoCliente | null {
  const c = objeto(bruto);
  if (!c || !idValido(c.id) || !servicoValido(c.servico)) return null;
  if (c.agendamento !== undefined && c.agendamento !== null && !idValido(c.agendamento)) return null;
  const valor = c.valor_centavos;
  if (typeof valor !== 'number' || !Number.isSafeInteger(valor) || valor < 0 || valor > VALOR_MAXIMO_CENTAVOS) return null;
  if (!SITUACOES_DA_COBRANCA.includes(c.situacao as SituacaoDaCobranca)) return null;
  return {
    id: c.id,
    agendamento: typeof c.agendamento === 'string' ? c.agendamento : null,
    servico: c.servico,
    valorCentavos: valor,
    situacao: c.situacao as SituacaoDaCobranca,
    // Campos que cresceram no contrato: fora dele (ou ausentes, em servidor antigo) viram null,
    // sem descartar a cobrança. null nunca é lido como "cancelado".
    inicio: horarioValido(c.inicio) ? c.inicio : null,
    agendamentoSituacao: SITUACOES_DO_HORARIO.includes(c.agendamento_situacao as SituacaoDoHorario)
      ? (c.agendamento_situacao as SituacaoDoHorario)
      : null,
  };
}

/** Teto de cada lista da agenda: mais que isso numa conversa é dado corrompido ou abuso, e travaria a tela. */
export const LIMITE_DA_LISTA_DA_AGENDA = 200;

/** Lê item a item, descarta o que está fora do contrato e o id repetido (fica o primeiro), e para no teto. */
function lerLista<T extends { id: string }>(brutos: unknown[], ler: (bruto: unknown) => T | null): T[] {
  const vistos = new Set<string>();
  const lidos: T[] = [];
  for (const bruto of brutos) {
    if (lidos.length >= LIMITE_DA_LISTA_DA_AGENDA) break;
    const item = ler(bruto);
    if (!item || vistos.has(item.id)) continue;
    vistos.add(item.id);
    lidos.push(item);
  }
  return lidos;
}

/**
 * A resposta de GET /conversas/{id}/agenda. Sem `disponivel` booleano ou sem as duas listas, a
 * resposta inteira está fora do contrato (null). Item fora do contrato é descartado sozinho, assim
 * como id repetido; cada lista para em LIMITE_DA_LISTA_DA_AGENDA itens.
 * Com `disponivel: false`, nada das listas é aproveitado: a tela não mostra dado que não deveria vir.
 */
export function lerAgenda(bruto: unknown): AgendaDaConversa | null {
  const a = objeto(bruto);
  if (!a || typeof a.disponivel !== 'boolean') return null;
  if (!Array.isArray(a.agendamentos) || !Array.isArray(a.cobrancas)) return null;
  if (!a.disponivel) return { disponivel: false, agendamentos: [], cobrancas: [] };
  return {
    disponivel: true,
    agendamentos: lerLista(a.agendamentos, lerHorario),
    cobrancas: lerLista(a.cobrancas, lerCobranca),
  };
}

const foraDoContrato = () => new ErroDoServidor('erro', 'O servidor respondeu fora do contrato.');

export function criarServidorReal(ponte: Ponte): Servidor {
  const chamar = async <T>(metodo: string, argumento?: unknown) =>
    abrir(await ponte.chamar(metodo, argumento)) as T;

  return {
    saude: () => chamar<Saude>('saude'),

    async listarDocumentos() {
      const lista = await chamar<unknown[]>('listarDocumentos');
      return lista.flatMap((item) => lerDocumento(item) ?? []);
    },

    async enviarDocumento(novo) {
      const formato = formatoDe(novo.nome);
      if (!formato) throw new ErroDoServidor('recusado', 'Formato de arquivo não aceito.');
      if (!ehTexto(formato)) {
        if (!novo.arquivo) throw new ErroDoServidor('invalido', 'Arquivo ausente.');
        await chamar('enviarArquivo', {
          nome: novo.nome,
          visibilidade: novo.visibilidade,
          bytes: await novo.arquivo.arrayBuffer(),
        });
        return;
      }
      if (novo.conteudo === null) throw new ErroDoServidor('invalido', 'Conteúdo ausente.');
      await chamar('enviarDocumento', {
        nome: novo.nome,
        conteudo: novo.conteudo,
        visibilidade: novo.visibilidade,
      });
    },

    async excluirDocumento(id) {
      await chamar('excluirDocumento', id);
    },

    async alterarVisibilidade(id: string, visibilidade: Visibilidade) {
      await chamar('alterarVisibilidade', { id, visibilidade });
    },

    async detalharDocumento(id) {
      const bruto = await chamar<Record<string, unknown>>('detalharDocumento', id);
      const documento = lerDocumento(bruto?.documento);
      if (!documento) throw new ErroDoServidor('erro', 'O servidor respondeu fora do contrato.');
      return {
        documento,
        trechos: Array.isArray(bruto.trechos) ? (bruto.trechos as DetalheDoDocumento['trechos']) : [],
        passos: Array.isArray(bruto.passos) ? (bruto.passos as DetalheDoDocumento['passos']) : [],
      };
    },

    async buscar(pedido) {
      return lerResultados(await chamar('buscar', pedido));
    },

    async perguntarAoAtendente(pergunta) {
      const bruto = await chamar<Record<string, unknown>>('perguntarAoAtendente', { pergunta });
      if (typeof bruto?.texto !== 'string') {
        throw new ErroDoServidor('erro', 'O servidor respondeu fora do contrato.');
      }
      const fontes = lerResultados(bruto.fontes);
      const respondeu = typeof bruto.respondeu === 'boolean' ? bruto.respondeu : fontes.length > 0;
      return { texto: bruto.texto, fontes, respondeu } satisfies RespostaDoAtendente;
    },

    async listarConversas() {
      const lista = await chamar<unknown[]>('listarConversas');
      return lista.flatMap((item) => lerResumoDaConversa(item) ?? []);
    },

    async detalharConversa(id) {
      const conversa = lerConversa(await chamar('detalharConversa', id));
      if (!conversa) throw foraDoContrato();
      return conversa;
    },

    async enviarMensagem(id, texto) {
      const criada = lerMensagem(await chamar('enviarMensagem', { id, texto }));
      if (!criada) throw foraDoContrato();
      return criada;
    },

    async devolverConversa(id) {
      const resumo = lerResumoDaConversa(await chamar('devolverConversa', id));
      if (!resumo) throw foraDoContrato();
      return resumo;
    },

    async excluirConversa(id) {
      await chamar('excluirConversa', id);
    },

    async salvarArquivo(conversa, arquivo) {
      // O processo principal confere de novo; aqui só evita um pedido que já se sabe inválido.
      if (!UUID.test(conversa) || !UUID.test(arquivo)) {
        throw new ErroDoServidor('invalido', 'Identificador de arquivo inválido.');
      }
      const dados = objeto(abrir(await ponte.salvarArquivo(conversa, arquivo)));
      if (dados?.salvo === true && typeof dados.nome === 'string') return { situacao: 'salvo', nome: dados.nome };
      if (dados?.salvo === false) return { situacao: 'cancelado' };
      throw foraDoContrato();
    },

    async agendaDaConversa(id) {
      // O processo principal confere de novo; aqui só evita um pedido que já se sabe inválido.
      if (!UUID.test(id)) throw new ErroDoServidor('invalido', 'Identificador de conversa inválido.');
      const agenda = lerAgenda(await chamar('agendaDaConversa', id));
      if (!agenda) throw foraDoContrato();
      return agenda;
    },

    async avaliacao() {
      const bruto = await chamar<Partial<Avaliacao>>('avaliacao');
      return {
        k: typeof bruto?.k === 'number' ? bruto.k : 3,
        execucoes: Array.isArray(bruto?.execucoes) ? bruto.execucoes : [],
        perguntas: Array.isArray(bruto?.perguntas) ? bruto.perguntas : [],
      };
    },

    async rodarAvaliacao() {
      await chamar('rodarAvaliacao');
    },
  };
}
