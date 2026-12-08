// Arquivos do cliente sendo salvos e o que aconteceu com eles. Fica fora das telas (no App), para
// o andamento e o resultado sobreviverem a trocar de conversa ou de tela enquanto o arquivo baixa
// e o diálogo de salvar está aberto.
import { ErroDoServidor, type ResultadoDoSalvar } from './tipos';

export type Andamento =
  | { fase: 'salvando' }
  | { fase: 'salvo'; nome: string }
  | { fase: 'exemplo' }
  | { fase: 'falhou'; motivo: string };

export interface PedidoDeSalvar {
  conversa: string;
  arquivo: string;
  /** Nome do arquivo e telefone mascarado, como a tela mostra: para dizer de quem é o arquivo. */
  nome: string;
  telefone: string;
}

export interface Salvamento extends PedidoDeSalvar {
  andamento: Andamento;
}

/** Por id de arquivo. */
export type EstadoDosSalvamentos = Readonly<Record<string, Salvamento>>;

export interface Salvamentos {
  estado(): EstadoDosSalvamentos;
  assinar(ouvinte: () => void): () => void;
  /** Um de cada vez (o processo principal também só aceita um). Pedido durante outro é ignorado. */
  salvar(pedido: PedidoDeSalvar, noServidor: (conversa: string, arquivo: string) => Promise<ResultadoDoSalvar>): Promise<void>;
}

export const emAndamento = (estado: EstadoDosSalvamentos): Salvamento | null =>
  Object.values(estado).find((s) => s.andamento.fase === 'salvando') ?? null;

export const andamentosDaConversa = (estado: EstadoDosSalvamentos, conversa: string): Record<string, Andamento> =>
  Object.fromEntries(Object.values(estado).filter((s) => s.conversa === conversa).map((s) => [s.arquivo, s.andamento]));

/** O aviso que aparece em qualquer tela quando o salvamento termina. Cancelado não avisa. */
export function avisoDoSalvamento({ nome, telefone, andamento }: Salvamento): string | null {
  switch (andamento.fase) {
    case 'salvo':
      return `Arquivo de ${telefone} salvo como ${andamento.nome}.`;
    case 'falhou':
      return `O arquivo ${nome}, de ${telefone}, não foi salvo. ${andamento.motivo}`;
    case 'exemplo':
      return `${nome} é um arquivo de exemplo: nada foi salvo.`;
    default:
      return null;
  }
}

export function criarSalvamentos({ aoTerminar }: { aoTerminar?(salvamento: Salvamento): void } = {}): Salvamentos {
  let estado: EstadoDosSalvamentos = {};
  const ouvintes = new Set<() => void>();
  const mudar = (novo: EstadoDosSalvamentos) => {
    estado = novo;
    for (const ouvinte of ouvintes) ouvinte();
  };
  const sem = (arquivo: string) => {
    const { [arquivo]: _antigo, ...resto } = estado;
    return resto;
  };

  return {
    estado: () => estado,
    assinar(ouvinte) {
      ouvintes.add(ouvinte);
      return () => {
        ouvintes.delete(ouvinte);
      };
    },
    async salvar(pedido, noServidor) {
      if (emAndamento(estado)) return;
      mudar({ ...estado, [pedido.arquivo]: { ...pedido, andamento: { fase: 'salvando' } } });
      let andamento: Andamento | null;
      try {
        const resultado = await noServidor(pedido.conversa, pedido.arquivo);
        andamento =
          resultado.situacao === 'salvo'
            ? { fase: 'salvo', nome: resultado.nome }
            : resultado.situacao === 'exemplo'
              ? { fase: 'exemplo' }
              : null; // cancelou o diálogo: volta como estava, sem erro
      } catch (erro) {
        andamento = { fase: 'falhou', motivo: erro instanceof ErroDoServidor ? erro.message : 'Algo deu errado. Tente de novo.' };
      }
      if (!andamento) {
        mudar(sem(pedido.arquivo));
        return;
      }
      const terminado = { ...pedido, andamento };
      mudar({ ...sem(pedido.arquivo), [pedido.arquivo]: terminado });
      aoTerminar?.(terminado);
    },
  };
}
