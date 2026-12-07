import { useState } from 'react';

import type { ResumoDaConversa } from '../api';
import { Dialogo } from '../components/Dialogo';
import { mensagemDe, useApp } from '../contexto';
import { plural } from '../texto';

type Alvo = Pick<ResumoDaConversa, 'id' | 'telefone'> & { mensagens: number };

/** Eliminação de dados de um cliente: apaga a conversa inteira e não dá para desfazer. */
export function ApagarConversa({
  conversa,
  aoFechar,
  aoApagar,
}: {
  conversa: Alvo;
  aoFechar(): void;
  aoApagar(): void;
}) {
  const { servidor, avisar } = useApp();
  const [enviando, definirEnviando] = useState(false);
  const [falha, definirFalha] = useState<string | null>(null);

  async function confirmar() {
    definirEnviando(true);
    definirFalha(null);
    try {
      await servidor.excluirConversa(conversa.id);
      avisar('A conversa foi apagada.');
      aoFechar();
      aoApagar();
    } catch (erro) {
      definirFalha(mensagemDe(erro));
      definirEnviando(false);
    }
  }

  return (
    <Dialogo titulo={`Apagar a conversa com ${conversa.telefone}?`} aoFechar={aoFechar}>
      <p>
        {plural(conversa.mensagens, 'mensagem será apagada', 'mensagens serão apagadas')} do servidor, as do cliente e
        as do atendimento. Use isto quando o cliente pedir a eliminação dos dados dele. Não dá para desfazer.
      </p>
      {falha && (
        <p className="campo">
          <span className="falha" role="alert">
            Não foi possível apagar. {falha}
          </span>
        </p>
      )}
      <div className="rodape">
        <button className="btn" onClick={aoFechar} disabled={enviando}>
          Cancelar
        </button>
        <button className="btn perigo" onClick={confirmar} disabled={enviando}>
          {enviando ? 'Apagando…' : 'Apagar conversa'}
        </button>
      </div>
    </Dialogo>
  );
}
