"""Catálogo de serviços e funcionamento do negócio, num arquivo TOML que a equipe edita.

O preço e a duração de cada serviço vêm daqui, nunca do modelo (ADR 0012, item 5). Arquivo
inválido impede o servidor de subir, com uma mensagem que diz o que corrigir sem repetir o
conteúdo do arquivo.
"""

import re
import tomllib
import unicodedata
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

TAMANHO_MAXIMO_DO_ARQUIVO = 64 * 1024

# Segunda = 0, como em date.weekday(). Os nomes são aceitos com ou sem acento.
DIAS_DA_SEMANA = ("segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")
_NOMES_DOS_DIAS = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")

_HORA = r"^([01]\d|2[0-3]):[0-5]\d$"


class ErroDeCatalogo(RuntimeError):
    """O arquivo de catálogo não pode ser usado. A mensagem nunca traz o conteúdo dele."""


def normalizar(texto: str) -> str:
    """Para comparar nomes: sem acento, sem diferença de maiúsculas e de espaços repetidos."""
    sem_acento = unicodedata.normalize("NFKD", texto)
    sem_acento = "".join(letra for letra in sem_acento if not unicodedata.combining(letra))
    return " ".join(sem_acento.casefold().split())


@dataclass(frozen=True)
class Servico:
    nome: str
    duracao_minutos: int
    preco_centavos: int


@dataclass(frozen=True)
class Funcionamento:
    dias: frozenset[int]  # dias da semana em que abre (segunda = 0)
    abertura: time
    fechamento: time
    intervalo_minutos: int  # de quanto em quanto tempo começa um horário

    def descrever(self) -> str:
        dias = ", ".join(_NOMES_DOS_DIAS[dia] for dia in sorted(self.dias))
        return f"{dias}, das {self.abertura:%H:%M} às {self.fechamento:%H:%M}"


@dataclass(frozen=True)
class Catalogo:
    servicos: tuple[Servico, ...]
    funcionamento: Funcionamento

    def buscar(self, nome: str) -> Servico | None:
        """O serviço pelo nome, sem diferenciar maiúsculas nem acentos."""
        procurado = normalizar(nome)
        return next((s for s in self.servicos if normalizar(s.nome) == procurado), None)

    def nomes(self) -> str:
        return ", ".join(servico.nome for servico in self.servicos)


# --- Formato do arquivo, conferido pelo pydantic -------------------------------------------

_Inteiro = Annotated[int, Field(strict=True)]


class _ServicoNoArquivo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nome: Annotated[str, Field(min_length=1, max_length=60)]
    duracao_minutos: Annotated[_Inteiro, Field(ge=5, le=480)]
    preco_centavos: Annotated[_Inteiro, Field(ge=0, le=10_000_000)]

    @field_validator("nome")
    @classmethod
    def _nome_legivel(cls, nome: str) -> str:
        # O nome vai para a mensagem ao cliente: só texto comum, sem caractere de controle.
        if not nome.strip() or not nome.isprintable():
            raise ValueError("o nome precisa ser um texto comum, sem caractere de controle")
        return " ".join(nome.split())


class _FuncionamentoNoArquivo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dias: Annotated[list[str], Field(min_length=1, max_length=7)]
    abertura: Annotated[str, Field(pattern=_HORA)]
    fechamento: Annotated[str, Field(pattern=_HORA)]
    intervalo_minutos: Annotated[_Inteiro, Field(ge=5, le=240)]

    @field_validator("dias")
    @classmethod
    def _dias_conhecidos(cls, dias: list[str]) -> list[str]:
        normalizados = [normalizar(dia).removesuffix("-feira") for dia in dias]
        if any(dia not in DIAS_DA_SEMANA for dia in normalizados):
            raise ValueError(f"use os nomes {', '.join(DIAS_DA_SEMANA)}")
        if len(set(normalizados)) != len(normalizados):
            raise ValueError("há dia repetido")
        return normalizados


