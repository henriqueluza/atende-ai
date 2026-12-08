import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { ErroDoServidor, type ArquivoDaConversa, type Conversa, type ResultadoDoSalvar } from '../src/api';
import {
  andamentosDaConversa,
  avisoDoSalvamento,
  criarSalvamentos,
  emAndamento,
  type Salvamento,
} from '../src/api/salvamentos';
import { ArquivosDaConversa, PainelDeArquivos, textoDoAndamento } from '../src/screens/ArquivosDaConversa';
import { mesmaConversa } from '../src/screens/Conversas';

const CONVERSA = '00000000-0000-4000-9000-000000000001';
const OUTRA = '00000000-0000-4000-9000-000000000002';
const ARQUIVOS: ArquivoDaConversa[] = [
  { id: '00000000-0000-4000-a001-000000000001', nome: 'comprovante-do-sinal.pdf', tipo: 'application/pdf', tamanho: 186_412, criadoEm: '2026-11-27T10:04:00Z' },
  { id: '00000000-0000-4000-a001-000000000002', nome: '<img src=x onerror=alert(1)>.jpg', tipo: 'image/jpeg', tamanho: 1_482_115, criadoEm: '2026-11-27T10:05:00Z' },
];
const DA_OUTRA: ArquivoDaConversa[] = [
  { id: '00000000-0000-4000-a002-000000000001', nome: 'receita.png', tipo: 'image/png', tamanho: 9_000, criadoEm: '2026-11-27T11:00:00Z' },
];
const TELEFONES: Record<string, string> = { [CONVERSA]: '•••••••••4821', [OUTRA]: '•••••••••0377' };

const desenhar = (arquivos: ArquivoDaConversa[]) =>
  renderToStaticMarkup(
    <ArquivosDaConversa conversa={CONVERSA} arquivos={arquivos} andamentos={{}} ocupado={false} salvar={() => {}} />,
  );

