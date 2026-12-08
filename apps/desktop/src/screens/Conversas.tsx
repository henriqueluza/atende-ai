import { ArrowLeft, ArrowDown, ChevronRight, CircleAlert, SendHorizontal, Trash2, Undo2 } from 'lucide-react';
import { useLayoutEffect, useMemo, useRef, useState, useEffect, type MutableRefObject } from 'react';

import type {
  AutorDaMensagem,
  Conversa,
  MensagemDaConversa,
  ResumoDaConversa,
  SituacaoDaConversa,
} from '../api';
import { Falha, Vazio, Osso } from '../components/Estados';
import { Menu } from '../components/Menu';
import { andamentosDaConversa, emAndamento } from '../api/salvamentos';
import { irPara, mensagemDe, useApp, useAtualizacao, useSalvamentos } from '../contexto';
import { diaDe, horaDe, plural, quandoCurto, score, partesDoTrecho } from '../texto';
import { HorariosECobrancas, INTERVALO_DA_AGENDA, mesmaAgenda } from './AgendaDaConversa';
import { ApagarConversa } from './ApagarConversa';
import { ArquivosDaConversa } from './ArquivosDaConversa';

const LIMITE_DA_MENSAGEM = 4096;

const NOME_DO_AUTOR: Record<Exclude<AutorDaMensagem, 'sistema'>, string> = {
  cliente: 'Cliente',
  agente: 'Atendente virtual',
  humano: 'Equipe',
};
const PREFIXO_DA_PREVIA: Record<AutorDaMensagem, string> = {
  cliente: '',
  agente: 'Atendente virtual: ',
  humano: 'Equipe: ',
  sistema: '',
};

export const NOME_DA_SITUACAO: Record<SituacaoDaConversa, string> = {
  aguardando_humano: 'Aguarda uma pessoa',
  com_humano: 'Com a equipe',
  com_agente: 'Atendente virtual',
};

export function SituacaoDaConversaMarca({ situacao }: { situacao: SituacaoDaConversa }) {
  return <span className={situacao === 'aguardando_humano' ? 'pilula aviso' : 'pilula'}>{NOME_DA_SITUACAO[situacao]}</span>;
}

const mesmosResumos = (a: ResumoDaConversa[], b: ResumoDaConversa[]) => JSON.stringify(a) === JSON.stringify(b);
/** Igual o bastante para não redesenhar: a atualização de 5 em 5 segundos só troca o que mudou. */
export const mesmaConversa = (a: Conversa, b: Conversa) =>
  a.situacao === b.situacao &&
  a.atualizadaEm === b.atualizadaEm &&
  a.mensagens.length === b.mensagens.length &&
  JSON.stringify(a.mensagens.at(-1)) === JSON.stringify(b.mensagens.at(-1)) &&
  JSON.stringify(a.arquivos) === JSON.stringify(b.arquivos);