class _CatalogoNoArquivo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    funcionamento: _FuncionamentoNoArquivo
    servicos: Annotated[list[_ServicoNoArquivo], Field(min_length=1, max_length=100)]


_CAMPOS_CONHECIDOS = (
    set(_CatalogoNoArquivo.model_fields)
    | set(_ServicoNoArquivo.model_fields)
    | set(_FuncionamentoNoArquivo.model_fields)
)


def ler_catalogo(caminho: str | Path) -> Catalogo:
    """Lê e confere o arquivo. Qualquer problema vira ErroDeCatalogo, sem o conteúdo."""
    caminho = Path(caminho)
    try:
        with caminho.open("rb") as arquivo:
            bruto = arquivo.read(TAMANHO_MAXIMO_DO_ARQUIVO + 1)
    except OSError:
        raise ErroDeCatalogo(
            f"SERVICOS_ARQUIVO: não foi possível ler {str(caminho)!r}. Confira o caminho."
        ) from None
    if len(bruto) > TAMANHO_MAXIMO_DO_ARQUIVO:
        raise ErroDeCatalogo(
            f"SERVICOS_ARQUIVO: o catálogo passa de {TAMANHO_MAXIMO_DO_ARQUIVO // 1024} KB."
        )
    try:
        dados = tomllib.loads(bruto.decode("utf-8"))
    except UnicodeDecodeError:
        raise ErroDeCatalogo("SERVICOS_ARQUIVO: o catálogo precisa estar em UTF-8.") from None
    except tomllib.TOMLDecodeError as erro:
        # Só a posição do problema: a mensagem do tomllib pode trazer trechos do arquivo.
        posicao = re.search(r"line (\d+), column (\d+)", str(erro))
        onde = f" (linha {posicao[1]}, coluna {posicao[2]})" if posicao else ""
        raise ErroDeCatalogo(f"SERVICOS_ARQUIVO: o catálogo não é um TOML válido{onde}.") from None
    try:
        lido = _CatalogoNoArquivo.model_validate(dados)
    except ValidationError as erro:
        raise ErroDeCatalogo(f"SERVICOS_ARQUIVO: catálogo inválido. {_explicar(erro)}") from None
    return _montar(lido)


def _montar(lido: _CatalogoNoArquivo) -> Catalogo:
    f = lido.funcionamento
    abertura, fechamento = time.fromisoformat(f.abertura), time.fromisoformat(f.fechamento)
    if abertura >= fechamento:
        raise ErroDeCatalogo("SERVICOS_ARQUIVO: a abertura precisa ser antes do fechamento.")
    nomes = [normalizar(servico.nome) for servico in lido.servicos]
    if len(set(nomes)) != len(nomes):
        raise ErroDeCatalogo(
            "SERVICOS_ARQUIVO: há dois serviços com o mesmo nome (sem contar acentos e maiúsculas)."
        )
    funcionamento = Funcionamento(
        dias=frozenset(DIAS_DA_SEMANA.index(dia) for dia in f.dias),
        abertura=abertura,
        fechamento=fechamento,
        intervalo_minutos=f.intervalo_minutos,
    )
    servicos = tuple(Servico(s.nome, s.duracao_minutos, s.preco_centavos) for s in lido.servicos)
    return Catalogo(servicos, funcionamento)


def _explicar(erro: ValidationError) -> str:
    """Onde está e o que está errado. Nem o valor nem nomes de campo desconhecidos aparecem."""
    problemas = []
    for detalhe in erro.errors(include_input=False, include_url=False):
        partes = [
            str(parte) if isinstance(parte, int) or parte in _CAMPOS_CONHECIDOS else "?"
            for parte in detalhe["loc"]
        ]
        if detalhe["type"] == "extra_forbidden":
            problemas.append(f"{'.'.join(partes[:-1]) or 'raiz'}: campo não reconhecido")
        else:
            problemas.append(f"{'.'.join(partes) or 'raiz'}: {detalhe['msg']}")
    return "; ".join(problemas[:5])
