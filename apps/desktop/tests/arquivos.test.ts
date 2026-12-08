import { readFileSync } from 'node:fs';
import { chmod, lstat, mkdir, mkdtemp, readdir, readFile, readlink, rm, stat, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { afterEach, describe, expect, it } from 'vitest';

// @ts-expect-error módulo JavaScript do processo principal, sem tipos
import { gravarArquivo, opcoesDoDialogo, salvarArquivoDaConversa, telefoneSeguro } from '../electron/arquivos.mjs';
// @ts-expect-error módulo JavaScript do processo principal, sem tipos
import { criarBackend, nomeSeguro, TETO_DO_ARQUIVO } from '../electron/backend.mjs';

const ENDERECOS = { coreApi: 'http://localhost:8000', mcp: 'http://localhost:8001', agente: 'http://localhost:8002' };
// Valores obviamente falsos, só com o formato que o backend aceita.
const TOKEN = 'n'.repeat(40);
const TOKEN_DO_AGENTE = 'g'.repeat(40);
const CONVERSA = '00000000-0000-4000-9000-000000000001';
const ARQUIVO = '00000000-0000-4000-a001-000000000001';

const PDF = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x37, 0x0a]);
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00]);

type Chamada = { url: string; autorizacao?: string; aceita?: string };

/** Um servidor falso que responde um arquivo (ou um erro em JSON). */
function servidorDeArquivo(resposta: () => Response) {
  const chamadas: Chamada[] = [];
  const buscar = async (url: URL, opcoes: RequestInit) => {
    const cabecalhos = opcoes.headers as Record<string, string>;
    chamadas.push({ url: String(url), autorizacao: cabecalhos.authorization, aceita: cabecalhos.accept });
    return resposta();
  };
  return { chamadas, backend: criarBackend(ENDERECOS, buscar, { coreApi: TOKEN, agente: TOKEN_DO_AGENTE }) };
}

const arquivo = (bytes: BodyInit, tipo: string, nome = 'comprovante.pdf', extras: Record<string, string> = {}) =>
  new Response(bytes, {
    status: 200,
    headers: { 'content-type': tipo, 'content-disposition': `attachment; filename="${nome}"`, ...extras },
  });

const erro = (status: number, detail: string) => new Response(JSON.stringify({ detail }), { status });

/** Um corpo em pedaços, sem content-length: o teto tem que valer durante a leitura. */
function emPedacos(tamanho: number, pedaco = 1024 * 1024) {
  let enviados = 0;
  return new ReadableStream<Uint8Array>({
    pull(controle) {
      if (enviados >= tamanho) return controle.close();
      const parte = new Uint8Array(Math.min(pedaco, tamanho - enviados));
      if (enviados === 0) parte.set(PDF.subarray(0, Math.min(PDF.length, parte.length)));
      enviados += parte.length;
      controle.enqueue(parte);
    },
  });
}

