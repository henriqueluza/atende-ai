import { CalendarClock, CalendarOff, ChevronRight, CircleAlert, Receipt } from 'lucide-react';
import { useState } from 'react';

import type {
  AgendaDaConversa,
  CobrancaDoCliente,
  ErroDoServidor,
  HorarioDoCliente,
  SituacaoDaCobranca,
  SituacaoDoHorario,
} from '../api';
import { diaDoHorario, faixaDoHorario, horaDoHorario, reais } from '../texto';

const NOME_DO_HORARIO: Record<SituacaoDoHorario, string> = { marcado: 'Marcado', cancelado: 'Cancelado' };
const CLASSE_DO_HORARIO: Record<SituacaoDoHorario, string> = { marcado: 'pilula pos', cancelado: 'pilula' };
const NOME_DA_COBRANCA: Record<SituacaoDaCobranca, string> = { pendente: 'Pendente', paga: 'Paga', cancelada: 'Cancelada' };
const CLASSE_DA_COBRANCA: Record<SituacaoDaCobranca, string> = {
  pendente: 'pilula aviso',
  paga: 'pilula pos',
  cancelada: 'pilula',
};

export type LinhaDaAgenda =
  | { tipo: 'horario'; horario: HorarioDoCliente; cobrancas: CobrancaDoCliente[]; devolver: number }
  | { tipo: 'cobranca'; cobranca: CobrancaDoCliente; devolver: number };

/**
 * Dinheiro a devolver: cobrança paga cujo horário o servidor diz que foi cancelado. Sai só da
 * cobrança, porque a lista de horários traz apenas os futuros e marcados. Situação desconhecida
 * (null, servidor antigo) não afirma nada: a cobrança paga aparece sem destaque.
 */
export const aDevolver = (c: CobrancaDoCliente) => c.situacao === 'paga' && c.agendamentoSituacao === 'cancelado';

const somaADevolver = (cobrancas: CobrancaDoCliente[]) =>
  cobrancas.reduce((soma, c) => soma + (aDevolver(c) ? c.valorCentavos : 0), 0);

/**
 * As linhas que a tela mostra: cada horário marcado com as suas cobranças embaixo, e as cobranças
 * cujo horário não está na lista (cancelado, já passado ou sem horário) em linha própria.
 * O que tem dinheiro a devolver vem primeiro; depois os horários e as outras cobranças, por data.
 * Totais saem daqui, nunca são contados à parte.
 */
export function linhasDaAgenda(agenda: AgendaDaConversa): LinhaDaAgenda[] {
  const ids = new Set(agenda.agendamentos.map((h) => h.id));
  const horarios: LinhaDaAgenda[] = agenda.agendamentos.map((horario) => {
    const cobrancas = agenda.cobrancas.filter((c) => c.agendamento === horario.id);
    return { tipo: 'horario', horario, cobrancas, devolver: somaADevolver(cobrancas) };
  });
  const avulsas: LinhaDaAgenda[] = agenda.cobrancas
    .filter((c) => c.agendamento === null || !ids.has(c.agendamento))
    .map((cobranca) => ({ tipo: 'cobranca', cobranca, devolver: somaADevolver([cobranca]) }));
  const ordem = (l: LinhaDaAgenda) => [
    l.devolver > 0 ? 0 : 1,
    l.tipo === 'horario' ? 0 : 1,
    // Sem horário informado, por último: "~" vem depois de qualquer dígito.
    (l.tipo === 'horario' ? l.horario.inicio : l.cobranca.inicio) ?? '~',
  ] as const;
  return [...horarios, ...avulsas].sort((a, b) => {
    const [x, y] = [ordem(a), ordem(b)];
    // AAAA-MM-DDTHH:MM compara como texto, sem locale (que poria "~" antes dos dígitos).
    return x[0] - y[0] || x[1] - y[1] || (x[2] < y[2] ? -1 : x[2] > y[2] ? 1 : 0);
  });
}

/** Quanto a equipe precisa devolver, somado das linhas. */
export const totalADevolver = (linhas: LinhaDaAgenda[]) => linhas.reduce((soma, l) => soma + l.devolver, 0);

/** Igual o bastante para não redesenhar na atualização de 5 em 5 segundos. */
export const mesmaAgenda = (a: AgendaDaConversa, b: AgendaDaConversa) => JSON.stringify(a) === JSON.stringify(b);

interface Propriedades {
  conversa: string;
  /** null enquanto carrega (ou se nunca chegou). */
  agenda: AgendaDaConversa | null;
  erro: ErroDoServidor | null;
  /** A conversa inteira está sem resposta: o aviso de conexão já diz isso, a agenda não repete. */
  semConexao: boolean;
}

/** Horários e cobranças do cliente, na conversa aberta. Só leitura. */
export function HorariosECobrancas(propriedades: Propriedades) {
  const [aberta, definirAberta] = useState(true);
  return <PainelDaAgenda {...propriedades} aberta={aberta} alternar={() => definirAberta((a) => !a)} />;
}

