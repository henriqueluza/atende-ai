"""Tira a pergunta do cliente do log de acesso.

O servidor (uvicorn) escreve uma linha por chamada com a URL inteira. Na busca, a pergunta do
cliente vai na URL (`/busca?pergunta=...`) e é dado pessoal: não pode ficar gravada no log.
Aqui a linha continua existindo, só que sem o que vem depois do `?`.
"""

import logging
import re

REGISTRADOR = "uvicorn.access"
_QUERY = re.compile(r"\?[^\s\"]*")


class SemQuery(logging.Filter):
    def filter(self, registro: logging.LogRecord) -> bool:
        argumentos = registro.args
        # O formato do uvicorn: (cliente, método, caminho com query, versão do HTTP, status).
        # Os cinco campos são mantidos porque o formatador dele conta com eles.
        if isinstance(argumentos, tuple) and len(argumentos) == 5:
            caminho = str(argumentos[2]).partition("?")[0]
            registro.args = (*argumentos[:2], caminho, *argumentos[3:])
        else:
            # Formato desconhecido (versão nova do servidor): corta a query do texto pronto.
            registro.msg = _QUERY.sub("", registro.getMessage())
            registro.args = ()
        return True


def instalar() -> None:
    """Pode ser chamada mais de uma vez: o filtro entra uma vez só."""
    registrador = logging.getLogger(REGISTRADOR)
    if not any(isinstance(filtro, SemQuery) for filtro in registrador.filters):
        registrador.addFilter(SemQuery())