export function Conversas({ id }: { id?: string }) {
  const { servidor, informarAguardando } = useApp();
  const lista = useAtualizacao(() => servidor.listarConversas(), [servidor], { igual: mesmosResumos });
  const [filtro, definirFiltro] = useState<'todas' | 'aguardando'>('todas');
  // Texto ainda não enviado, por conversa: trocar de conversa e voltar não perde o que se digitava.
  const rascunhos = useRef(new Map<string, string>());

  const aguardando = lista.dados ? lista.dados.filter((c) => c.situacao === 'aguardando_humano').length : null;
  useEffect(() => informarAguardando(aguardando), [aguardando, informarAguardando]);

  const visiveis = lista.dados?.filter((c) => filtro === 'todas' || c.situacao === 'aguardando_humano') ?? [];

  return (
    <>
      <div className="titulo">
        <div>
          <h1>Conversas</h1>
          <p className="sub">
            {aguardando === null
              ? 'Conversas do WhatsApp com o atendente virtual. Você assume as que ele transferiu.'
              : aguardando > 0
                ? `${plural(aguardando, 'conversa aguarda', 'conversas aguardam')} uma pessoa da equipe.`
                : 'Nenhuma conversa espera por uma pessoa agora.'}
          </p>
        </div>
      </div>

      <div className="conversas" data-aberta={id !== undefined}>
        <section className="lista-conversas" aria-label="Lista de conversas">
          <div className="lista-topo">
            <div className="segmentado" role="group" aria-label="Mostrar">
              <button aria-pressed={filtro === 'todas'} onClick={() => definirFiltro('todas')}>
                Todas
              </button>
              <button aria-pressed={filtro === 'aguardando'} onClick={() => definirFiltro('aguardando')}>
                Aguardam{aguardando ? ` (${aguardando})` : ''}
              </button>
            </div>
          </div>

          {!lista.dados && !lista.erro && (
            <ul className="lista-esqueleto" aria-busy="true" aria-label="Carregando conversas">
              {[0, 1, 2, 3].map((n) => (
                <li key={n}>
                  <Osso largura={110} />
                  <Osso largura="85%" />
                  <Osso largura={90} />
                </li>
              ))}
            </ul>
          )}
          {!lista.dados && lista.erro && (
            <Falha erro={lista.erro} tentar={() => void lista.atualizar()} oQue="as conversas" />
          )}
          {lista.dados && lista.erro && <AvisoDeConexao ultimaVez={lista.ultimaVez} />}
          {lista.dados?.length === 0 && (
            <Vazio>
              <strong>Nenhuma conversa ainda.</strong> Elas aparecem aqui quando clientes escrevem para o WhatsApp do
              negócio.
            </Vazio>
          )}
          {lista.dados && lista.dados.length > 0 && visiveis.length === 0 && (
            <Vazio acoes={<button className="btn" onClick={() => definirFiltro('todas')}>Ver todas</button>}>
              Nenhuma conversa espera por uma pessoa.
            </Vazio>
          )}
          {visiveis.length > 0 && (
            <ul className="itens-conversa">
              {visiveis.map((c) => (
                <li key={c.id}>
                  <a className="item-conversa" href={`#/conversas/${c.id}`} aria-current={c.id === id ? 'true' : undefined}>
                    <span className="linha">
                      <span className="telefone">{c.telefone}</span>
                      <time className="quando" dateTime={c.atualizadaEm}>
                        {quandoCurto(c.atualizadaEm)}
                      </time>
                    </span>
                    <span className="previa">
                      {c.ultimaMensagem
                        ? `${PREFIXO_DA_PREVIA[c.ultimaMensagem.autor]}${c.ultimaMensagem.texto}`
                        : 'Sem mensagens'}
                    </span>
                    <span className="linha">
                      <SituacaoDaConversaMarca situacao={c.situacao} />
                      <span className="meta">{plural(c.mensagens, 'mensagem', 'mensagens')}</span>
                    </span>
                  </a>
                </li>
              ))}
            </ul>
          )}
        </section>

        {id ? (
          <Atendimento
            key={id}
            id={id}
            rascunhos={rascunhos.current}
            resumo={lista.dados?.find((c) => c.id === id)}
            aoMudarLista={() => void lista.atualizar()}
          />
        ) : (
          <section className="conversa sem-escolha" aria-label="Conversa">
            <Vazio>
              <strong>Escolha uma conversa.</strong> As que esperam por uma pessoa ficam no topo da lista.
            </Vazio>
          </section>
        )}
      </div>
    </>
  );
}

function AvisoDeConexao({ ultimaVez }: { ultimaVez: Date | null }) {
  return (
    <p className="aviso-linha" role="status">
      <CircleAlert aria-hidden="true" />
      <span>
        Sem resposta do atendente{ultimaVez ? ` desde ${horaDe(ultimaVez.toISOString())}` : ''}. Tentando de novo a cada
        5 segundos.
      </span>
    </p>
  );
}

