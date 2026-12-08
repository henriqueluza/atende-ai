import { createContext, useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore } from 'react';

import { ErroDoServidor, type Origem, type Servidor } from './api';
import type { EstadoDosSalvamentos, Salvamentos } from './api/salvamentos';

export interface Rota {
  tela: 'conversas' | 'documentos' | 'documento' | 'pesquisa' | 'atendente' | 'qualidade' | 'configuracoes';
  id?: string;
  parametros: URLSearchParams;
}

const TELAS = new Set(['conversas', 'documentos', 'pesquisa', 'atendente', 'qualidade', 'configuracoes']);

export function lerRota(hash: string): Rota {
  const [caminho, consulta = ''] = hash.replace(/^#\/?/, '').split('?');
  const [tela, id] = caminho.split('/');
  const parametros = new URLSearchParams(consulta);
  if (tela === 'conversas' && id) return { tela: 'conversas', id: decodeURIComponent(id), parametros };
  if (tela === 'documentos' && id) return { tela: 'documento', id: decodeURIComponent(id), parametros };
  if (TELAS.has(tela)) return { tela: tela as Rota['tela'], parametros };
  return { tela: 'documentos', parametros };
}

export function useRota(): Rota {
  const [rota, definir] = useState(() => lerRota(window.location.hash));
  useEffect(() => {
    const aoMudar = () => definir(lerRota(window.location.hash));
    window.addEventListener('hashchange', aoMudar);
    return () => window.removeEventListener('hashchange', aoMudar);
  }, []);
  return rota;
}

export const irPara = (caminho: string) => {
  window.location.hash = caminho;
};

interface App {
  servidor: Servidor;
  origem: Origem;
  podeUsarServidor: boolean;
  trocarOrigem(origem: Origem): void;
  /** Aviso no canto da janela, em qualquer tela. Some sozinho depois de `duracao` ms. */
  avisar(mensagem: string, duracao?: number): void;
  /** Arquivos do cliente sendo salvos: vivem aqui para sobreviver a trocar de conversa ou de tela. */
  salvamentos: Salvamentos;
  pedirEnvio(arquivos?: File[]): void;
  /** Muda a cada alteração no acervo, para as listas recarregarem. */
  revisao: number;
  acervoMudou(): void;
  /** A tela Conversas informa quantas aguardam uma pessoa, para o menu mostrar a contagem. */
  informarAguardando(quantas: number | null): void;
}

export const ContextoDoApp = createContext<App | null>(null);

export function useApp(): App {
  const app = useContext(ContextoDoApp);
  if (!app) throw new Error('useApp fora do provedor');
  return app;
}

/** O estado dos salvamentos, atualizado a cada mudança. */
export function useSalvamentos(): EstadoDosSalvamentos {
  const { salvamentos } = useApp();
  return useSyncExternalStore(salvamentos.assinar, salvamentos.estado);
}

export type Consulta<T> =
  | { estado: 'carregando'; dados: T | null; erro: null }
  | { estado: 'pronto'; dados: T; erro: null }
  | { estado: 'erro'; dados: T | null; erro: ErroDoServidor };

/** Busca dados e guarda o estado. Ao recarregar, mantém na tela o que já havia. */
export function useConsulta<T>(buscar: () => Promise<T>, dependencias: unknown[]) {
  const [consulta, definir] = useState<Consulta<T>>({ estado: 'carregando', dados: null, erro: null });
  const [quandoCarregou, definirQuando] = useState<Date | null>(null);
  const rodada = useRef(0);

  const recarregar = useCallback(() => {
    const esta = ++rodada.current;
    definir((antes) => ({ estado: 'carregando', dados: antes.dados, erro: null }));
    buscar().then(
      (dados) => {
        if (esta !== rodada.current) return; // chegou uma resposta velha: ignora
        definir({ estado: 'pronto', dados, erro: null });
        definirQuando(new Date());
      },
      (falha: unknown) => {
        if (esta !== rodada.current) return;
        const erro =
          falha instanceof ErroDoServidor ? falha : new ErroDoServidor('erro', 'Algo deu errado ao carregar.');
        definir((antes) => ({ estado: 'erro', dados: antes.dados, erro }));
      },
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, dependencias);

  useEffect(() => {
    definir({ estado: 'carregando', dados: null, erro: null });
    recarregar();
  }, [recarregar]);

  return { ...consulta, recarregar, quandoCarregou };
}

/**
 * Busca dados agora e de tempos em tempos (só com a janela visível), sem nunca esvaziar a tela:
 * o que já chegou fica até chegar algo novo. `igual` evita refazer a tela quando nada mudou.
 */
export function useAtualizacao<T>(
  buscar: () => Promise<T>,
  dependencias: unknown[],
  { intervalo = 5000, igual }: { intervalo?: number; igual?: (a: T, b: T) => boolean } = {},
) {
  const [dados, definirDados] = useState<T | null>(null);
  const [erro, definirErro] = useState<ErroDoServidor | null>(null);
  const [ultimaVez, definirUltimaVez] = useState<Date | null>(null);
  const rodada = useRef(0);
  const ocupado = useRef(false);
  const funcoes = useRef({ buscar, igual });
  funcoes.current = { buscar, igual };

  const atualizar = useCallback(async () => {
    if (ocupado.current) return;
    ocupado.current = true;
    const esta = rodada.current;
    try {
      const novo = await funcoes.current.buscar();
      if (esta !== rodada.current) return;
      definirDados((antes) => (antes !== null && funcoes.current.igual?.(antes, novo) ? antes : novo));
      definirErro(null);
      definirUltimaVez(new Date());
    } catch (falha) {
      if (esta !== rodada.current) return;
      definirErro(falha instanceof ErroDoServidor ? falha : new ErroDoServidor('erro', 'Algo deu errado ao carregar.'));
    } finally {
      if (esta === rodada.current) ocupado.current = false;
    }
  }, []);

  useEffect(() => {
    rodada.current += 1; // respostas da busca anterior são descartadas
    ocupado.current = false;
    definirDados(null);
    definirErro(null);
    definirUltimaVez(null);
    void atualizar();
    const relogio = setInterval(() => {
      if (!document.hidden) void atualizar();
    }, intervalo);
    const aoVoltar = () => {
      if (!document.hidden) void atualizar();
    };
    document.addEventListener('visibilitychange', aoVoltar);
    return () => {
      clearInterval(relogio);
      document.removeEventListener('visibilitychange', aoVoltar);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [atualizar, intervalo, ...dependencias]);

  /** Põe um dado que já sabemos (ex.: a mensagem que acabamos de enviar), descartando buscas em andamento. */
  const colocar = useCallback((novo: T) => {
    rodada.current += 1;
    ocupado.current = false;
    definirDados(novo);
  }, []);

  return { dados, erro, ultimaVez, atualizar, colocar };
}

export function mensagemDe(falha: unknown): string {
  return falha instanceof ErroDoServidor ? falha.message : 'Algo deu errado. Tente de novo.';
}
