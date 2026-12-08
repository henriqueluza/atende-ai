// Salvar um arquivo que o cliente mandou pelo WhatsApp. Tudo acontece no processo principal:
// a tela manda só os dois ids e recebe só o resultado (salvo e com que nome, ou cancelado).
// O conteúdo nunca é aberto, executado nem mostrado: só é gravado onde a pessoa escolheu.

import path from 'node:path';

import { ehIdentificador, ErroBackend, TIPOS_DE_ARQUIVO } from './backend.mjs';

/**
 * @param {unknown} conversa id da conversa (vem da tela: não confiável)
 * @param {unknown} arquivo id do arquivo (idem)
 * @param {{
 *   baixar(pedido: {conversa: string, arquivo: string}): Promise<{tipo: string, nome: string, bytes: Uint8Array}>,
 *   escolherCaminho(opcoes: {nome: string, filtros: {name: string, extensions: string[]}[]}): Promise<string | null>,
 *   gravar(caminho: string, bytes: Uint8Array): Promise<void>,
 * }} meios o download (backend), o diálogo de salvar e a gravação no disco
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

  const caminho = await meios.escolherCaminho({
    nome,
    filtros: [{ name: conhecido.nome, extensions: [...conhecido.extensoes] }],
  });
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
    await meios.gravar(caminho, bytes);
  } catch {
    // O caminho escolhido (que pode trazer o nome da pessoa) não vai para a tela nem para o log.
    throw new ErroBackend(
      'erro',
      'Não consegui gravar o arquivo na pasta escolhida. Confira se há espaço livre e permissão para gravar nela.',
    );
  }
  return { salvo: true, nome: path.basename(caminho) };
}