function Atendimento({
  id,
  resumo,
  rascunhos,
  aoMudarLista,
}: {
  id: string;
  resumo?: ResumoDaConversa;
  rascunhos: Map<string, string>;
  aoMudarLista(): void;
}) {
  const { servidor, avisar, salvamentos } = useApp();
  const detalhe = useAtualizacao(() => servidor.detalharConversa(id), [servidor, id], { igual: mesmaConversa });
  // Mais devagar que a conversa (cada leitura custa chamadas ao servidor de ferramentas); sem
  // mudança, não redesenha (foco, texto e rolagem ficam).
  const agenda = useAtualizacao(() => servidor.agendaDaConversa(id), [servidor, id], {
    intervalo: INTERVALO_DA_AGENDA,
    igual: mesmaAgenda,
  });
  const todosOsSalvamentos = useSalvamentos();
  const andamentos = useMemo(() => andamentosDaConversa(todosOsSalvamentos, id), [todosOsSalvamentos, id]);
  const [apagando, definirApagando] = useState(false);
  const [devolvendo, definirDevolvendo] = useState(false);
  const irAoFim = useRef(false);
  const conversa = detalhe.dados;

  async function devolver() {
    if (!conversa) return;
    definirDevolvendo(true);
    try {
      await servidor.devolverConversa(id);
      detalhe.colocar({ ...conversa, situacao: 'com_agente' });
      avisar('Conversa devolvida ao atendente virtual.');
      aoMudarLista();
    } catch (erro) {
      avisar(`Não foi possível devolver. ${mensagemDe(erro)}`);
    } finally {
      definirDevolvendo(false);
    }
  }

  function aoEnviada(criada: MensagemDaConversa) {
    if (!conversa) return;
    irAoFim.current = true;
    detalhe.colocar({
      ...conversa,
      situacao: 'com_humano',
      atualizadaEm: criada.criadaEm,
      mensagens: [...conversa.mensagens, criada],
    });
    aoMudarLista();
  }

  if (!conversa) {
    return (
      <section className="conversa" aria-label="Conversa">
        <div className="conversa-topo">
          <a className="btn fantasma so-icone voltar" href="#/conversas" aria-label="Voltar para a lista">
            <ArrowLeft aria-hidden="true" />
          </a>
          <div>
            <p className="quem">{resumo?.telefone ?? <Osso largura={110} />}</p>
          </div>
        </div>
        <div className="mensagens">
          {detalhe.erro?.tipo === 'recusado' ? (
            <Vazio acoes={<button className="btn" onClick={() => irPara('/conversas')}>Voltar para a lista</button>}>
              <strong>Esta conversa não existe mais.</strong> Ela pode ter sido apagada.
            </Vazio>
          ) : detalhe.erro ? (
            <Falha erro={detalhe.erro} tentar={() => void detalhe.atualizar()} oQue="a conversa" />
          ) : (
            <p className="meta" aria-busy="true">Carregando a conversa…</p>
          )}
        </div>
      </section>
    );
  }

  return (
    <section className="conversa fio-conversa" aria-label={`Conversa com ${conversa.telefone}`}>
      <div className="conversa-topo">
        <a className="btn fantasma so-icone voltar" href="#/conversas" aria-label="Voltar para a lista">
          <ArrowLeft aria-hidden="true" />
        </a>
        <div className="quem-bloco">
          <p className="quem telefone">{conversa.telefone}</p>
          <p className="sub">
            <SituacaoDaConversaMarca situacao={conversa.situacao} />
          </p>
        </div>
        <div className="acoes">
          {conversa.situacao !== 'com_agente' && (
            <button className="btn" onClick={devolver} disabled={devolvendo}>
              <Undo2 aria-hidden="true" />
              {devolvendo ? 'Devolvendo…' : 'Devolver ao atendente'}
            </button>
          )}
          <Menu
            rotulo="Mais ações da conversa"
            itens={[
              {
                rotulo: 'Apagar conversa…',
                icone: <Trash2 aria-hidden="true" />,
                perigo: true,
                aoEscolher: () => definirApagando(true),
              },
            ]}
          />
        </div>
      </div>

      {detalhe.erro && <AvisoDeConexao ultimaVez={detalhe.ultimaVez} />}
      <HorariosECobrancas conversa={id} agenda={agenda.dados} erro={agenda.erro} semConexao={detalhe.erro !== null} />
      <ArquivosDaConversa
        conversa={id}
        arquivos={conversa.arquivos}
        andamentos={andamentos}
        ocupado={emAndamento(todosOsSalvamentos) !== null}
        salvar={(arquivo) => {
          const escolhido = conversa.arquivos.find((a) => a.id === arquivo);
          if (!escolhido) return;
          void salvamentos.salvar(
            { conversa: id, arquivo, nome: escolhido.nome, telefone: conversa.telefone },
            (c, a) => servidor.salvarArquivo(c, a),
          );
        }}
      />
      <Fio id={id} mensagens={conversa.mensagens} irAoFim={irAoFim} />
      <Responder
        key={id}
        id={id}
        situacao={conversa.situacao}
        rascunhos={rascunhos}
        aoEnviada={aoEnviada}
      />

      {apagando && (
        <ApagarConversa
          conversa={{ id, telefone: conversa.telefone, mensagens: conversa.mensagens.length }}
          aoFechar={() => definirApagando(false)}
          aoApagar={() => {
            aoMudarLista();
            irPara('/conversas');
          }}
        />
      )}
    </section>
  );
}

