import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { ArquivoDaConversa, Conversa } from '../src/api';
import { ArquivosDaConversa, textoDoAndamento } from '../src/screens/ArquivosDaConversa';
import { mesmaConversa } from '../src/screens/Conversas';

const CONVERSA = '00000000-0000-4000-9000-000000000001';
const ARQUIVOS: ArquivoDaConversa[] = [
  { id: '00000000-0000-4000-a001-000000000001', nome: 'comprovante-do-sinal.pdf', tipo: 'application/pdf', tamanho: 186_412, criadoEm: '2026-11-27T10:04:00Z' },
  { id: '00000000-0000-4000-a001-000000000002', nome: '<img src=x onerror=alert(1)>.jpg', tipo: 'image/jpeg', tamanho: 1_482_115, criadoEm: '2026-11-27T10:05:00Z' },
];
const nuncaSalva = async () => ({ situacao: 'cancelado' as const });
const desenhar = (arquivos: ArquivoDaConversa[]) =>
  renderToStaticMarkup(<ArquivosDaConversa conversa={CONVERSA} arquivos={arquivos} salvar={nuncaSalva} />);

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
