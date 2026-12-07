# tests

Testes de integração: ligam o core-api, o servidor MCP e o agente de verdade, dentro do processo de teste. Não usam Docker nem chave de API. Os testes de cada serviço isolado ficam em `services/<serviço>/tests`.

| Arquivo | O que prova |
|---|---|
| `test_ponta_a_ponta.py` | Um documento entra, é indexado, e o agente responde citando o trecho e o documento |
| `test_vazamento.py` | Documento `interno` nunca chega ao agente, nem com pergunta feita para burlar a regra |
| `test_whatsapp_ponta_a_ponta.py` | Uma conversa pelo webhook do WhatsApp (notificação assinada, canal falso): resposta, transferência, equipe respondendo, apagar dados e vazamento |
| `test_mcp_pela_rede.py` | O servidor MCP sobe numa porta de verdade e o agente fala com ele por HTTP: com o token a busca funciona, sem ele falha e o núcleo nem é consultado |
| `test_gerar_tokens.py` | O comando que sorteia os tokens no `.env`: não troca o que já existe, não imprime o valor e não deixa token de exemplo no repositório |
| `conftest.py` | Monta o sistema inteiro em memória. Cada teste roda duas vezes: acervo em memória e no Postgres. O servidor MCP recebe só o token de busca, como em produção |

```bash
pytest tests                    # só em memória (os de Postgres são pulados)
DATABASE_URL_TESTE=postgresql://USUARIO:SENHA@localhost:5432/atende_teste pytest tests
```

No CI os dois modos rodam sempre.

O que estes testes **não** cobrem: a rede de verdade entre o servidor MCP e o core-api e o `docker compose up`. Isso é verificado à mão, com os comandos de "Como rodar" do README da raiz.

**Se o `test_vazamento.py` falhar, não ajuste o teste para passar.** Ele existe para avisar que um documento sigiloso pode chegar a um cliente.