/** O histórico. Só desce sozinho se a pessoa já estava no fim; senão avisa que chegou mensagem nova. */
function Fio({
  id,
  mensagens,
  irAoFim,
}: {
  id: string;
  mensagens: MensagemDaConversa[];
  irAoFim: MutableRefObject<boolean>;
}) {
  const rolagem = useRef<HTMLDivElement>(null);
  const noFim = useRef(true);
  const antes = useRef<{ id: string | null; total: number }>({ id: null, total: 0 });
  const [novas, definirNovas] = useState(0);

  useLayoutEffect(() => {
    const el = rolagem.current;
    if (!el) return;
    const cresceu = mensagens.length - antes.current.total;
    if (antes.current.id !== id || noFim.current || irAoFim.current) {
      el.scrollTop = el.scrollHeight;
      noFim.current = true;
      irAoFim.current = false;
      definirNovas(0);
    } else if (cresceu > 0) {
      definirNovas((n) => n + cresceu);
    }
    antes.current = { id, total: mensagens.length };
  }, [id, mensagens.length, irAoFim]);

  // Os blocos acima do histórico (agenda, arquivos) podem crescer ou encolher numa atualização:
  // quem estava lendo o fim continua no fim; quem estava mais acima fica onde estava.
  useEffect(() => {
    const el = rolagem.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observador = new ResizeObserver(() => {
      if (noFim.current) el.scrollTop = el.scrollHeight;
    });
    observador.observe(el);
    return () => observador.disconnect();
  }, []);

  function descer() {
    const el = rolagem.current;
    if (el) el.scrollTop = el.scrollHeight;
    noFim.current = true;
    definirNovas(0);
  }

  return (
    <>
      <div
        className="mensagens fio"
        ref={rolagem}
        role="log"
        aria-label="Mensagens"
        tabIndex={0}
        onScroll={(evento) => {
          const el = evento.currentTarget;
          noFim.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
          if (noFim.current) definirNovas(0);
        }}
      >
        {mensagens.length === 0 && <p className="meta">Esta conversa ainda não tem mensagens.</p>}
        {mensagens.map((m, i) => {
          const anterior = mensagens[i - 1];
          const novoDia = !anterior || new Date(anterior.criadaEm).toDateString() !== new Date(m.criadaEm).toDateString();
          const seguida = !novoDia && anterior?.autor === m.autor;
          return (
            // A lista só cresce, em ordem cronológica: o índice é estável.
            <div key={i} style={{ display: 'contents' }}>
              {novoDia && <p className="dia">{diaDe(m.criadaEm)}</p>}
              {m.autor === 'sistema' ? (
                <p className="aviso-sistema">
                  <span className="so-leitor">Aviso do sistema: </span>
                  {m.texto}
                </p>
              ) : (
                <Fala mensagem={m} seguida={seguida} autor={m.autor} />
              )}
            </div>
          );
        })}
      </div>
      {novas > 0 && (
        <button className="btn novas" onClick={descer}>
          <ArrowDown aria-hidden="true" />
          {plural(novas, 'mensagem nova', 'mensagens novas')}
        </button>
      )}
    </>
  );
}