describe('baixarArquivo (processo principal)', () => {
  it('baixa do serviço do atendente, com o token dele, e devolve tipo, nome saneado e bytes', async () => {
    const { backend, chamadas } = servidorDeArquivo(() => arquivo(PDF, 'application/pdf', 'comprovante do sinal.pdf'));
    const baixado = await backend.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO });
    expect(baixado).toEqual({ tipo: 'application/pdf', nome: 'comprovante do sinal.pdf', bytes: PDF });
    expect(chamadas).toEqual([
      {
        url: `http://localhost:8002/conversas/${CONVERSA}/arquivos/${ARQUIVO}`,
        autorizacao: `Bearer ${TOKEN_DO_AGENTE}`,
        aceita: 'application/pdf, image/jpeg, image/png',
      },
    ]);
    // O token do núcleo nunca vai junto.
    expect(JSON.stringify(chamadas)).not.toContain(TOKEN);
  });

  it('recusa id malformado antes de qualquer pedido', async () => {
    const { backend, chamadas } = servidorDeArquivo(() => arquivo(PDF, 'application/pdf'));
    for (const [conversa, arquivoId] of [
      ['../documentos', ARQUIVO],
      [CONVERSA, '../../health'],
      [CONVERSA, `${ARQUIVO}?x=1`],
      [CONVERSA, undefined],
      [42, ARQUIVO],
    ]) {
      await expect(backend.baixarArquivo({ conversa, arquivo: arquivoId })).rejects.toMatchObject({ tipo: 'invalido' });
    }
    await expect(backend.baixarArquivo(undefined)).rejects.toMatchObject({ tipo: 'invalido' });
    expect(chamadas).toEqual([]);
  });

  it('404 vira "não está mais no servidor"; rota inexistente vira "ainda não oferece"', async () => {
    const apagado = servidorDeArquivo(() => erro(404, 'Arquivo não encontrado.')).backend;
    await expect(apagado.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).rejects.toMatchObject({
      tipo: 'recusado',
      message: expect.stringContaining('não está mais no servidor'),
    });
    const antigo = servidorDeArquivo(() => erro(404, 'Not Found')).backend;
    await expect(antigo.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).rejects.toMatchObject({ tipo: 'nao_disponivel' });
  });

  it('401 explica onde conferir o token, sem mostrar o token', async () => {
    const { backend } = servidorDeArquivo(() => erro(401, 'Token ausente ou inválido.'));
    const falha = await backend.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO }).catch((e: Error) => e);
    expect(falha).toMatchObject({ tipo: 'recusado', message: expect.stringContaining('AGENT_TOKEN') });
    expect((falha as Error).message).not.toContain(TOKEN_DO_AGENTE);
  });

  it('sem o token do agente, não chega à rede', async () => {
    const chamadas: string[] = [];
    const backend = criarBackend(ENDERECOS, async (url: URL) => (chamadas.push(String(url)), arquivo(PDF, 'application/pdf')), { coreApi: TOKEN });
    await expect(backend.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).rejects.toMatchObject({
      tipo: 'recusado',
      message: expect.stringContaining('gerar_tokens.py'),
    });
    expect(chamadas).toEqual([]);
  });

  it('recusa tipo fora da lista, mesmo com o resto certo', async () => {
    for (const tipo of ['text/html', 'image/svg+xml', 'application/octet-stream', 'application/x-msdownload', '']) {
      const { backend } = servidorDeArquivo(() => arquivo(PDF, tipo));
      await expect(backend.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).rejects.toMatchObject({
        tipo: 'recusado',
        message: expect.stringContaining('só PDF, JPG e PNG'),
      });
    }
  });

  it('recusa conteúdo que não confere com o tipo declarado', async () => {
    const html = new TextEncoder().encode('<html><script>alert(1)</script></html>');
    for (const [bytes, tipo] of [[html, 'application/pdf'], [PDF, 'image/png'], [PNG, 'image/jpeg'], [new Uint8Array(0), 'application/pdf']] as const) {
      const { backend } = servidorDeArquivo(() => arquivo(bytes, tipo));
      await expect(backend.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).rejects.toMatchObject({
        tipo: 'recusado',
        message: expect.stringContaining('não confere'),
      });
    }
    const png = servidorDeArquivo(() => arquivo(PNG, 'image/png; charset=binary', 'foto.png')).backend;
    expect(await png.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).toMatchObject({ tipo: 'image/png', nome: 'foto.png' });
  });

  it('recusa acima do teto: pelo tamanho declarado e durante a leitura, se o declarado mentir', async () => {
    const declarado = servidorDeArquivo(() =>
      arquivo(PDF, 'application/pdf', 'a.pdf', { 'content-length': String(TETO_DO_ARQUIVO + 1) }),
    ).backend;
    await expect(declarado.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).rejects.toMatchObject({
      tipo: 'recusado',
      message: expect.stringContaining('25 MB'),
    });
    const semDeclarar = servidorDeArquivo(() => arquivo(emPedacos(TETO_DO_ARQUIVO + 1), 'application/pdf')).backend;
    await expect(semDeclarar.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).rejects.toMatchObject({
      tipo: 'recusado',
      message: expect.stringContaining('25 MB'),
    });
    const noTeto = servidorDeArquivo(() => arquivo(emPedacos(TETO_DO_ARQUIVO), 'application/pdf')).backend;
    expect((await noTeto.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).bytes.byteLength).toBe(TETO_DO_ARQUIVO);
  });

  it('sanea de novo o nome que vem no cabeçalho', async () => {
    const { backend } = servidorDeArquivo(() => arquivo(PDF, 'application/pdf', '..\\\\..\\\\boleto.exe'));
    expect((await backend.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).nome).toBe('boleto.pdf');
    const semNome = servidorDeArquivo(() => new Response(PNG, { status: 200, headers: { 'content-type': 'image/png' } })).backend;
    expect((await semNome.baixarArquivo({ conversa: CONVERSA, arquivo: ARQUIVO })).nome).toBe('imagem.png');
  });
});

