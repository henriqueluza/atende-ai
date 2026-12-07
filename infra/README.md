# infra

Docker e configuração de deploy.

## Como usar

```bash
python infra/gerar_tokens.py   # na raiz: cria o .env e sorteia os tokens dos serviços
docker compose up -d      # sobe db (Postgres + pgvector), core-api e mcp-server
docker compose ps         # os três devem aparecer como "healthy"
docker compose down       # derruba (acrescente -v para apagar os dados do banco)
```

- `gerar_tokens.py`: sorteia no `.env` os tokens que os serviços exigem ([ADR 0011](../docs/adr/0011-autenticacao-entre-os-servicos.md)). Só escreve o que falta e não imprime o valor. Sem os tokens o `docker compose` recusa subir. Para trocar: `python infra/gerar_tokens.py --trocar` e `docker compose up -d`.
- `Dockerfile`: uma imagem só para os serviços Python; o comando de cada serviço está no `docker-compose.yml` da raiz.
- As portas ficam presas em `127.0.0.1` (core-api em 8000, mcp-server em 8001, agent em 8002, banco em 5432; o webhook do WhatsApp, em 8003, só sobe com `--profile whatsapp`). Para mudar, edite o `.env`.
- O CI (`.github/workflows/ci.yml`) instala o projeto com `pip install -e ".[dev]"` e sobe um Postgres + pgvector próprio para os testes.