describe('lista de arquivos na conversa aberta', () => {
  it('mostra nome, tipo, tamanho legível e data de cada arquivo, com um botão de salvar por arquivo', () => {
    const html = desenhar(ARQUIVOS);
    expect(html).toContain('Arquivos do cliente');
    expect(html).toContain('comprovante-do-sinal.pdf');
    expect(html).toContain('>PDF<');
    expect(html).toContain('>JPG<');
    expect(html).toContain('182 KB');
    expect(html).toContain('1,4 MB');
    expect(html).toContain('<time dateTime="2026-11-27T10:04:00Z">');
    expect(html.match(/aria-label="Salvar /g)).toHaveLength(2);
    expect(html).toContain('aria-label="Salvar comprovante-do-sinal.pdf"');
    // cada botão aponta para a sua linha de andamento, que é uma região viva
    expect(html.match(/role="status"/g)).toHaveLength(2);
    expect(html).toContain('aria-expanded="true"');
  });

  it('o nome vindo do cliente entra como texto, nunca como HTML, e o conteúdo nunca é mostrado', () => {
    const html = desenhar(ARQUIVOS);
    expect(html).not.toContain('<img');
    expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;.jpg');
    expect(html).not.toMatch(/<iframe|<object|<embed|blob:|data:/);
  });

  it('conversa sem arquivo (ou de servidor antigo, que dá lista vazia) não mostra seção nenhuma', () => {
    expect(desenhar([])).toBe('');
  });

  it('o andamento diz salvando, salvo, falhou ou exemplo; cancelado não deixa mensagem', () => {
    expect(textoDoAndamento(undefined)).toBe('');
    expect(textoDoAndamento({ fase: 'salvando' })).toBe('Salvando…');
    expect(textoDoAndamento({ fase: 'salvo', nome: 'a.pdf' })).toBe('Salvo como a.pdf.');
    expect(textoDoAndamento({ fase: 'falhou', motivo: 'Este arquivo não está mais no servidor.' })).toBe('Não foi salvo. Este arquivo não está mais no servidor.');
    expect(textoDoAndamento({ fase: 'exemplo' })).toContain('Arquivo de exemplo');
  });

  it('a atualização de 5 em 5 segundos troca a conversa quando chega arquivo novo', () => {
    const antes: Conversa = {
      id: CONVERSA, telefone: '•••••••••4821', situacao: 'aguardando_humano', criadaEm: '2026-11-27T10:00:00Z',
      atualizadaEm: '2026-11-27T10:05:00Z', mensagens: [], arquivos: [ARQUIVOS[0]],
    };
    expect(mesmaConversa(antes, { ...antes, arquivos: [ARQUIVOS[0]] })).toBe(true);
    expect(mesmaConversa(antes, { ...antes, arquivos: ARQUIVOS })).toBe(false);
    expect(mesmaConversa(antes, { ...antes, arquivos: [] })).toBe(false);
  });
});

// --- Interação ---
// O projeto não tem DOM de teste (jsdom etc.) e não entra dependência nova. O painel não tem
// estado próprio: os testes o desenham como a tela Conversas desenha, acham o botão pelo rótulo
// acessível, chamam o onClick dele e desenham de novo com o estado do armazém de salvamentos
// (o mesmo que o App usa).

function* elementos(no: ReactNode): Generator<ReactElement<Record<string, unknown>>> {
  if (Array.isArray(no)) for (const filho of no) yield* elementos(filho);
  else if (isValidElement<Record<string, unknown>>(no)) {
    yield no;
    yield* elementos(no.props.children as ReactNode);
  }
}

/** Um servidor cujo salvar só termina quando o teste manda. */
function servidorControlado() {
  const pendentes = new Map<string, { resolver(r: ResultadoDoSalvar): void; rejeitar(e: unknown): void }>();
  const pedidos: [string, string][] = [];
  const noServidor = (conversa: string, arquivo: string) =>
    new Promise<ResultadoDoSalvar>((resolver, rejeitar) => {
      pedidos.push([conversa, arquivo]);
      pendentes.set(arquivo, { resolver, rejeitar });
    });
  return { pendentes, pedidos, noServidor };
}

function aplicativo() {
  const avisos: string[] = [];
  const servidor = servidorControlado();
  const salvamentos = criarSalvamentos({
    aoTerminar: (s: Salvamento) => {
      const texto = avisoDoSalvamento(s);
      if (texto) avisos.push(texto);
    },
  });
  const arquivosDe = (conversa: string) => (conversa === CONVERSA ? ARQUIVOS : DA_OUTRA);
  /** Desenha a conversa aberta como Conversas.tsx: andamentos e bloqueio vêm do armazém. */
  const abrir = (conversa: string, arquivos = arquivosDe(conversa)) => {
    const arvore = PainelDeArquivos({
      conversa,
      arquivos,
      aberta: true,
      alternar: () => {},
      andamentos: andamentosDaConversa(salvamentos.estado(), conversa),
      ocupado: emAndamento(salvamentos.estado()) !== null,
      salvar: (arquivo) => {
        const escolhido = arquivos.find((a) => a.id === arquivo)!;
        void salvamentos.salvar({ conversa, arquivo, nome: escolhido.nome, telefone: TELEFONES[conversa] }, servidor.noServidor);
      },
    });
    const botoes = [...elementos(arvore)].filter((e) => e.type === 'button' && e.props.className === 'btn');
    return {
      html: arvore ? renderToStaticMarkup(arvore) : '',
      botao: (nome: string) => botoes.find((b) => String(b.props['aria-label']).endsWith(` ${nome}`))!,
      clicar(nome: string) {
        (this.botao(nome).props.onClick as () => void)();
      },
    };
  };
  const terminar = async () => new Promise((r) => setTimeout(r, 0));
  return { avisos, servidor, salvamentos, abrir, terminar };
}

describe('salvar um arquivo (interação)', () => {
  const PDF = ARQUIVOS[0];
  const FOTO = ARQUIVOS[1];

  it('clique: salvando, depois salvo, com aviso que diz de quem é o arquivo', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    expect(app.servidor.pedidos).toEqual([[CONVERSA, PDF.id]]);
    let tela = app.abrir(CONVERSA);
    expect(tela.html).toContain('Salvando…');
    expect(tela.botao(PDF.nome).props['aria-label']).toBe(`Salvando ${PDF.nome}`);
    expect(tela.botao(PDF.nome).props['aria-disabled']).toBe(true);

    app.servidor.pendentes.get(PDF.id)!.resolver({ situacao: 'salvo', nome: 'comprovante.pdf' });
    await app.terminar();
    tela = app.abrir(CONVERSA);
    expect(tela.html).toContain('Salvo como comprovante.pdf.');
    expect(tela.html).toContain('data-fase="salvo"');
    expect(tela.botao(PDF.nome).props['aria-disabled']).toBeUndefined();
    expect(app.avisos).toEqual(['Arquivo de •••••••••4821 salvo como comprovante.pdf.']);
  });

  it('falhou: a mensagem do servidor aparece na linha e no aviso; dá para tentar de novo', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    app.servidor.pendentes.get(PDF.id)!.rejeitar(new ErroDoServidor('recusado', 'Este arquivo não está mais no servidor.'));
    await app.terminar();
    const tela = app.abrir(CONVERSA);
    expect(tela.html).toContain('Não foi salvo. Este arquivo não está mais no servidor.');
    expect(tela.html).toContain('data-fase="falhou"');
    expect(app.avisos[0]).toBe(`O arquivo ${PDF.nome}, de •••••••••4821, não foi salvo. Este arquivo não está mais no servidor.`);
    tela.clicar(PDF.nome);
    expect(app.servidor.pedidos).toHaveLength(2);
  });

  it('erro inesperado não vaza detalhe: vira mensagem genérica', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    app.servidor.pendentes.get(PDF.id)!.rejeitar(new TypeError('Cannot read properties of undefined (reading "x")'));
    await app.terminar();
    expect(app.abrir(CONVERSA).html).toContain('Não foi salvo. Algo deu errado. Tente de novo.');
  });

  it('cancelado: volta como estava, sem erro e sem aviso', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    app.servidor.pendentes.get(PDF.id)!.resolver({ situacao: 'cancelado' });
    await app.terminar();
    const tela = app.abrir(CONVERSA);
    expect(tela.html).not.toMatch(/Salvando|Salvo|Não foi salvo/);
    expect(app.salvamentos.estado()).toEqual({});
    expect(app.avisos).toEqual([]);
  });

  it('exemplo: diz que é arquivo de exemplo', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    app.servidor.pendentes.get(PDF.id)!.resolver({ situacao: 'exemplo' });
    await app.terminar();
    expect(app.abrir(CONVERSA).html).toContain('Arquivo de exemplo');
    expect(app.avisos).toEqual([`${PDF.nome} é um arquivo de exemplo: nada foi salvo.`]);
  });

  it('enquanto um arquivo salva, os outros botões ficam bloqueados, nesta e nas outras conversas', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    const tela = app.abrir(CONVERSA);
    expect(tela.botao(FOTO.nome).props['aria-disabled']).toBe(true);
    tela.clicar(FOTO.nome);
    const outra = app.abrir(OUTRA);
    expect(outra.botao(DA_OUTRA[0].nome).props['aria-disabled']).toBe(true);
    outra.clicar(DA_OUTRA[0].nome);
    // Mesmo chamando o armazém direto, um segundo pedido é ignorado.
    await app.salvamentos.salvar({ conversa: CONVERSA, arquivo: FOTO.id, nome: FOTO.nome, telefone: 'x' }, app.servidor.noServidor);
    expect(app.servidor.pedidos).toEqual([[CONVERSA, PDF.id]]);
    app.servidor.pendentes.get(PDF.id)!.resolver({ situacao: 'cancelado' });
    await app.terminar();
    app.abrir(CONVERSA).clicar(FOTO.nome);
    expect(app.servidor.pedidos).toEqual([[CONVERSA, PDF.id], [CONVERSA, FOTO.id]]);
  });

  it('o andamento sobrevive à atualização de 5 s (lista nova, mesmos ids)', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    const atualizada = ARQUIVOS.map((a) => ({ ...a })); // objetos novos, como chegam a cada 5 s
    expect(app.abrir(CONVERSA, atualizada).html).toContain('Salvando…');
    app.servidor.pendentes.get(PDF.id)!.resolver({ situacao: 'salvo', nome: 'c.pdf' });
    await app.terminar();
    expect(app.abrir(CONVERSA, [...atualizada, ...DA_OUTRA]).html).toContain('Salvo como c.pdf.');
  });

  it('trocar de conversa durante o salvamento: a outra não mostra andamento, a original mostra o resultado ao voltar e o aviso diz de quem é', async () => {
    const app = aplicativo();
    app.abrir(CONVERSA).clicar(PDF.nome);
    // A pessoa abre outra conversa enquanto o arquivo baixa e o diálogo está aberto.
    const outra = app.abrir(OUTRA);
    expect(outra.html).not.toMatch(/Salvando…|Salvo como/);
    expect(emAndamento(app.salvamentos.estado())).toMatchObject({ conversa: CONVERSA, telefone: '•••••••••4821', nome: PDF.nome });
    app.servidor.pendentes.get(PDF.id)!.resolver({ situacao: 'salvo', nome: 'comprovante.pdf' });
    await app.terminar();
    expect(app.abrir(OUTRA).html).not.toContain('Salvo como');
    expect(app.abrir(CONVERSA).html).toContain('Salvo como comprovante.pdf.');
    expect(app.avisos).toEqual(['Arquivo de •••••••••4821 salvo como comprovante.pdf.']);
  });

  it('o armazém avisa quem assina a cada mudança (é assim que o App e a barra se atualizam)', async () => {
    const app = aplicativo();
    let mudancas = 0;
    const parar = app.salvamentos.assinar(() => mudancas++);
    app.abrir(CONVERSA).clicar(PDF.nome);
    expect(mudancas).toBe(1);
    app.servidor.pendentes.get(PDF.id)!.resolver({ situacao: 'salvo', nome: 'c.pdf' });
    await app.terminar();
    expect(mudancas).toBe(2);
    parar();
    app.abrir(CONVERSA).clicar(FOTO.nome);
    expect(mudancas).toBe(2);
  });
});
