import { ChevronRight, Download } from 'lucide-react';
import { useState } from 'react';

import type { ArquivoDaConversa, ResultadoDoSalvar, TipoDeArquivo } from '../api';
import { IconeDoFormato } from '../components/Comuns';
import { mensagemDe } from '../contexto';
import { quando, tamanho } from '../texto';

export const NOME_DO_TIPO: Record<TipoDeArquivo, string> = {
  'application/pdf': 'PDF',
  'image/jpeg': 'JPG',
  'image/png': 'PNG',
};

type Andamento =
  | { fase: 'salvando' }
  | { fase: 'salvo'; nome: string }
  | { fase: 'exemplo' }
  | { fase: 'falhou'; motivo: string };

export function textoDoAndamento(andamento: Andamento | undefined): string {
  switch (andamento?.fase) {
    case 'salvando':
      return 'Salvando…';
    case 'salvo':
      return `Salvo como ${andamento.nome}.`;
    case 'exemplo':
      return 'Arquivo de exemplo: não há conteúdo para salvar. Com o servidor de verdade, aqui você escolhe a pasta.';
    case 'falhou':
      return `Não foi salvo. ${andamento.motivo}`;
    default:
      return '';
  }
}

/**
 * Os arquivos que o cliente mandou nesta conversa. Sem arquivo, não aparece nada.
 * O conteúdo nunca é mostrado aqui: "Salvar" pede ao processo principal, que pergunta onde gravar.
 */
export function ArquivosDaConversa({
  conversa,
  arquivos,
  salvar,
}: {
  conversa: string;
  arquivos: ArquivoDaConversa[];
  salvar(arquivo: string): Promise<ResultadoDoSalvar>;
}) {
  const [aberta, definirAberta] = useState(true);
  // Por id de arquivo: a lista se atualiza a cada 5 segundos sem perder o andamento de cada um.
  const [andamentos, definirAndamentos] = useState<Record<string, Andamento>>({});
  const ocupado = Object.values(andamentos).some((a) => a.fase === 'salvando');

  if (arquivos.length === 0) return null;

  const marcar = (id: string, andamento: Andamento | null) =>
    definirAndamentos((antes) => {
      const { [id]: _antigo, ...resto } = antes;
      return andamento ? { ...resto, [id]: andamento } : resto;
    });

  async function salvarArquivo(id: string) {
    if (ocupado) return;
    marcar(id, { fase: 'salvando' });
    try {
      const resultado = await salvar(id);
      if (resultado.situacao === 'salvo') marcar(id, { fase: 'salvo', nome: resultado.nome });
      else if (resultado.situacao === 'exemplo') marcar(id, { fase: 'exemplo' });
      else marcar(id, null); // cancelou o diálogo: volta como estava, sem erro
    } catch (erro) {
      marcar(id, { fase: 'falhou', motivo: mensagemDe(erro) });
    }
  }

  const lista = `arquivos-${conversa}`;
  return (
    <section className="arquivos-conversa" aria-label="Arquivos do cliente">
      <button
        type="button"
        className="arquivos-cabeca"
        aria-expanded={aberta}
        aria-controls={lista}
        onClick={() => definirAberta((a) => !a)}
      >
        <ChevronRight aria-hidden="true" />
        Arquivos do cliente
        <span className="conta num">{arquivos.length}</span>
      </button>
      <ul className="itens-arquivo" id={lista} hidden={!aberta}>
        {arquivos.map((arquivo) => {
          const andamento = andamentos[arquivo.id];
          const salvando = andamento?.fase === 'salvando';
          const situacao = `situacao-arquivo-${arquivo.id}`;
          return (
            <li key={arquivo.id} className="item-arquivo">
              <IconeDoFormato formato={arquivo.tipo === 'application/pdf' ? 'pdf' : 'imagem'} />
              <div className="arquivo-texto">
                {/* Nome vindo do cliente: entra como texto, nunca como HTML. */}
                <p className="nome" title={arquivo.nome}>
                  {arquivo.nome}
                </p>
                <p className="detalhes">
                  <span>{NOME_DO_TIPO[arquivo.tipo]}</span>
                  <span>{tamanho(arquivo.tamanho)}</span>
                  <time dateTime={arquivo.criadoEm}>{quando(arquivo.criadoEm)}</time>
                </p>
                <p className="situacao-arquivo" id={situacao} role="status" data-fase={andamento?.fase}>
                  {textoDoAndamento(andamento)}
                </p>
              </div>
              <button
                type="button"
                className="btn"
                // aria-disabled em vez de disabled: o foco fica no botão enquanto salva.
                aria-disabled={ocupado || undefined}
                aria-label={`${salvando ? 'Salvando' : 'Salvar'} ${arquivo.nome}`}
                aria-describedby={situacao}
                onClick={() => void salvarArquivo(arquivo.id)}
              >
                <Download aria-hidden="true" />
                {salvando ? 'Salvando…' : 'Salvar'}
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
