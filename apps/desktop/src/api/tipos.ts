// O contrato entre a tela e o servidor (core-api e serviço do atendente).

export type Visibilidade = 'publico' | 'interno';
export type Situacao = 'na_fila' | 'extraindo' | 'indexando' | 'indexado' | 'falhou';
export type Formato = 'markdown' | 'texto' | 'pdf' | 'imagem';
export type ModoDeBusca = 'semantica' | 'hibrida' | 'palavras';
export type EstadoServico = 'no_ar' | 'fora_do_ar';

export interface Documento {
  id: string;
  nome: string;
  visibilidade: Visibilidade;
  /** null enquanto o documento não terminou de ser processado. */
  trechos: number | null;
  situacao: Situacao;
  formato: Formato;
  criadoEm: string | null;
  /** Andamento da leitura, por exemplo "Lendo a página 2 de 3". */
  andamento?: string;
  /** Motivo da falha, em palavras de quem usa. */
  erro?: string;
  /** O texto veio de leitura de imagem (OCR). */
  ocr?: boolean;
  paginas?: number;
}

export interface PassoDoProcessamento {
  nome: string;
  estado: 'feito' | 'em_andamento' | 'pendente' | 'falhou';
  detalhe?: string;
  quando?: string;
}

export interface DetalheDoDocumento {
  documento: Documento;
  trechos: { posicao: number; texto: string; pagina?: number }[];
  passos: PassoDoProcessamento[];
}

export interface NovoDocumento {
  nome: string;
  visibilidade: Visibilidade;
  /** Texto e markdown vão como texto e são indexados na hora. PDF e imagem entram na fila. */
  conteudo: string | null;
  arquivo: File | null;
}

export interface ResultadoDeBusca {
  trecho: string;
  documento: string;
  score: number;
}

export interface PedidoDeBusca {
  pergunta: string;
  k: number;
  visibilidade: Visibilidade;
  modo: ModoDeBusca;
}

export interface RespostaDoAtendente {
  texto: string;
  fontes: ResultadoDeBusca[];
  /** false quando o atendente respondeu que não encontrou a informação. */
  respondeu: boolean;
}

export interface ExecucaoDaAvaliacao {
  /** Data e hora da execução (ISO). */
  data: string;
  versao: string;
  modo?: ModoDeBusca;
  perguntas: number;
  acertos: number;
  /** Posição média invertida do trecho certo (MRR), de 0 a 1. */
  mrr: number;
  nota?: string | null;
}

export interface PerguntaAvaliada {
  pergunta: string;
  esperado: string;
  /** Posição em que o documento certo apareceu; null se não apareceu entre os 10 primeiros. */
  posicao: number | null;
  primeiro: string;
}

export interface Avaliacao {
  execucoes: ExecucaoDaAvaliacao[];
  /** Todas as perguntas da última execução. */
  perguntas: PerguntaAvaliada[];
  k: number;
}

export type SituacaoDaConversa = 'com_agente' | 'aguardando_humano' | 'com_humano';
/** cliente (WhatsApp), agente (atendente virtual), humano (equipe) e sistema (avisos automáticos). */
export type AutorDaMensagem = 'cliente' | 'agente' | 'humano' | 'sistema';

export interface MensagemDaConversa {
  autor: AutorDaMensagem;
  /** Texto de terceiros: sempre mostrado como texto puro. */
  texto: string;
  criadaEm: string;
  /** Trechos que sustentam a resposta; só vem nas mensagens do atendente virtual. */
  fontes: ResultadoDeBusca[];
}

/** Item da lista de conversas. O telefone chega mascarado (LGPD): o número inteiro não existe aqui. */
export interface ResumoDaConversa {
  id: string;
  telefone: string;
  situacao: SituacaoDaConversa;
  criadaEm: string;
  atualizadaEm: string;
  mensagens: number;
  ultimaMensagem: { autor: AutorDaMensagem; texto: string; criadaEm: string } | null;
}

/** Os únicos tipos de arquivo que o cliente pode mandar (a mesma lista do serviço do atendente). */
export type TipoDeArquivo = 'application/pdf' | 'image/jpeg' | 'image/png';

/** Um arquivo que o cliente mandou pelo WhatsApp. O conteúdo não vem aqui: só sai ao salvar. */
export interface ArquivoDaConversa {
  id: string;
  /** Nome saneado pelo servidor. Texto de terceiros: mostrado como texto puro. */
  nome: string;
  tipo: TipoDeArquivo;
  /** Em bytes. */
  tamanho: number;
  criadoEm: string;
}

/** salvo: gravado onde a pessoa escolheu. cancelado: fechou o diálogo. exemplo: nada a gravar. */
export type ResultadoDoSalvar = { situacao: 'salvo'; nome: string } | { situacao: 'cancelado' } | { situacao: 'exemplo' };

