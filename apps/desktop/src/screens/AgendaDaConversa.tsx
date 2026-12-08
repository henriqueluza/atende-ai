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
import { diaDoHorario, faixaDoHorario, reais } from '../texto';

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
  | { tipo: 'cobranca'; cobranca: CobrancaDoCliente };

/**
 * As linhas que a tela mostra: cada horário com as suas cobranças embaixo, e as cobranças sem
 * horário na lista no fim. Horário cancelado com cobrança paga vem primeiro: é dinheiro a devolver.
 * Depois, os outros horários em ordem de data. Totais saem daqui, nunca são contados à parte.
 */
export function linhasDaAgenda(agenda: AgendaDaConversa): LinhaDaAgenda[] {
  const ids = new Set(agenda.agendamentos.map((h) => h.id));
  const horarios: LinhaDaAgenda[] = agenda.agendamentos.map((horario) => {
    const cobrancas = agenda.cobrancas.filter((c) => c.agendamento === horario.id);
    const pagas = horario.situacao === 'cancelado' ? cobrancas.filter((c) => c.situacao === 'paga') : [];
    return { tipo: 'horario', horario, cobrancas, devolver: pagas.reduce((soma, c) => soma + c.valorCentavos, 0) };
  });
  const aDevolver = (l: LinhaDaAgenda) => (l.tipo === 'horario' && l.devolver > 0 ? 1 : 0);
  const inicio = (l: LinhaDaAgenda) => (l.tipo === 'horario' ? l.horario.inicio : '');
  horarios.sort((a, b) => aDevolver(b) - aDevolver(a) || inicio(a).localeCompare(inicio(b)));
  const avulsas: LinhaDaAgenda[] = agenda.cobrancas
    .filter((c) => c.agendamento === null || !ids.has(c.agendamento))
    .map((cobranca) => ({ tipo: 'cobranca', cobranca }));
  return [...horarios, ...avulsas];
}

/** Horário cancelado com cobrança paga: quanto a equipe precisa devolver, somado das linhas. */
export const totalADevolver = (linhas: LinhaDaAgenda[]) =>
  linhas.reduce((soma, l) => soma + (l.tipo === 'horario' ? l.devolver : 0), 0);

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
              <LinhaDaCobrancaAvulsa key={`c-${linha.cobranca.id}`} cobranca={linha.cobranca} />
            ),
          )}
        </ul>
      </section>
    </>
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
          <p className="cobranca-do-horario" key={cobranca.id}>
            <span>Cobrança</span>
            <span className="valor num">{reais(cobranca.valorCentavos)}</span>
            <span className={CLASSE_DA_COBRANCA[cobranca.situacao]}>{NOME_DA_COBRANCA[cobranca.situacao]}</span>
          </p>
        ))}
        {devolver > 0 && (
          <p className="devolver">
            <CircleAlert aria-hidden="true" />
            <span>
              <strong>Devolver {reais(devolver)} ao cliente.</strong> O horário foi cancelado e a cobrança já estava paga.
            </span>
          </p>
        )}
      </div>
      <span className={CLASSE_DO_HORARIO[horario.situacao]}>{NOME_DO_HORARIO[horario.situacao]}</span>
    </li>
  );
}

function LinhaDaCobrancaAvulsa({ cobranca }: { cobranca: CobrancaDoCliente }) {
  return (
    <li className="item-agenda" data-tipo="cobranca">
      <Receipt aria-hidden="true" />
      <div className="agenda-texto">
        <p className="nome">{cobranca.servico}</p>
        <p className="detalhes">
          <span>Cobrança sem horário nesta lista</span>
          <span className="valor num">{reais(cobranca.valorCentavos)}</span>
        </p>
      </div>
      <span className={CLASSE_DA_COBRANCA[cobranca.situacao]}>{NOME_DA_COBRANCA[cobranca.situacao]}</span>
    </li>
  );
}
