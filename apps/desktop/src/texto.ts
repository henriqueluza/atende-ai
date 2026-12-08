// Formatação de números, datas e plurais em português do Brasil.

const numero = new Intl.NumberFormat('pt-BR');
const duasCasas = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const umaCasa = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const hora = new Intl.DateTimeFormat('pt-BR', { hour: '2-digit', minute: '2-digit' });
const diaMes = new Intl.DateTimeFormat('pt-BR', { day: 'numeric', month: 'short' });
const diaMesAno = new Intl.DateTimeFormat('pt-BR', { day: 'numeric', month: 'short', year: 'numeric' });

export const inteiro = (valor: number) => numero.format(valor);
export const score = (valor: number) => duasCasas.format(valor);
export const porcento = (fracao: number) => `${umaCasa.format(fracao * 100)}%`;
export const pontos = (fracao: number) => umaCasa.format(Math.abs(fracao) * 100);

export function plural(quantidade: number, um: string, varios: string): string {
  return `${inteiro(quantidade)} ${quantidade === 1 ? um : varios}`;
}

const mesmoDia = (a: Date, b: Date) => a.toDateString() === b.toDateString();

/** "Hoje, 08:47", "Ontem, 18:02", "14 de nov." */
export function quando(iso: string | null, agora = new Date()): string {
  if (!iso) return '–';
  const data = new Date(iso);
  if (Number.isNaN(data.getTime())) return '–';
  if (mesmoDia(data, agora)) return `Hoje, ${hora.format(data)}`;
  const ontem = new Date(agora);
  ontem.setDate(agora.getDate() - 1);
  if (mesmoDia(data, ontem)) return `Ontem, ${hora.format(data)}`;
  return data.getFullYear() === agora.getFullYear() ? diaMes.format(data) : diaMesAno.format(data);
}

export const dataCurta = (iso: string) => {
  const data = new Date(iso);
  return Number.isNaN(data.getTime()) ? '–' : diaMes.format(data);
};

export function tamanho(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${umaCasa.format(bytes / 1024 / 1024)} MB`;
}

/** Divide o trecho em título (primeira linha) e corpo, como o chunking por título produz. */
export function partesDoTrecho(texto: string): { titulo: string | null; corpo: string } {
  const [primeira, ...resto] = texto.split('\n');
  if (!resto.length || primeira.length > 80) return { titulo: null, corpo: texto };
  return { titulo: primeira.replace(/^#+\s*/, ''), corpo: resto.join('\n').trim() };
}

/** "14:05" */
export function horaDe(iso: string): string {
  const data = new Date(iso);
  return Number.isNaN(data.getTime()) ? '–' : hora.format(data);
}

/** "Hoje", "Ontem" ou "14 de nov.": o rótulo do dia nos separadores da conversa. */
export function diaDe(iso: string, agora = new Date()): string {
  const data = new Date(iso);
  if (Number.isNaN(data.getTime())) return '–';
  if (mesmoDia(data, agora)) return 'Hoje';
  const ontem = new Date(agora);
  ontem.setDate(agora.getDate() - 1);
  if (mesmoDia(data, ontem)) return 'Ontem';
  return data.getFullYear() === agora.getFullYear() ? diaMes.format(data) : diaMesAno.format(data);
}

/** Na lista: hora se for de hoje, senão o dia. */
export function quandoCurto(iso: string, agora = new Date()): string {
  const data = new Date(iso);
  if (Number.isNaN(data.getTime())) return '–';
  return mesmoDia(data, agora) ? hora.format(data) : diaDe(iso, agora);
}

const moeda = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });

/** "R$ 160,00". O valor chega em centavos inteiros: nada de conta com fração de real. */
export const reais = (centavos: number) => moeda.format(centavos / 100);

// Horários da agenda chegam como "AAAA-MM-DDTHH:MM" no fuso do negócio, sem fuso no texto.
// São lidos como relógio de parede, em UTC, para nunca serem convertidos para o fuso da máquina.
const DO_HORARIO = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/;
const diaDaSemana = new Intl.DateTimeFormat('pt-BR', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });
const diaDaSemanaComAno = new Intl.DateTimeFormat('pt-BR', {
  weekday: 'short',
  day: 'numeric',
  month: 'short',
  year: 'numeric',
  timeZone: 'UTC',
});

function partesDoHorario(texto: string) {
  const partes = DO_HORARIO.exec(texto);
  if (!partes) return null;
  const [ano, mes, dia] = partes.slice(1, 4).map(Number);
  return { data: new Date(Date.UTC(ano, mes - 1, dia)), ano, hora: `${partes[4]}:${partes[5]}` };
}

/** "qui., 10 de dez." (com o ano se não for o ano corrente). */
export function diaDoHorario(texto: string, agora = new Date()): string {
  const partes = partesDoHorario(texto);
  if (!partes) return '–';
  const dia = partes.ano === agora.getFullYear() ? diaDaSemana : diaDaSemanaComAno;
  return dia.format(partes.data);
}

/** "15:00": só a hora de início, como chega (sem conversão de fuso). */
export function horaDoHorario(texto: string): string {
  return partesDoHorario(texto)?.hora ?? '–';
}

/** "10:00 às 12:00" (um traço se algum dos dois não for horário). */
export function faixaDoHorario(inicio: string, fim: string): string {
  const de = partesDoHorario(inicio);
  const ate = partesDoHorario(fim);
  return de && ate ? `${de.hora} às ${ate.hora}` : '–';
}