describe('nomeSeguro', () => {
  it('tira caminho, controle e caracteres estranhos, e põe a extensão do tipo', () => {
    expect(nomeSeguro('../../etc/passwd', 'application/pdf')).toBe('passwd.pdf');
    expect(nomeSeguro('C:\\Users\\x\\foto.png', 'image/png')).toBe('foto.png');
    expect(nomeSeguro('nota\u0000fiscal\r\n.pdf', 'application/pdf')).toBe('nota_fiscal.pdf');
    expect(nomeSeguro('relatório "final".exe', 'application/pdf')).toBe('relatorio_final.pdf');
    expect(nomeSeguro('foto.jpeg', 'image/jpeg')).toBe('foto.jpg');
    expect(nomeSeguro('fatura\u202Egpj.exe', 'application/pdf')).toBe('fatura_gpj.pdf');
  });

  it('nunca devolve nome vazio, oculto, reservado no Windows ou comprido demais', () => {
    expect(nomeSeguro('', 'application/pdf')).toBe('documento.pdf');
    expect(nomeSeguro(null, 'image/png')).toBe('imagem.png');
    expect(nomeSeguro('...', 'image/jpeg')).toBe('imagem.jpg');
    expect(nomeSeguro('.bashrc', 'application/pdf')).toBe('bashrc.pdf');
    expect(nomeSeguro('CON.pdf', 'application/pdf')).toBe('arquivo_CON.pdf');
    expect(nomeSeguro('lpt1', 'image/png')).toBe('arquivo_lpt1.png');
    const longo = nomeSeguro(`${'a'.repeat(300)}.pdf`, 'application/pdf');
    expect(longo).toBe(`${'a'.repeat(80)}.pdf`);
    for (const nome of ['a/b', 'a\\b', '\u0007', '<x>', 'ção:*?|']) {
      expect(nomeSeguro(nome, 'application/pdf')).toMatch(/^[A-Za-z0-9][A-Za-z0-9._ -]*\.pdf$/);
    }
  });
});

describe('salvarArquivoDaConversa', () => {
  /** O diálogo e o disco falsos guardam o que receberam. */
  function meios({ caminho = '/Users/alguem/Downloads/comprovante.pdf' as string | null, falhaAoGravar = false } = {}) {
    const registro = {
      baixados: [] as unknown[],
      dialogos: [] as unknown[],
      gravados: [] as { caminho: string; bytes: Uint8Array }[],
    };
    return {
      registro,
      meios: {
        baixar: async (pedido: unknown) => {
          registro.baixados.push(pedido);
          return { tipo: 'application/pdf', nome: 'comprovante.pdf', bytes: PDF };
        },
        telefone: async () => '•••••••••4821',
        pasta: '/Users/alguem/Downloads',
        escolherCaminho: async (opcoes: unknown) => {
          registro.dialogos.push(opcoes);
          return caminho;
        },
        gravar: async (destino: string, bytes: Uint8Array) => {
          if (falhaAoGravar) throw Object.assign(new Error(`ENOSPC: no space left on device, open '${destino}'`), { code: 'ENOSPC' });
          registro.gravados.push({ caminho: destino, bytes });
        },
      },
    };
  }

  it('baixa, sugere o nome saneado com o filtro do tipo e grava só onde a pessoa escolheu', async () => {
    const { meios: m, registro } = meios();
    expect(await salvarArquivoDaConversa(CONVERSA, ARQUIVO, m)).toEqual({ salvo: true, nome: 'comprovante.pdf' });
    expect(registro.baixados).toEqual([{ conversa: CONVERSA, arquivo: ARQUIVO }]);
    expect(registro.dialogos).toEqual([
      {
        title: 'Salvar arquivo do cliente •••••••••4821',
        message: 'Arquivo que o cliente •••••••••4821 mandou pelo WhatsApp.',
        buttonLabel: 'Salvar',
        defaultPath: '/Users/alguem/Downloads/comprovante.pdf',
        filters: [{ name: 'PDF', extensions: ['pdf'] }],
        properties: ['createDirectory', 'showOverwriteConfirmation'],
      },
    ]);
    expect(registro.gravados).toEqual([{ caminho: '/Users/alguem/Downloads/comprovante.pdf', bytes: PDF }]);
  });

  it('cancelar o diálogo não é erro e não grava nada', async () => {
    const { meios: m, registro } = meios({ caminho: null });
    expect(await salvarArquivoDaConversa(CONVERSA, ARQUIVO, m)).toEqual({ salvo: false });
    expect(registro.gravados).toEqual([]);
  });

  it('id malformado é recusado antes do download', async () => {
    const { meios: m, registro } = meios();
    for (const [conversa, arquivoId] of [['x', ARQUIVO], [CONVERSA, '../x'], [null, null], [CONVERSA, { id: ARQUIVO }]]) {
      await expect(salvarArquivoDaConversa(conversa, arquivoId, m)).rejects.toMatchObject({ tipo: 'invalido' });
    }
    expect(registro.baixados).toEqual([]);
  });

  it('não grava com extensão de outro tipo nem em caminho relativo', async () => {
    for (const caminho of ['/tmp/comprovante.html', '/tmp/comprovante.pdf.exe', '/tmp/comprovante', 'comprovante.pdf']) {
      const { meios: m, registro } = meios({ caminho });
      await expect(salvarArquivoDaConversa(CONVERSA, ARQUIVO, m)).rejects.toMatchObject({ tipo: 'invalido' });
      expect(registro.gravados).toEqual([]);
    }
    const { meios: m } = meios({ caminho: '/tmp/Comprovante.PDF' });
    expect(await salvarArquivoDaConversa(CONVERSA, ARQUIVO, m)).toEqual({ salvo: true, nome: 'Comprovante.PDF' });
  });

  it('falha no disco vira mensagem clara, sem o caminho nem o detalhe do sistema', async () => {
    const { meios: m } = meios({ falhaAoGravar: true });
    const falha = await salvarArquivoDaConversa(CONVERSA, ARQUIVO, m).catch((e: Error) => e);
    expect(falha).toMatchObject({ tipo: 'erro', message: expect.stringContaining('Não consegui gravar') });
    expect((falha as Error).message).not.toMatch(/alguem|ENOSPC|Downloads/);
  });

  it('erro do download (404, tipo, tamanho) chega como veio e o diálogo nem abre', async () => {
    const { meios: m, registro } = meios();
    const backend = servidorDeArquivo(() => erro(404, 'Arquivo não encontrado.')).backend;
    await expect(
      salvarArquivoDaConversa(CONVERSA, ARQUIVO, { ...m, baixar: (p: unknown) => backend.baixarArquivo(p) }),
    ).rejects.toMatchObject({ tipo: 'recusado', message: expect.stringContaining('não está mais no servidor') });
    expect(registro.dialogos).toEqual([]);
  });
});

