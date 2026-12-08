import { describe, expect, it } from 'vitest';

import { criarServidorDeExemplo, SEM_RESPOSTA } from '../src/api/exemplo';
import { criarServidorReal, lerConversa, lerDocumento, lerResumoDaConversa, type Ponte } from '../src/api/real';

describe('servidor de exemplo', () => {
  it('o atendente nunca responde com conteúdo de documento interno', async () => {
    const servidor = criarServidorDeExemplo(0);
    const resposta = await servidor.perguntarAoAtendente('Qual a comissão da equipe?');
    expect(resposta.fontes.map((f) => f.documento)).not.toContain('custos-internos.md');
    const interna = await servidor.buscar({ pergunta: 'comissão da equipe', k: 3, visibilidade: 'interno', modo: 'semantica' });
    expect(interna[0].documento).toBe('custos-internos.md');
    expect((await servidor.perguntarAoAtendente('xyzzy')).texto).toBe(SEM_RESPOSTA);
  });

  it('responde o horário com o trecho certo e a fonte', async () => {
    const resposta = await criarServidorDeExemplo(0).perguntarAoAtendente('Que horas vocês abrem?');
    expect(resposta.texto).toContain('terça a sábado');
    expect(resposta.fontes[0].documento).toBe('faq-salao.md');
  });

  it('enviar, tornar interno e excluir mudam a lista', async () => {
    const servidor = criarServidorDeExemplo(0);
    const antes = (await servidor.listarDocumentos()).length;
    await servidor.enviarDocumento({ nome: 'novo.md', visibilidade: 'publico', conteudo: '## Wi-Fi\n\nA senha é belavista.', arquivo: null });
    const [novo] = await servidor.listarDocumentos();
    expect(novo).toMatchObject({ nome: 'novo.md', trechos: 1, situacao: 'indexado' });
    await servidor.alterarVisibilidade(novo.id, 'interno');
    expect((await servidor.buscar({ pergunta: 'senha wi-fi', k: 3, visibilidade: 'publico', modo: 'palavras' })).map((r) => r.documento)).not.toContain('novo.md');
    await servidor.excluirDocumento(novo.id);
    expect(await servidor.listarDocumentos()).toHaveLength(antes);
  });

  it('os números da avaliação saem das perguntas', async () => {
    const { execucoes, perguntas, k } = await criarServidorDeExemplo(0).avaliacao();
    const ultima = execucoes.at(-1)!;
    expect(ultima.perguntas).toBe(perguntas.length);
    expect(ultima.acertos).toBe(perguntas.filter((p) => p.posicao !== null && p.posicao <= k).length);
  });
});