/** O painel sem estado nenhum: tudo vem de fora (é o que os testes de interação dirigem). */
export function PainelDaAgenda({
  conversa,
  agenda,
  erro,
  semConexao,
  aberta,
  alternar,
}: Propriedades & { aberta: boolean; alternar(): void }) {
  // Servidor de versão anterior (sem a rota) e instalação sem agenda: uma linha discreta, sem dado.
  if (erro?.tipo === 'nao_disponivel' || agenda?.disponivel === false) {
    return (
      <p className="agenda-desligada">
        <CalendarOff aria-hidden="true" />
        A agenda não está ligada neste servidor.
      </p>
    );
  }

  const linhas = agenda ? linhasDaAgenda(agenda) : [];
  const aviso = erro && !semConexao && (
    <p className="aviso-linha" role="status">
      <CircleAlert aria-hidden="true" />
      <span>
        {erro.tipo === 'fora_do_ar' ? 'Agenda indisponível no momento.' : `Não foi possível ler a agenda. ${erro.message}`}{' '}
        {linhas.length > 0 ? 'Mostrando a última lista recebida. ' : ''}Tentando de novo na próxima atualização.
      </span>
    </p>
  );
  if (linhas.length === 0) return aviso || null;

  const devolver = totalADevolver(linhas);
  const lista = `agenda-${conversa}`;
  const titulo = `agenda-titulo-${conversa}`;
  return (
    <>
      {aviso}
      <section className="agenda-conversa" aria-labelledby={titulo}>
        <button
          type="button"
          className="arquivos-cabeca"
          id={titulo}
          aria-expanded={aberta}
          aria-controls={lista}
          onClick={alternar}
        >
          <ChevronRight aria-hidden="true" />
          Horários e cobranças
          <span className="conta num">{linhas.length}</span>
          {devolver > 0 && <span className="pilula neg a-devolver num">Devolver {reais(devolver)}</span>}
        </button>
        {/* Rolável e sem nada clicável dentro: o foco no bloco deixa rolar pelo teclado. */}
        <ul className="itens-agenda" id={lista} hidden={!aberta} tabIndex={0} aria-labelledby={titulo}>
          {linhas.map((linha) =>
            linha.tipo === 'horario' ? (
              <LinhaDoHorario key={`h-${linha.horario.id}`} {...linha} />
            ) : (
              <LinhaDaCobrancaAvulsa key={`c-${linha.cobranca.id}`} {...linha} />
            ),
          )}
        </ul>
      </section>
    </>
  );
}

function AvisoDeDevolucao({ valor }: { valor: number }) {
  return (
    <p className="devolver">
      <CircleAlert aria-hidden="true" />
      <span>
        <strong>Devolver {reais(valor)} ao cliente.</strong> O horário foi cancelado e a cobrança já estava paga.
      </span>
    </p>
  );
}

function LinhaDaCobranca({ cobranca }: { cobranca: CobrancaDoCliente }) {
  return (
    <p className="cobranca-do-horario">
      <span>Cobrança</span>
      <span className="valor num">{reais(cobranca.valorCentavos)}</span>
      <span className={CLASSE_DA_COBRANCA[cobranca.situacao]}>{NOME_DA_COBRANCA[cobranca.situacao]}</span>
    </p>
  );
}

function LinhaDoHorario({ horario, cobrancas, devolver }: Omit<Extract<LinhaDaAgenda, { tipo: 'horario' }>, 'tipo'>) {
  return (
    <li className="item-agenda" data-situacao={horario.situacao} data-devolver={devolver > 0 || undefined}>
      <CalendarClock aria-hidden="true" />
      <div className="agenda-texto">
        {/* Nome do serviço vem do catálogo do servidor: entra como texto, nunca como HTML. */}
        <p className="nome">{horario.servico}</p>
        <p className="detalhes">
          <time dateTime={horario.inicio}>{diaDoHorario(horario.inicio)}</time>
          <span>{faixaDoHorario(horario.inicio, horario.fim)}</span>
        </p>
        {cobrancas.map((cobranca) => (
          <LinhaDaCobranca key={cobranca.id} cobranca={cobranca} />
        ))}
        {devolver > 0 && <AvisoDeDevolucao valor={devolver} />}
      </div>
      <span className={CLASSE_DO_HORARIO[horario.situacao]}>{NOME_DO_HORARIO[horario.situacao]}</span>
    </li>
  );
}

/** Cobrança cujo horário não está na lista: cancelado, já passado, ou de servidor que não diz. */
function LinhaDaCobrancaAvulsa({ cobranca, devolver }: Omit<Extract<LinhaDaAgenda, { tipo: 'cobranca' }>, 'tipo'>) {
  const situacao = cobranca.agendamentoSituacao;
  return (
    <li className="item-agenda" data-tipo="cobranca" data-situacao={situacao ?? undefined} data-devolver={devolver > 0 || undefined}>
      <Receipt aria-hidden="true" />
      <div className="agenda-texto">
        <p className="nome">{cobranca.servico}</p>
        <p className="detalhes">
          {cobranca.inicio ? (
            <>
              <time dateTime={cobranca.inicio}>{diaDoHorario(cobranca.inicio)}</time>
              <span>{horaDoHorario(cobranca.inicio)}</span>
            </>
          ) : (
            <span>Sem horário informado</span>
          )}
        </p>
        <LinhaDaCobranca cobranca={cobranca} />
        {devolver > 0 && <AvisoDeDevolucao valor={devolver} />}
      </div>
      {/* Situação do horário só quando o servidor diz; sem ela, nada é afirmado. */}
      {situacao && <span className={CLASSE_DO_HORARIO[situacao]}>{NOME_DO_HORARIO[situacao]}</span>}
    </li>
  );
}
