import { ChevronRight, Download } from 'lucide-react';
import { useState } from 'react';

import type { ArquivoDaConversa, TipoDeArquivo } from '../api';
import type { Andamento } from '../api/salvamentos';
import { IconeDoFormato } from '../components/Comuns';
import { quando, tamanho } from '../texto';

export const NOME_DO_TIPO: Record<TipoDeArquivo, string> = {
  'application/pdf': 'PDF',
  'image/jpeg': 'JPG',
  'image/png': 'PNG',
};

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

interface Propriedades {
  conversa: string;
  arquivos: ArquivoDaConversa[];
  /** Por id de arquivo. Vem do App: sobrevive a trocar de conversa e de tela. */
  andamentos: Record<string, Andamento>;
  /** Algum arquivo (desta ou de outra conversa) está sendo salvo. */
  ocupado: boolean;
  salvar(arquivo: string): void;
}

/**
 * Os arquivos que o cliente mandou nesta conversa. Sem arquivo, não aparece nada.
 * O conteúdo nunca é mostrado aqui: "Salvar" pede ao processo principal, que pergunta onde gravar.
 */
export function ArquivosDaConversa(propriedades: Propriedades) {
  const [aberta, definirAberta] = useState(true);
  return <PainelDeArquivos {...propriedades} aberta={aberta} alternar={() => definirAberta((a) => !a)} />;
}

/** O painel sem estado nenhum: tudo vem de fora (é o que os testes de interação dirigem). */
export function PainelDeArquivos({
  conversa,
  arquivos,
  andamentos,
  ocupado,
  salvar,
  aberta,
  alternar,
}: Propriedades & { aberta: boolean; alternar(): void }) {
  if (arquivos.length === 0) return null;
  const lista = `arquivos-${conversa}`;
  return (
    <section className="arquivos-conversa" aria-label="Arquivos do cliente">
      <button type="button" className="arquivos-cabeca" aria-expanded={aberta} aria-controls={lista} onClick={alternar}>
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
                onClick={() => {
                  if (!ocupado) salvar(arquivo.id);
                }}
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