describe('opcoesDoDialogo', () => {
  it('diz de qual conversa é o arquivo, com o telefone mascarado do servidor', () => {
    const opcoes = opcoesDoDialogo({ nome: 'foto.png', tipo: 'image/png', telefone: '•••••••••0377', pasta: '/Users/alguem/Downloads' });
    expect(opcoes.title).toBe('Salvar arquivo do cliente •••••••••0377');
    expect(opcoes.message).toContain('•••••••••0377');
    expect(opcoes.filters).toEqual([{ name: 'Imagem PNG', extensions: ['png'] }]);
    expect(opcoesDoDialogo({ nome: 'a.jpg', tipo: 'image/jpeg', telefone: null, pasta: '/p' })).toMatchObject({
      title: 'Salvar arquivo do cliente',
      filters: [{ name: 'Imagem JPG', extensions: ['jpg', 'jpeg'] }],
    });
  });

  it('o defaultPath fica na pasta sugerida, com o nome saneado de novo', () => {
    const pasta = '/Users/alguem/Downloads';
    for (const [nome, tipo, esperado] of [
      ['../../.ssh/authorized_keys', 'application/pdf', 'authorized_keys.pdf'],
      ['/etc/passwd', 'image/png', 'passwd.png'],
      ['nota\u0000fiscal\r\n.exe', 'application/pdf', 'nota_fiscal.pdf'],
      ['', 'image/jpeg', 'imagem.jpg'],
    ]) {
      const { defaultPath } = opcoesDoDialogo({ nome, tipo, telefone: '•••1', pasta });
      expect(defaultPath).toBe(path.join(pasta, esperado));
      expect(path.dirname(defaultPath)).toBe(pasta);
    }
  });

  it('o telefone só leva o que um número mascarado tem', () => {
    expect(telefoneSeguro('•••••••••4821')).toBe('•••••••••4821');
    expect(telefoneSeguro('+55 (11) 9••••-4821')).toBe('+55 (11) 9••••-4821');
    expect(telefoneSeguro('•••4821\u202E\n<b>x</b>')).toBe('•••4821');
    expect(telefoneSeguro('x'.repeat(10))).toBeNull();
    expect(telefoneSeguro(undefined)).toBeNull();
    expect(telefoneSeguro('9'.repeat(80))).toHaveLength(32);
  });
});