describe('lerDocumento', () => {
  it('descarta o que vem fora do contrato e assume indexado no servidor de hoje', () => {
    expect(lerDocumento({ id: '1', nome: 'a.md', visibilidade: 'secreto' })).toBeNull();
    expect(lerDocumento('texto')).toBeNull();
    expect(lerDocumento({ id: '1', nome: 'a.pdf', visibilidade: 'interno', trechos: 2, criado_em: '2026-11-22T10:00:00Z' })).toMatchObject({
      situacao: 'indexado', formato: 'pdf', trechos: 2, criadoEm: '2026-11-22T10:00:00Z',
    });
  });

  describe('conversas', () => {
    const AGORA = Date.parse('2026-11-27T15:00:00-03:00');
    const novo = () => criarServidorDeExemplo(0, () => AGORA);

    it('há ao menos uma conversa em cada situação, com as que aguardam uma pessoa primeiro', async () => {
      const lista = await novo().listarConversas();
      expect(new Set(lista.map((c) => c.situacao))).toEqual(new Set(['aguardando_humano', 'com_humano', 'com_agente']));
      const situacoes = lista.map((c) => c.situacao);
      const ultimaQueAguarda = situacoes.lastIndexOf('aguardando_humano');
      expect(situacoes.slice(0, ultimaQueAguarda + 1).every((s) => s === 'aguardando_humano')).toBe(true);
      const resto = lista.slice(ultimaQueAguarda + 1);
      expect(resto.map((c) => c.atualizadaEm)).toEqual([...resto.map((c) => c.atualizadaEm)].sort().reverse());
      // telefone sempre mascarado; contagem e última mensagem saem das mensagens
      for (const c of lista) expect(c.telefone).toMatch(/^•+\d{4}$/);
      const detalhe = await novo().detalharConversa(lista[0].id);
      expect(lista[0].mensagens).toBe(detalhe.mensagens.length);
      expect(lista[0].ultimaMensagem?.texto).toBe(detalhe.mensagens.at(-1)!.texto);
    });

    it('as fontes só aparecem nas mensagens do atendente virtual e são do acervo de exemplo', async () => {
      const servidor = novo();
      const nomes = new Set((await servidor.listarDocumentos()).map((d) => d.nome));
      for (const resumo of await servidor.listarConversas()) {
        for (const m of (await servidor.detalharConversa(resumo.id)).mensagens) {
          if (m.autor !== 'agente') expect(m.fontes).toEqual([]);
          for (const fonte of m.fontes) expect(nomes.has(fonte.documento)).toBe(true);
        }
      }
    });

    it('responder passa a conversa para a equipe e devolver entrega ao atendente virtual', async () => {
      const servidor = novo();
      const [primeira] = await servidor.listarConversas();
      expect(primeira.situacao).toBe('aguardando_humano');
      const criada = await servidor.enviarMensagem(primeira.id, 'Oi! Quinta às 10h fica bom?\nPode confirmar?');
      expect(criada).toMatchObject({ autor: 'humano', texto: 'Oi! Quinta às 10h fica bom?\nPode confirmar?', fontes: [] });
      const depois = await servidor.detalharConversa(primeira.id);
      expect(depois.situacao).toBe('com_humano');
      expect(depois.mensagens.at(-1)).toMatchObject({ autor: 'humano' });
      expect((await servidor.listarConversas()).find((c) => c.id === primeira.id)?.mensagens).toBe(primeira.mensagens + 1);
      const devolvida = await servidor.devolverConversa(primeira.id);
      expect(devolvida.situacao).toBe('com_agente');
    });

    it('recusa mensagem vazia ou grande demais e, passadas 24h, devolve a explicação do WhatsApp', async () => {
      const servidor = novo();
      const lista = await servidor.listarConversas();
      await expect(servidor.enviarMensagem(lista[0].id, '   ')).rejects.toMatchObject({ tipo: 'recusado' });
      await expect(servidor.enviarMensagem(lista[0].id, 'x'.repeat(4097))).rejects.toMatchObject({ tipo: 'recusado' });
      const antiga = lista.find((c) => Date.parse(c.atualizadaEm) < AGORA - 24 * 3_600_000)!;
      await expect(servidor.enviarMensagem(antiga.id, 'Oi')).rejects.toMatchObject({
        tipo: 'recusado',
        message: expect.stringContaining('24 horas'),
      });
      expect((await servidor.detalharConversa(antiga.id)).mensagens.at(-1)?.autor).not.toBe('humano');
    });

    it('apagar remove a conversa; conversa inexistente dá erro de recusa', async () => {
      const servidor = novo();
      const [primeira, ...resto] = await servidor.listarConversas();
      await servidor.excluirConversa(primeira.id);
      expect((await servidor.listarConversas()).map((c) => c.id)).toEqual(resto.map((c) => c.id));
      await expect(servidor.detalharConversa(primeira.id)).rejects.toMatchObject({ tipo: 'recusado' });
      await expect(servidor.excluirConversa(primeira.id)).rejects.toMatchObject({ tipo: 'recusado' });
      await expect(servidor.enviarMensagem(primeira.id, 'Oi')).rejects.toMatchObject({ tipo: 'recusado' });
    });

    it('o que vem do servidor é conferido: valor fora do contrato é descartado', () => {
      const resumo = {
        id: 'a', telefone: '•••••••••1234', situacao: 'aguardando_humano', criada_em: '2026-11-27T10:00:00Z',
        atualizada_em: '2026-11-27T10:05:00Z', mensagens: 2,
        ultima_mensagem: { autor: 'cliente', texto: '<img src=x onerror=alert(1)>', criada_em: '2026-11-27T10:05:00Z' },
      };
      expect(lerResumoDaConversa(resumo)).toMatchObject({ telefone: '•••••••••1234', mensagens: 2, ultimaMensagem: { texto: '<img src=x onerror=alert(1)>' } });
      expect(lerResumoDaConversa({ ...resumo, ultima_mensagem: null })?.ultimaMensagem).toBeNull();
      expect(lerResumoDaConversa({ ...resumo, situacao: 'encerrada' })).toBeNull();
      const conversa = lerConversa({
        ...resumo,
        mensagens: [
          { autor: 'agente', texto: 'Oi', criada_em: '2026-11-27T10:01:00Z', fontes: [{ documento: 'd.md', trecho: 't', score: 0.5 }, { documento: 1 }] },
          { autor: 'robo', texto: 'x', criada_em: '2026-11-27T10:02:00Z' },
          { autor: 'cliente', texto: 'Olá', criada_em: '2026-11-27T10:03:00Z' },
        ],
      });
      expect(conversa?.mensagens.map((m) => m.autor)).toEqual(['agente', 'cliente']);
      expect(conversa?.mensagens[0].fontes).toHaveLength(1);
      expect(lerConversa({ ...resumo, mensagens: 'nada' })).toBeNull();
    });

    describe('arquivos do cliente', () => {
      const base = {
        id: '00000000-0000-4000-9000-000000000001', telefone: '•••••••••1234', situacao: 'aguardando_humano',
        criada_em: '2026-11-27T10:00:00Z', atualizada_em: '2026-11-27T10:05:00Z', mensagens: [],
      };
      const PDF = { id: '00000000-0000-4000-a001-000000000001', nome: 'comprovante.pdf', tipo: 'application/pdf', tamanho: 186412, criado_em: '2026-11-27T10:04:00Z' };

      it('lê a lista com id, nome, tipo, tamanho e data, sem conteúdo', () => {
        const conversa = lerConversa({ ...base, arquivos: [PDF, { ...PDF, id: '00000000-0000-4000-a001-000000000002', nome: 'cor.png', tipo: 'image/png', tamanho: 0 }] });
        expect(conversa?.arquivos).toEqual([
          { id: PDF.id, nome: 'comprovante.pdf', tipo: 'application/pdf', tamanho: 186412, criadoEm: '2026-11-27T10:04:00Z' },
          { id: '00000000-0000-4000-a001-000000000002', nome: 'cor.png', tipo: 'image/png', tamanho: 0, criadoEm: '2026-11-27T10:04:00Z' },
        ]);
      });

      it('conversa sem arquivo e servidor antigo (sem o campo) dão lista vazia, sem erro', () => {
        expect(lerConversa({ ...base, arquivos: [] })?.arquivos).toEqual([]);
        expect(lerConversa(base)?.arquivos).toEqual([]);
        expect(lerConversa({ ...base, arquivos: null })?.arquivos).toEqual([]);
        expect(lerConversa({ ...base, arquivos: 'x' })?.arquivos).toEqual([]);
      });

      it('descarta o que vem fora do contrato: tipo fora da lista, id que não é UUID, tamanho estranho', () => {
        const ruins = [
          { ...PDF, tipo: 'text/html' }, { ...PDF, tipo: 'image/svg+xml' }, { ...PDF, id: '../x' }, { ...PDF, tamanho: -1 },
          { ...PDF, tamanho: '10' }, { ...PDF, nome: '' }, { ...PDF, criado_em: null }, null, 'arquivo',
        ];
        expect(lerConversa({ ...base, arquivos: [...ruins, PDF] })?.arquivos.map((a) => a.id)).toEqual([PDF.id]);
      });

      it('o exemplo tem uma conversa com um PDF e uma imagem, e as mensagens como o servidor registra', async () => {
        const servidor = novo();
        const conversas = await Promise.all((await servidor.listarConversas()).map((r) => servidor.detalharConversa(r.id)));
        const comArquivos = conversas.filter((c) => c.arquivos.length > 0);
        expect(comArquivos.length).toBeGreaterThanOrEqual(1);
        const [conversa] = comArquivos;
        expect(new Set(conversa.arquivos.map((a) => a.tipo.split('/')[0]))).toEqual(new Set(['application', 'image']));
        for (const arquivo of conversa.arquivos) {
          expect(conversa.mensagens.some((m) => m.autor === 'cliente' && m.texto.startsWith(`(enviou um arquivo: ${arquivo.nome})`))).toBe(true);
          expect(lerConversa({ ...base, arquivos: [{ ...arquivo, criado_em: arquivo.criadoEm }] })?.arquivos).toHaveLength(1);
        }
        // Conversa sem arquivo também existe, para ver a tela sem a seção.
        expect(conversas.some((c) => c.arquivos.length === 0)).toBe(true);
      });

      it('no exemplo, salvar não grava nada e diz que é exemplo; arquivo de outra conversa é recusado', async () => {
        const servidor = novo();
        const conversas = await Promise.all((await servidor.listarConversas()).map((r) => servidor.detalharConversa(r.id)));
        const comArquivo = conversas.find((c) => c.arquivos.length > 0)!;
        const outra = conversas.find((c) => c.arquivos.length === 0)!;
        expect(await servidor.salvarArquivo(comArquivo.id, comArquivo.arquivos[0].id)).toEqual({ situacao: 'exemplo' });
        await expect(servidor.salvarArquivo(outra.id, comArquivo.arquivos[0].id)).rejects.toMatchObject({ tipo: 'recusado' });
      });

      it('pela ponte, a tela manda só os dois ids e entende salvo, cancelado e erro', async () => {
        const pedidos: unknown[][] = [];
        let resposta: unknown = { ok: true, dados: { salvo: true, nome: 'comprovante.pdf' } };
        const ponte = {
          plataforma: 'darwin',
          chamar: async () => ({ ok: true, dados: null }),
          enderecos: async () => ({ ok: true, dados: { coreApi: '', mcp: '', agente: '' } }),
          salvarEnderecos: async () => ({ ok: true, dados: { coreApi: '', mcp: '', agente: '' } }),
          salvarArquivo: async (...argumentos: unknown[]) => (pedidos.push(argumentos), resposta),
        } as unknown as Ponte;
        const servidor = criarServidorReal(ponte);
        expect(await servidor.salvarArquivo(base.id, PDF.id)).toEqual({ situacao: 'salvo', nome: 'comprovante.pdf' });
        expect(pedidos).toEqual([[base.id, PDF.id]]);
        resposta = { ok: true, dados: { salvo: false } };
        expect(await servidor.salvarArquivo(base.id, PDF.id)).toEqual({ situacao: 'cancelado' });
        resposta = { ok: false, erro: { tipo: 'recusado', mensagem: 'Este arquivo não está mais no servidor.' } };
        await expect(servidor.salvarArquivo(base.id, PDF.id)).rejects.toMatchObject({ tipo: 'recusado', message: 'Este arquivo não está mais no servidor.' });
        resposta = { ok: true, dados: { bytes: [1, 2, 3] } };
        await expect(servidor.salvarArquivo(base.id, PDF.id)).rejects.toMatchObject({ tipo: 'erro' });
        // id malformado nem atravessa a ponte
        await expect(servidor.salvarArquivo('../x', PDF.id)).rejects.toMatchObject({ tipo: 'invalido' });
        expect(pedidos).toHaveLength(4);
      });
    });
  });
});
