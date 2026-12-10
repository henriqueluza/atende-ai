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
 * A agenda é relida a cada 30 s (a conversa, a cada 5): cada leitura custa várias chamadas ao
 * servidor de ferramentas, e horário e cobrança mudam devagar.
 */
export const INTERVALO_DA_AGENDA = 30_000;

/**
 * Dinheiro a devolver: cobrança paga cujo horário foi cancelado, segundo a própria cobrança ou,
 * se ela não diz, segundo o horário de mesmo id na lista. Situação desconhecida dos dois lados
 * (null, servidor antigo, horário fora da lista) não afirma nada: não há destaque.
 */
export const aDevolver = (c: CobrancaDoCliente, horario?: HorarioDoCliente) =>
  c.situacao === 'paga' && (c.agendamentoSituacao === 'cancelado' || horario?.situacao === 'cancelado');

/**
 * Paga, sem a situação do horário e sem o horário na lista: não dá para saber se há o que devolver.
 * A linha diz isso, em vez de parecer que está tudo certo.
 */
export const situacaoDesconhecida = (c: CobrancaDoCliente) => c.situacao === 'paga' && c.agendamentoSituacao === null;

/**
 * As linhas que a tela mostra: cada horário marcado com as suas cobranças embaixo, e as cobranças
 * cujo horário não está na lista (cancelado, já passado ou sem horário) em linha própria.
 * O que tem dinheiro a devolver vem primeiro; depois os horários e as outras cobranças, por data.
 * Totais saem daqui, nunca são contados à parte. Os ids já chegam sem repetição (lerAgenda).
 */
export function linhasDaAgenda(agenda: AgendaDaConversa): LinhaDaAgenda[] {
  const porHorario = new Map<string, CobrancaDoCliente[]>();
  const ids = new Set(agenda.agendamentos.map((h) => h.id));
  const avulsas: LinhaDaAgenda[] = [];
  for (const cobranca of agenda.cobrancas) {
    if (cobranca.agendamento !== null && ids.has(cobranca.agendamento)) {
      const doHorario = porHorario.get(cobranca.agendamento);
      if (doHorario) doHorario.push(cobranca);
      else porHorario.set(cobranca.agendamento, [cobranca]);
    } else {
      avulsas.push({ tipo: 'cobranca', cobranca, devolver: aDevolver(cobranca) ? cobranca.valorCentavos : 0 });
    }
  }
  const horarios: LinhaDaAgenda[] = agenda.agendamentos.map((horario) => {
    const cobrancas = porHorario.get(horario.id) ?? [];
    const devolver = cobrancas.reduce((soma, c) => soma + (aDevolver(c, horario) ? c.valorCentavos : 0), 0);
    return { tipo: 'horario', horario, cobrancas, devolver };
  });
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

/** Igual o bastante para não redesenhar a cada releitura. */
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

/** A pílula da direita é a situação do horário; o leitor de tela ouve "Horário: Cancelado". */
function SituacaoDoHorarioMarca({ situacao }: { situacao: SituacaoDoHorario }) {
  return (
    <span className={CLASSE_DO_HORARIO[situacao]}>
      <span className="so-leitor">Horário: </span>
      {NOME_DO_HORARIO[situacao]}
    </span>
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
      <SituacaoDoHorarioMarca situacao={horario.situacao} />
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
          {situacaoDesconhecida(cobranca) && <span>Situação do horário não informada</span>}
        </p>
        <LinhaDaCobranca cobranca={cobranca} />
        {devolver > 0 && <AvisoDeDevolucao valor={devolver} />}
      </div>
      {/* Situação do horário só quando o servidor diz; sem ela, nada é afirmado. */}
      {situacao && <SituacaoDoHorarioMarca situacao={situacao} />}
    </li>
  );
}