function Fala({
  mensagem,
  seguida,
  autor,
}: {
  mensagem: MensagemDaConversa;
  seguida: boolean;
  autor: Exclude<AutorDaMensagem, 'sistema'>;
}) {
  return (
    <div className="fala" data-autor={autor} data-seguida={seguida}>
      <p className={seguida ? 'autor so-leitor' : 'autor'}>{NOME_DO_AUTOR[autor]}</p>
      {/* Texto de terceiros: entra como texto, nunca como HTML. A quebra de linha vem do CSS. */}
      <p className="balao-fala">{mensagem.texto}</p>
      <p className="hora">
        <time dateTime={mensagem.criadaEm}>{horaDe(mensagem.criadaEm)}</time>
      </p>
      {mensagem.fontes.length > 0 && (
        <details className="fontes-fala">
          <summary>
            <ChevronRight aria-hidden="true" />
            {plural(mensagem.fontes.length, 'fonte', 'fontes')}
          </summary>
          <ol>
            {mensagem.fontes.map((fonte, i) => {
              const { titulo, corpo } = partesDoTrecho(fonte.trecho);
              return (
                <li key={i}>
                  <p className="cabeca">
                    <b>{fonte.documento}</b>
                    <span className="num" aria-label={`Nota ${score(fonte.score)}`}>{score(fonte.score)}</span>
                  </p>
                  <p className="texto">{titulo ? `${titulo}\n${corpo}` : corpo}</p>
                </li>
              );
            })}
          </ol>
        </details>
      )}
    </div>
  );
}

function Responder({
  id,
  situacao,
  rascunhos,
  aoEnviada,
}: {
  id: string;
  situacao: SituacaoDaConversa;
  rascunhos: Map<string, string>;
  aoEnviada(criada: MensagemDaConversa): void;
}) {
  const { servidor } = useApp();
  const [texto, definirTexto] = useState(() => rascunhos.get(id) ?? '');
  const [enviando, definirEnviando] = useState(false);
  const [falha, definirFalha] = useState<string | null>(null);
  const campo = useRef<HTMLTextAreaElement>(null);
  const limpo = texto.trim();

  function mudar(novo: string) {
    definirTexto(novo);
    if (novo) rascunhos.set(id, novo);
    else rascunhos.delete(id);
  }

  async function enviar() {
    if (!limpo || enviando) return;
    definirEnviando(true);
    definirFalha(null);
    try {
      const criada = await servidor.enviarMensagem(id, limpo);
      rascunhos.delete(id);
      definirTexto('');
      aoEnviada(criada);
    } catch (erro) {
      definirFalha(mensagemDe(erro)); // o texto fica no campo para tentar de novo
    } finally {
      definirEnviando(false);
      campo.current?.focus();
    }
  }

  const dica =
    situacao === 'com_humano'
      ? 'O atendente virtual está calado nesta conversa até você devolvê-la.'
      : 'Ao responder, o atendente virtual para de responder esta conversa até você devolvê-la.';

  return (
    <form
      className="compor responder"
      onSubmit={(evento) => {
        evento.preventDefault();
        void enviar();
      }}
    >
      {falha && (
        <p className="falha" role="alert">
          A mensagem não foi enviada. {falha}
        </p>
      )}
      <div className="campo-resposta">
        <textarea
          ref={campo}
          className="entrada"
          rows={2}
          value={texto}
          maxLength={LIMITE_DA_MENSAGEM}
          readOnly={enviando}
          onChange={(evento) => mudar(evento.target.value)}
          onKeyDown={(evento) => {
            if (evento.key === 'Enter' && !evento.shiftKey && !evento.nativeEvent.isComposing) {
              evento.preventDefault();
              void enviar();
            }
          }}
          aria-label="Responder como equipe"
          aria-describedby={`dica-${id}`}
          placeholder="Responder como equipe"
        />
        <button className="btn primario grande" type="submit" disabled={!limpo || enviando}>
          <SendHorizontal aria-hidden="true" />
          {enviando ? 'Enviando…' : 'Enviar'}
        </button>
      </div>
      <p className="meta" id={`dica-${id}`}>
        {dica} Enter envia; Shift+Enter quebra a linha.
        {texto.length > LIMITE_DA_MENSAGEM - 300 && ` ${texto.length} de ${LIMITE_DA_MENSAGEM} caracteres.`}
      </p>
    </form>
  );
}