describe('gravarArquivo (disco de verdade)', () => {
  const pastas: string[] = [];
  afterEach(async () => {
    for (const pasta of pastas.splice(0)) await rm(pasta, { recursive: true, force: true });
  });
  const pastaNova = async () => {
    const pasta = await mkdtemp(path.join(tmpdir(), 'atende-gravar-'));
    pastas.push(pasta);
    return pasta;
  };
  const sobras = async (pasta: string) => (await readdir(pasta)).filter((nome) => nome.endsWith('.parcial'));
  const modo = async (caminho: string) => (await stat(caminho)).mode & 0o777;
  const naoWindows = process.platform !== 'win32';

  it('cria o arquivo com o conteúdo e só para a conta de quem salvou', async () => {
    const pasta = await pastaNova();
    const destino = path.join(pasta, 'comprovante.pdf');
    await gravarArquivo(destino, PDF);
    expect(new Uint8Array(await readFile(destino))).toEqual(PDF);
    if (naoWindows) expect(await modo(destino)).toBe(0o600);
    expect(await sobras(pasta)).toEqual([]);
  });

  it.runIf(naoWindows)('substituir um arquivo 0644 deixa 0600 e o conteúdo novo', async () => {
    const pasta = await pastaNova();
    const destino = path.join(pasta, 'comprovante.pdf');
    await writeFile(destino, 'conteúdo antigo');
    await chmod(destino, 0o644);
    await gravarArquivo(destino, PDF);
    expect(await modo(destino)).toBe(0o600);
    expect(new Uint8Array(await readFile(destino))).toEqual(PDF);
  });

  it.runIf(naoWindows)('se o escolhido é um link simbólico, o link é trocado e o alvo fica intacto', async () => {
    const pasta = await pastaNova();
    const alvo = path.join(pasta, 'zshrc');
    await writeFile(alvo, 'export PATH=/usr/bin\n');
    const link = path.join(pasta, 'comprovante.pdf');
    await symlink(alvo, link);
    expect(await readlink(link)).toBe(alvo);
    await gravarArquivo(link, PDF);
    expect(await readFile(alvo, 'utf8')).toBe('export PATH=/usr/bin\n');
    expect((await lstat(link)).isSymbolicLink()).toBe(false);
    expect(new Uint8Array(await readFile(link))).toEqual(PDF);
  });

  it('falha no meio não perde o original nem deixa temporário', async () => {
    const pasta = await pastaNova();
    // Uma pasta com conteúdo no lugar do arquivo: a troca de lugar falha depois de gravar o temporário.
    const destino = path.join(pasta, 'comprovante.pdf');
    await mkdir(destino);
    await writeFile(path.join(destino, 'dentro.txt'), 'original');
    await expect(gravarArquivo(destino, PDF)).rejects.toThrow();
    expect(await readFile(path.join(destino, 'dentro.txt'), 'utf8')).toBe('original');
    expect(await sobras(pasta)).toEqual([]);
    // Pasta que não existe: falha antes de criar qualquer coisa.
    await expect(gravarArquivo(path.join(pasta, 'nao-existe', 'a.pdf'), PDF)).rejects.toThrow();
    expect(await sobras(pasta)).toEqual([]);
  });

  it('pelo salvar de ponta a ponta, a gravação padrão é esta', async () => {
    const pasta = await pastaNova();
    const destino = path.join(pasta, 'escolhido.pdf');
    const resultado = await salvarArquivoDaConversa(CONVERSA, ARQUIVO, {
      baixar: async () => ({ tipo: 'application/pdf', nome: 'comprovante.pdf', bytes: PDF }),
      telefone: async () => '•••••••••4821',
      pasta,
      escolherCaminho: async () => destino,
    });
    expect(resultado).toEqual({ salvo: true, nome: 'escolhido.pdf' });
    expect(new Uint8Array(await readFile(destino))).toEqual(PDF);
    expect(await sobras(pasta)).toEqual([]);
  });
});

describe('canal da tela', () => {
  it('baixarArquivo não está entre as operações que a tela pode chamar: os bytes nunca vão para ela', () => {
    // main.mjs importa o Electron e não roda no vitest; a lista de operações é conferida pelo texto.
    const main = readFileSync(new URL('../electron/main.mjs', import.meta.url), 'utf8');
    const lista = /const METODOS = new Set\(\[([\s\S]*?)\]\)/.exec(main)?.[1] ?? '';
    expect(lista).toContain("'detalharConversa'");
    expect(lista).not.toContain('baixarArquivo');
    const preload = readFileSync(new URL('../electron/preload.cjs', import.meta.url), 'utf8');
    expect(preload).toContain("ipcRenderer.invoke('atende:salvar-arquivo', conversa, arquivo)");
  });
});
