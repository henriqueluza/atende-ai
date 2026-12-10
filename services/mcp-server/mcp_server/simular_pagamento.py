"""Simula o provedor de pagamento: manda a notificação assinada de que uma cobrança foi paga.

    python -m mcp_server.simular_pagamento <id-da-cobranca> [--valor CENTAVOS] [--url URL]

Só existe para o provedor falso (PAGAMENTO_PROVIDER=fake): com um provedor de verdade, quem
avisa o pagamento é ele. Assina com PAGAMENTO_SEGREDO do ambiente, como o provedor faria, e
nunca mostra o segredo. Dentro do contêiner: docker compose exec mcp-server python -m
mcp_server.simular_pagamento <id>.
"""

import argparse
import json
import os
import sys
import time
import uuid

import httpx

from mcp_server.autenticacao import token_do_ambiente
from mcp_server.cobranca import (
    CABECALHO_ASSINATURA,
    CABECALHO_CARIMBO,
    ROTA_DA_NOTIFICACAO,
    assinar,
)

ENDERECO_PADRAO = "http://127.0.0.1:8001"


def _cobranca(valor: str) -> str:
    try:
        return str(uuid.UUID(valor))
    except ValueError:
        raise argparse.ArgumentTypeError("o id da cobrança é um UUID") from None


def _endereco(valor: str) -> str:
    url = httpx.URL(valor)
    if url.scheme not in ("http", "https") or not url.host:
        raise argparse.ArgumentTypeError("use um endereço http(s)://servidor:porta")
    return str(url.copy_with(path="", query=None, fragment=None)).rstrip("/")


def main(argumentos: list[str] | None = None, cliente: httpx.Client | None = None) -> int:
    leitor = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    leitor.add_argument("cobranca", type=_cobranca, help="o id da cobrança (gerar_cobranca)")
    leitor.add_argument("--valor", type=int, help="valor pago em centavos (opcional)")
    leitor.add_argument("--url", type=_endereco, default=ENDERECO_PADRAO, help="o servidor MCP")
    opcoes = leitor.parse_args(argumentos)

    provedor = os.environ.get("PAGAMENTO_PROVIDER") or "fake"
    if provedor != "fake":
        print("Só funciona com PAGAMENTO_PROVIDER=fake.", file=sys.stderr)
        return 2
    try:
        segredo = token_do_ambiente("PAGAMENTO_SEGREDO").encode()
    except RuntimeError as erro:
        print(erro, file=sys.stderr)
        return 2

    aviso: dict[str, object] = {"cobranca": opcoes.cobranca, "situacao": "paga"}
    if opcoes.valor is not None:
        aviso["valor_centavos"] = opcoes.valor
    corpo = json.dumps(aviso).encode()
    carimbo = str(int(time.time()))
    cabecalhos = {
        "Content-Type": "application/json",
        CABECALHO_CARIMBO: carimbo,
        CABECALHO_ASSINATURA: assinar(segredo, carimbo, corpo),
    }

    cliente = cliente or httpx.Client(timeout=10)
    try:
        resposta = cliente.post(opcoes.url + ROTA_DA_NOTIFICACAO, content=corpo, headers=cabecalhos)
    except httpx.HTTPError as erro:
        print(f"Não consegui falar com o servidor: {type(erro).__name__}", file=sys.stderr)
        return 1
    print(f"{resposta.status_code} {resposta.text}")
    return 0 if resposta.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
