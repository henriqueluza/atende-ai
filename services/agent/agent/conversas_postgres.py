"""Conversas no Postgres: o webhook do WhatsApp e o serviço do agente leem o mesmo banco."""

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import psycopg

from agent.arquivos import TIPOS_ACEITOS, Arquivo, Gravacao
from agent.conversas import (
    Autor,
    Conversa,
    ConversasIndisponiveis,
    Mensagem,
    Pendencia,
    Resumo,
    Situacao,
)
from agent.llm import Fonte

# Cada comando pode ser repetido: o serviço chama a cada início.
_ESQUEMA = [
    """CREATE TABLE IF NOT EXISTS conversas (
        id uuid PRIMARY KEY,
        telefone text NOT NULL UNIQUE,
        situacao text NOT NULL
            CHECK (situacao IN ('com_agente', 'aguardando_humano', 'com_humano')),
        sem_resposta integer NOT NULL DEFAULT 0,
        criada_em timestamptz NOT NULL,
        atualizada_em timestamptz NOT NULL
    )""",
    # id_externo é o identificador que o WhatsApp dá à mensagem: único, para a entrega repetida
    # do webhook não virar duas respostas.
    """CREATE TABLE IF NOT EXISTS mensagens (
        id bigserial PRIMARY KEY,
        conversa_id uuid NOT NULL REFERENCES conversas (id) ON DELETE CASCADE,
        autor text NOT NULL CHECK (autor IN ('cliente', 'agente', 'humano', 'sistema')),
        texto text NOT NULL,
        fontes jsonb NOT NULL DEFAULT '[]',
        id_externo text UNIQUE,
        criada_em timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS mensagens_conversa ON mensagens (conversa_id, id)",
    # A ação que espera o "sim" do cliente (ADR 0012). Uma por conversa e some junto com ela.
    """CREATE TABLE IF NOT EXISTS pendencias (
        conversa_id uuid PRIMARY KEY REFERENCES conversas (id) ON DELETE CASCADE,
        ferramenta text NOT NULL,
        argumentos jsonb NOT NULL,
        criada_em timestamptz NOT NULL
    )""",
    # O valor que a pergunta de cobrança mostrou (#60). Instalações do #53 já têm a tabela.
    "ALTER TABLE pendencias ADD COLUMN IF NOT EXISTS valor_centavos bigint",
    # Arquivos enviados pelo cliente (ADR 0012, item 8). O nome não é `arquivos` porque essa
    # tabela é do core-api (os arquivos do acervo): o que o cliente manda nunca vai para lá.
    """CREATE TABLE IF NOT EXISTS arquivos_da_conversa (
        id uuid PRIMARY KEY,
        conversa_id uuid NOT NULL REFERENCES conversas (id) ON DELETE CASCADE,
        nome text NOT NULL,
        tipo text NOT NULL CHECK (tipo IN ('application/pdf', 'image/jpeg', 'image/png')),
        tamanho integer NOT NULL CHECK (tamanho >= 0),
        conteudo bytea NOT NULL,
        criado_em timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS arquivos_da_conversa_conversa "
    "ON arquivos_da_conversa (conversa_id, criado_em)",
]

# As consultas são escritas por extenso, sem montar texto de SQL em tempo de execução.
_CRIAR = """
INSERT INTO conversas (id, telefone, situacao, criada_em, atualizada_em)
VALUES (%s, %s, 'com_agente', %s, %s)
ON CONFLICT (telefone) DO NOTHING
RETURNING id::text, telefone, situacao, sem_resposta, criada_em, atualizada_em
"""

_POR_TELEFONE = """
SELECT id::text, telefone, situacao, sem_resposta, criada_em, atualizada_em
FROM conversas WHERE telefone = %s
"""

_POR_ID = """
SELECT id::text, telefone, situacao, sem_resposta, criada_em, atualizada_em
FROM conversas WHERE id = %s
"""

# A lista traz a contagem e a última mensagem de cada conversa numa consulta só.
_LISTA = """
SELECT c.id::text, c.telefone, c.situacao, c.sem_resposta, c.criada_em, c.atualizada_em,
       (SELECT count(*) FROM mensagens m WHERE m.conversa_id = c.id),
       u.autor, u.texto, u.criada_em
FROM conversas c
LEFT JOIN LATERAL (
    SELECT autor, texto, criada_em FROM mensagens m
    WHERE m.conversa_id = c.id ORDER BY m.id DESC LIMIT 1
) u ON true
ORDER BY (c.situacao = 'aguardando_humano') DESC, c.atualizada_em DESC
"""

_MENSAGENS = """
SELECT autor, texto, criada_em, fontes FROM (
    SELECT id, autor, texto, criada_em, fontes FROM mensagens
    WHERE conversa_id = %s ORDER BY id DESC LIMIT %s
) recentes ORDER BY id
"""

_REGISTRAR = """
INSERT INTO mensagens (conversa_id, autor, texto, fontes, id_externo, criada_em)
SELECT %(conversa)s::uuid, %(autor)s::text, %(texto)s::text, %(fontes)s::jsonb,
       %(id_externo)s::text, %(criada_em)s::timestamptz
WHERE EXISTS (SELECT 1 FROM conversas WHERE id = %(conversa)s::uuid)
ON CONFLICT (id_externo) DO NOTHING
RETURNING id
"""

_GUARDAR_PENDENCIA = """
INSERT INTO pendencias (conversa_id, ferramenta, argumentos, criada_em, valor_centavos)
SELECT %(conversa)s::uuid, %(ferramenta)s::text, %(argumentos)s::jsonb, %(criada_em)s::timestamptz,
       %(valor)s::bigint
WHERE EXISTS (SELECT 1 FROM conversas WHERE id = %(conversa)s::uuid)
ON CONFLICT (conversa_id) DO UPDATE
SET ferramenta = EXCLUDED.ferramenta, argumentos = EXCLUDED.argumentos,
    criada_em = EXCLUDED.criada_em, valor_centavos = EXCLUDED.valor_centavos
"""

# Apagar e devolver num comando só: de duas entregas do mesmo "sim", só uma recebe a linha.
_TOMAR_PENDENCIA = """
DELETE FROM pendencias WHERE conversa_id = %s
RETURNING ferramenta, argumentos, criada_em, valor_centavos
"""


_GUARDAR_ARQUIVO = """
INSERT INTO arquivos_da_conversa (id, conversa_id, nome, tipo, tamanho, conteudo, criado_em)
VALUES (%s, %s, %s, %s, %s, %s, %s)
"""

_ARQUIVOS = """
SELECT id::text, nome, tipo, tamanho, criado_em FROM arquivos_da_conversa
WHERE conversa_id = %s ORDER BY criado_em, id
"""

_ARQUIVO = """
SELECT id::text, nome, tipo, tamanho, criado_em, conteudo FROM arquivos_da_conversa
WHERE id = %s AND conversa_id = %s
"""


class ConversasPostgres:
    def __init__(self, url: str) -> None:
        self._url = url

    def preparar(self) -> None:
        """Cria as tabelas que faltarem. Seguro de chamar a cada início."""
        with self._conexao() as conexao:
            for comando in _ESQUEMA:
                conexao.execute(comando)

    def abrir(self, telefone: str, agora: datetime) -> tuple[Conversa, bool]:
        with self._conexao() as conexao:
            nova = conexao.execute(_CRIAR, (str(uuid.uuid4()), telefone, agora, agora)).fetchone()
            if nova:
                return _conversa(nova), True
            existente = conexao.execute(_POR_TELEFONE, (telefone,)).fetchone()
        if existente is None:  # foi apagada entre um comando e outro: tenta de novo
            return self.abrir(telefone, agora)
        return _conversa(existente), False

    def obter(self, id: str) -> Conversa | None:
        if not _e_uuid(id):
            return None
        with self._conexao() as conexao:
            linha = conexao.execute(_POR_ID, (id,)).fetchone()
        return _conversa(linha) if linha else None

    def listar(self) -> list[Resumo]:
        with self._conexao() as conexao:
            linhas = conexao.execute(_LISTA).fetchall()
        return [
            Resumo(
                _conversa(linha[:6]),
                linha[6],
                Mensagem(Autor(linha[7]), linha[8], linha[9]) if linha[7] else None,
            )
            for linha in linhas
        ]

    def mensagens(self, id: str, ultimas: int | None = None) -> list[Mensagem]:
        if not _e_uuid(id):
            return []
        with self._conexao() as conexao:
            linhas = conexao.execute(_MENSAGENS, (id, ultimas)).fetchall()  # LIMIT NULL = todas
        return [
            Mensagem(Autor(autor), texto, criada_em, [Fonte(**fonte) for fonte in fontes])
            for autor, texto, criada_em, fontes in linhas
        ]

    def registrar(self, id: str, mensagem: Mensagem, id_externo: str | None = None) -> bool:
        parametros = {
            "conversa": id,
            "autor": mensagem.autor.value,
            "texto": mensagem.texto,
            "fontes": json.dumps(
                [
                    {"trecho": f.trecho, "documento": f.documento, "score": f.score}
                    for f in mensagem.fontes
                ]
            ),
            "id_externo": id_externo,
            "criada_em": mensagem.criada_em,
        }
        with self._conexao() as conexao:
            if conexao.execute(_REGISTRAR, parametros).fetchone() is None:
                return False
            conexao.execute(
                "UPDATE conversas SET atualizada_em = %s WHERE id = %s", (mensagem.criada_em, id)
            )
        return True

    def mudar(self, id: str, situacao: Situacao, sem_resposta: int) -> None:
        with self._conexao() as conexao:
            conexao.execute(
                "UPDATE conversas SET situacao = %s, sem_resposta = %s WHERE id = %s",
                (situacao.value, sem_resposta, id),
            )

    def apagar(self, id: str) -> bool:
        if not _e_uuid(id):
            return False
        with self._conexao() as conexao:
            # As mensagens e os arquivos vão junto (ON DELETE CASCADE).
            return conexao.execute("DELETE FROM conversas WHERE id = %s", (id,)).rowcount > 0

    def apagar_antigas(self, antes_de: datetime) -> int:
        with self._conexao() as conexao:
            conexao.execute("DELETE FROM mensagens WHERE criada_em < %s", (antes_de,))
            conexao.execute("DELETE FROM arquivos_da_conversa WHERE criado_em < %s", (antes_de,))
            return conexao.execute(
                "DELETE FROM conversas WHERE atualizada_em < %s", (antes_de,)
            ).rowcount

    def guardar_pendencia(self, id: str, pendencia: Pendencia) -> None:
        if not _e_uuid(id):
            return
        parametros = {
            "conversa": id,
            "ferramenta": pendencia.ferramenta,
            "argumentos": json.dumps(pendencia.argumentos),
            "criada_em": pendencia.criada_em,
            "valor": pendencia.valor_centavos,
        }
        with self._conexao() as conexao:
            conexao.execute(_GUARDAR_PENDENCIA, parametros)

    def tomar_pendencia(self, id: str) -> Pendencia | None:
        if not _e_uuid(id):
            return None
        with self._conexao() as conexao:
            linha = conexao.execute(_TOMAR_PENDENCIA, (id,)).fetchone()
        return Pendencia(linha[0], linha[1], linha[2], linha[3]) if linha else None

    def apagar_pendencias(self, antes_de: datetime) -> int:
        with self._conexao() as conexao:
            return conexao.execute(
                "DELETE FROM pendencias WHERE criada_em < %s", (antes_de,)
            ).rowcount

    def guardar_arquivo(self, id: str, arquivo: Arquivo, conteudo: bytes, maximo: int) -> Gravacao:
        if arquivo.tipo not in TIPOS_ACEITOS:  # quem chama já conferiu; aqui é só defesa
            raise ValueError("tipo de arquivo não aceito")
        if not _e_uuid(id):
            return Gravacao.SEM_CONVERSA
        with self._conexao() as conexao:
            # Trava a conversa até o fim da transação: dois arquivos chegando ao mesmo tempo
            # não passam juntos do limite, e a conversa não some no meio.
            trava = "SELECT 1 FROM conversas WHERE id = %s FOR UPDATE"
            if conexao.execute(trava, (id,)).fetchone() is None:
                return Gravacao.SEM_CONVERSA
            contagem = "SELECT count(*) FROM arquivos_da_conversa WHERE conversa_id = %s"
            if conexao.execute(contagem, (id,)).fetchone()[0] >= maximo:
                return Gravacao.CHEIA
            conexao.execute(
                _GUARDAR_ARQUIVO,
                (
                    arquivo.id,
                    id,
                    arquivo.nome,
                    arquivo.tipo,
                    arquivo.tamanho,
                    conteudo,
                    arquivo.criado_em,
                ),
            )
        return Gravacao.GUARDADO

    def arquivos(self, id: str) -> list[Arquivo]:
        if not _e_uuid(id):
            return []
        with self._conexao() as conexao:
            return [Arquivo(*linha) for linha in conexao.execute(_ARQUIVOS, (id,)).fetchall()]

    def arquivo(self, id: str, arquivo_id: str) -> tuple[Arquivo, bytes] | None:
        if not _e_uuid(id) or not _e_uuid(arquivo_id):
            return None
        with self._conexao() as conexao:
            linha = conexao.execute(_ARQUIVO, (arquivo_id, id)).fetchone()
        return (Arquivo(*linha[:5]), bytes(linha[5])) if linha else None

    @contextmanager
    def _conexao(self) -> Iterator[psycopg.Connection]:
        """Abre uma transação. Qualquer falha do banco vira ConversasIndisponiveis."""
        try:
            with psycopg.connect(self._url, connect_timeout=5) as conexao:
                yield conexao
        except psycopg.Error as erro:
            raise ConversasIndisponiveis("banco de dados") from erro


def _conversa(linha: tuple) -> Conversa:
    id, telefone, situacao, sem_resposta, criada_em, atualizada_em = linha
    return Conversa(id, telefone, Situacao(situacao), sem_resposta, criada_em, atualizada_em)


def _e_uuid(texto: str) -> bool:
    """O id chega pela URL. Um valor que não é UUID nem vai ao banco (lá, viraria erro 503)."""
    try:
        uuid.UUID(texto)
    except ValueError:
        return False
    return True
