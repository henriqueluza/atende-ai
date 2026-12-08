// Salvar um arquivo que o cliente mandou pelo WhatsApp. Tudo acontece no processo principal:
// a tela manda só os dois ids e recebe só o resultado (salvo e com que nome, ou cancelado).
// O conteúdo nunca é aberto, executado nem mostrado: só é gravado onde a pessoa escolheu.

import { randomBytes } from 'node:crypto';
import { rename, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { ehIdentificador, ErroBackend, nomeSeguro, TIPOS_DE_ARQUIVO } from './backend.mjs';

/** O telefone mascarado que o servidor devolve (ex.: •••••••••4821), sem nada que não seja dele. */
export function telefoneSeguro(valor) {
  if (typeof valor !== 'string') return null;
  const limpo = valor.replace(/[^0-9•*+() -]/g, '').trim().slice(0, 32);
  return limpo || null;
}

/**
 * As opções do diálogo de salvar. O nome sugerido é saneado de novo, e o diálogo diz de qual
 * conversa é o arquivo: quem trocou de conversa enquanto ele baixava não arquiva o documento de
 * um cliente achando que é de outro.
 */
export function opcoesDoDialogo({ nome, tipo, telefone, pasta }) {
  const conhecido = TIPOS_DE_ARQUIVO[tipo];
  const quem = telefoneSeguro(telefone);
  return {
    title: quem ? `Salvar arquivo do cliente ${quem}` : 'Salvar arquivo do cliente',
    message: quem
      ? `Arquivo que o cliente ${quem} mandou pelo WhatsApp.`
      : 'Arquivo que o cliente mandou pelo WhatsApp.',
    buttonLabel: 'Salvar',
    defaultPath: path.join(pasta, nomeSeguro(nome, tipo)),
    filters: [{ name: conhecido.nome, extensions: [...conhecido.extensoes] }],
    properties: ['createDirectory', 'showOverwriteConfirmation'],
  };
}

/**
 * Grava num temporário novo da mesma pasta (nome aleatório, criado agora, só para a conta de quem
 * salvou) e troca de lugar com o escolhido. Assim:
 * - o arquivo final fica 0600 mesmo substituindo um que era 0644 (no Windows o modo quase não vale);
 * - se o escolhido é um link simbólico, o link é trocado e o alvo dele fica intacto;
 * - uma falha no meio não trunca o arquivo que já existia nem deixa temporário para trás.
 */
export async function gravarArquivo(caminho, bytes) {
  const temporario = path.join(path.dirname(caminho), `.atende-${randomBytes(12).toString('hex')}.parcial`);
  try {
    await writeFile(temporario, bytes, { flag: 'wx', mode: 0o600 });
    await rename(temporario, caminho);
  } catch (erro) {
    await rm(temporario, { force: true }).catch(() => {});
    throw erro;
  }
}

/**
 * @param {unknown} conversa id da conversa (vem da tela: não confiável)
 * @param {unknown} arquivo id do arquivo (idem)
 * @param {{
 *   baixar(pedido: {conversa: string, arquivo: string}): Promise<{tipo: string, nome: string, bytes: Uint8Array}>,
 *   telefone(conversa: string): Promise<unknown>,
 *   pasta: string,
 *   escolherCaminho(opcoes: ReturnType<typeof opcoesDoDialogo>): Promise<string | null>,
 *   gravar?(caminho: string, bytes: Uint8Array): Promise<void>,
 * }} meios o download e o telefone (do servidor), a pasta sugerida, o diálogo e a gravação
 * @returns {Promise<{salvo: true, nome: string} | {salvo: false}>}
 */
export async function salvarArquivoDaConversa(conversa, arquivo, meios) {
  // Antes de qualquer pedido: só dois UUIDs, nada mais entra na URL.
  if (!ehIdentificador(conversa) || !ehIdentificador(arquivo)) {
    throw new ErroBackend('invalido', 'Identificador de arquivo inválido.');
  }
  const { tipo, nome, bytes } = await meios.baixar({ conversa, arquivo });
  const conhecido = Object.hasOwn(TIPOS_DE_ARQUIVO, tipo) ? TIPOS_DE_ARQUIVO[tipo] : null;
  if (!conhecido) {
    throw new ErroBackend('recusado', 'O servidor mandou um tipo de arquivo que o aplicativo não salva (só PDF, JPG e PNG).');
  }
  // O telefone vem do servidor, não da tela: é ele que identifica a conversa no diálogo.
  const telefone = await meios.telefone(conversa);

  const caminho = await meios.escolherCaminho(opcoesDoDialogo({ nome, tipo, telefone, pasta: meios.pasta }));
  // Cancelar o diálogo não é erro.
  if (!caminho) return { salvo: false };
  if (typeof caminho !== 'string' || !path.isAbsolute(caminho)) {
    throw new ErroBackend('invalido', 'Escolha uma pasta para salvar o arquivo.');
  }
  // Um PDF salvo como .html ou .exe seria aberto pelo programa errado num clique duplo.
  const extensao = path.extname(caminho).slice(1).toLowerCase();
  if (!conhecido.extensoes.includes(extensao)) {
    throw new ErroBackend(
      'invalido',
      `O nome precisa terminar em ${conhecido.extensao}, o tipo deste arquivo. Ele não foi salvo; tente de novo.`,
    );
  }

  try {
    await (meios.gravar ?? gravarArquivo)(caminho, bytes);
  } catch {
    // O caminho escolhido (que pode trazer o nome da pessoa) não vai para a tela nem para o log.
    throw new ErroBackend(
      'erro',
      'Não consegui gravar o arquivo na pasta escolhida. Confira se há espaço livre e permissão para gravar nela.',
    );
  }
  return { salvo: true, nome: path.basename(caminho) };
}