export interface Conversa extends Omit<ResumoDaConversa, 'mensagens' | 'ultimaMensagem'> {
  /** Em ordem cronológica. */
  mensagens: MensagemDaConversa[];
  /** Vazia quando não há arquivo ou quando o servidor é de uma versão que não manda o campo. */
  arquivos: ArquivoDaConversa[];
}

/** Situação de um horário na agenda do negócio. */
export type SituacaoDoHorario = 'marcado' | 'cancelado';
/** Situação de uma cobrança. Só vira "paga" quando o provedor avisa (ADR 0012). */
export type SituacaoDaCobranca = 'pendente' | 'paga' | 'cancelada';

/** Um horário do cliente desta conversa. O servidor só manda os futuros e marcados. Somente leitura. */
export interface HorarioDoCliente {
  id: string;
  servico: string;
  /** AAAA-MM-DDTHH:MM, no fuso do negócio (sem fuso no texto: é a hora do relógio da parede). */
  inicio: string;
  fim: string;
  situacao: SituacaoDoHorario;
}

/** Uma cobrança do cliente. O código de pagamento (Pix copia-e-cola) não vem para a equipe. */
export interface CobrancaDoCliente {
  id: string;
  /** Id do horário a que a cobrança se refere, quando há. */
  agendamento: string | null;
  servico: string;
  /** Em centavos, sempre inteiro. */
  valorCentavos: number;
  situacao: SituacaoDaCobranca;
  /**
   * Início do horário da cobrança (AAAA-MM-DDTHH:MM, fuso do negócio), mesmo que ele não esteja
   * na lista de horários (cancelado ou já passado). null: servidor que ainda não manda o campo.
   */
  inicio: string | null;
  /** Situação do horário da cobrança. null: servidor que ainda não manda o campo (não se afirma nada). */
  agendamentoSituacao: SituacaoDoHorario | null;
}

/**
 * Horários e cobranças da conversa. `disponivel` é false quando o servidor de ferramentas não
 * oferece agenda (instalação sem catálogo): aí as listas vêm vazias e a tela diz isso.
 */
export interface AgendaDaConversa {
  disponivel: boolean;
  agendamentos: HorarioDoCliente[];
  cobrancas: CobrancaDoCliente[];
}

export interface Saude {
  coreApi: EstadoServico;
  mcp: EstadoServico;
  agente: EstadoServico;
}

export interface Enderecos {
  coreApi: string;
  mcp: string;
  agente: string;
}

export type TipoDeErro = 'fora_do_ar' | 'nao_disponivel' | 'recusado' | 'invalido' | 'erro';

export class ErroDoServidor extends Error {
  constructor(
    readonly tipo: TipoDeErro,
    mensagem: string,
  ) {
    super(mensagem);
  }
}

export interface Servidor {
  saude(): Promise<Saude>;
  listarDocumentos(): Promise<Documento[]>;
  enviarDocumento(novo: NovoDocumento): Promise<void>;
  excluirDocumento(id: string): Promise<void>;
  alterarVisibilidade(id: string, visibilidade: Visibilidade): Promise<void>;
  detalharDocumento(id: string): Promise<DetalheDoDocumento>;
  buscar(pedido: PedidoDeBusca): Promise<ResultadoDeBusca[]>;
  perguntarAoAtendente(pergunta: string): Promise<RespostaDoAtendente>;
  /** Já vem ordenada: as que aguardam uma pessoa primeiro, depois as mais recentes. */
  listarConversas(): Promise<ResumoDaConversa[]>;
  detalharConversa(id: string): Promise<Conversa>;
  /** Responde como pessoa da equipe; a conversa passa a "com a equipe". */
  enviarMensagem(id: string, texto: string): Promise<MensagemDaConversa>;
  /** Devolve a conversa ao atendente virtual. */
  devolverConversa(id: string): Promise<ResumoDaConversa>;
  /** Apaga a conversa e todas as mensagens. Irreversível. */
  excluirConversa(id: string): Promise<void>;
  /** Pergunta onde salvar e grava o arquivo do cliente. O conteúdo nunca chega à tela. */
  salvarArquivo(conversa: string, arquivo: string): Promise<ResultadoDoSalvar>;
  /** Horários e cobranças do cliente desta conversa. Só leitura: a equipe não marca nem cancela por aqui. */
  agendaDaConversa(id: string): Promise<AgendaDaConversa>;
  avaliacao(): Promise<Avaliacao>;
  /** Repete o último conjunto de perguntas contra o acervo de agora. */
  rodarAvaliacao(): Promise<void>;
}
