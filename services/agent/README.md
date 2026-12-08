# agent

Agente de atendimento: um cliente MCP que busca trechos no acervo público e pede a um LLM a resposta, sempre citando a fonte. Roda no terminal, como serviço HTTP (é o que o aplicativo de desktop usa) e no WhatsApp.

## Como usar

Com o sistema no ar (`docker compose up -d`) e o projeto instalado (`pip install -e ".[dev]"`), na raiz do repositório:

```bash
# Enviar um documento ao acervo. A visibilidade é obrigatória.
python -m agent.cli ingest exemplos/faq-salao.md --visibilidade publico

# Perguntar. A resposta vem com o trecho e o nome do documento usado como fonte.
python -m agent.cli ask "Qual o horário de funcionamento?"

# PDF e imagem entram na fila do core-api e aparecem na busca em alguns segundos.
python -m agent.cli ingest tabela-de-precos.pdf --visibilidade publico

# Medir a busca com um conjunto de perguntas. O resultado aparece no aplicativo.
python -m agent.cli avaliar ml/avaliacao/perguntas.jsonl --versao "$(git rev-parse --short HEAD)"

# O mesmo atendente por HTTP (no docker compose ele já sobe, na porta 8002).
# O token da equipe sai do .env sem aparecer na tela.
AGENT_TOKEN=$(grep '^AGENT_TOKEN=' .env | cut -d= -f2-)
curl -X POST localhost:8002/perguntas -H 'content-type: application/json' \
  -H "Authorization: Bearer $AGENT_TOKEN" \
  -d '{"pergunta": "Qual o horário de funcionamento?"}'
# {"texto": "...", "fontes": [{"trecho", "documento", "score"}], "respondeu": true}
```

Por padrão não precisa de chave: o LLM falso responde com o trecho mais parecido. Para o Claude redigir a resposta, coloque no `.env`:

```
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sua-chave
```

| Variável | Padrão | Para que serve |
|---|---|---|
| `LLM_PROVIDER` | `fake` | `fake` (sem chave) ou `anthropic` |
| `LLM_MODEL` | `claude-opus-5-5` | Modelo do Claude, quando `LLM_PROVIDER=anthropic` |
| `SCORE_MINIMO` | `0.2` | Trechos com score abaixo disso são ignorados. Medido com a busca híbrida ([ADR 0007](../../docs/adr/0007-busca-hibrida.md)): reajuste ao trocar de modelo |
| `AGENT_HOSTS` | `localhost,127.0.0.1,agent` | Valores de `Host` que o serviço HTTP aceita |
| `MCP_SERVER_URL` | `http://localhost:8001/mcp` | Onde está o servidor MCP |
| `MCP_SERVER_TOKEN` | obrigatório | Token que o servidor MCP exige, lido do `.env`. Sem ele o serviço, o webhook e os comandos `ask` e `conversar` não iniciam |
| `AGENT_TOKEN` | obrigatório no serviço HTTP | Token que as rotas da equipe exigem (`/perguntas`, `/conversas`), lido do `.env`. Sem ele o serviço não inicia. O webhook e o terminal não usam |
| `CORE_API_URL` | `http://localhost:8000` | Onde está o core-api (só `ingest` e `avaliar` usam). Fora desta máquina, só com `https://` |
| `CORE_API_TOKEN_ADMIN` | obrigatório para `ingest` e `avaliar` | Token de quem administra o acervo, lido do `.env`. O atendente não recebe este token: ele só chega ao acervo pelo servidor MCP |

## Como é por dentro

| Arquivo | Papel |
|---|---|
| `atendente.py` | O fluxo do agente: buscar pelo MCP e pedir a resposta ao LLM |
| `llm.py` | Interface `LLM`, o `LLMFalso` e o `LLMClaude` ([ADR 0004](../../docs/adr/0004-llm-do-agente.md)) |
| `cli.py` | Comandos `ingest`, `ask`, `avaliar` e `conversar` |
| `servico.py` | O serviço do agente (porta 8002): `POST /perguntas`, as rotas `/conversas` da equipe e `GET /health` |
| `whatsapp.py` | O webhook do WhatsApp (porta 8003): `GET` e `POST /webhook` e `GET /health` ([ADR 0009](../../docs/adr/0009-canal-whatsapp.md)) |
| `canal.py` | Interface `Canal`, o `CanalFalso`, o `CanalWhatsApp` e a leitura do que a Meta envia |
| `atendimento.py` | O que fazer com cada mensagem: aviso de privacidade, histórico, transferência, apagar dados ([ADR 0010](../../docs/adr/0010-conversas-e-transferencia-para-humano.md)) |
| `conversas.py`, `conversas_memoria.py`, `conversas_postgres.py` | O que é guardado de cada conversa e onde |
| `arquivos.py` | Arquivos enviados pelo cliente: leitura do webhook, conferência do tipo e do tamanho, download seguro da Meta e nome saneado ([ADR 0012](../../docs/adr/0012-acoes-pela-conversa.md), item 8) |
| `config.py` | Monta o atendimento a partir do `.env` |

Dois caminhos diferentes, de propósito:

- **`ask` passa pelo servidor MCP**, como qualquer agente. Por ali só existe conteúdo público.
- **`ingest` fala direto com o core-api.** Enviar documento é tarefa de quem administra o acervo, não do agente que conversa com o público, então não existe ferramenta MCP para isso.

O CLI lê do `.env` só as variáveis destas tabelas e `ANTHROPIC_API_KEY`.

## WhatsApp

### Experimentar sem conta na Meta

```bash
python -m agent.cli conversar
```

É o mesmo fluxo, com o canal falso: o aviso de privacidade na primeira mensagem, o histórico, "atendente" para chamar uma pessoa e "apagar meus dados". As conversas ficam só na memória do comando.

Para enviar um arquivo como se fosse o cliente: `/arquivo caminho/do/arquivo.pdf legenda opcional`. O tipo declarado sai da extensão, como o WhatsApp faz, e o conteúdo passa pelas mesmas conferências.

### O que acontece com cada mensagem

1. Na primeira mensagem, o cliente recebe o aviso de privacidade e depois a resposta.
2. "apagar meus dados" apaga a conversa inteira na hora, em qualquer situação.
3. "atendente", "humano" ou "falar com alguém" transfere para a equipe. Dois "não encontrei" seguidos também.
4. Com a equipe, o atendente virtual fica calado e as mensagens são guardadas. A equipe responde e devolve pelo aplicativo de desktop, na tela Conversas.
5. Documento ou imagem em PDF, JPG ou PNG fica guardado junto da conversa (veja abaixo). Áudio, vídeo, figurinha e o resto recebem um pedido para escrever. Cumprimento e agradecimento têm resposta pronta.

### Arquivos enviados pelo cliente

O atendente virtual **não lê** o arquivo: ele não vai ao modelo, não vai ao core-api, não entra no acervo e não aparece em log (nem o nome). Fica junto da conversa para a equipe baixar.

- **Aceito:** o histórico ganha uma mensagem do cliente com o nome saneado e a legenda, o cliente recebe uma confirmação fixa e a conversa vai para a equipe (`aguardando_humano`).
- **Recusado** (tipo, conteúdo que não bate com o tipo, tamanho, quantidade, falha no download): texto fixo dizendo o que é aceito, sem transferir.
- Com a conversa na equipe, o arquivo é guardado e o virtual continua calado. Na recusa, o cliente também não recebe nada, mas a conversa ganha uma nota de `sistema` com o nome saneado e o motivo, só para a equipe ver.
- Vários arquivos chegando juntos geram uma confirmação e uma transferência só: a situação é lida de novo depois do download (sob uma trava do processo do webhook).
- Se a conversa for apagada durante o download ("apagar meus dados"), o arquivo é descartado e o cliente não recebe aviso nenhum.
- Entrega repetida do webhook não guarda duas vezes, e o limite por minuto vale para arquivo também.

Como o download é feito (`arquivos.py`):

1. O tipo declarado precisa ser `application/pdf`, `image/jpeg` ou `image/png`. Outro nem é baixado.
2. `GET https://graph.facebook.com/<versão>/<id da mídia>?phone_number_id=...` com o token do WhatsApp devolve o endereço e o tamanho declarado. Acima de `ARQUIVO_MAXIMO_MB`, para aqui.
3. O endereço só é usado se for `https`, sem usuário e senha, na porta 443 e no domínio `lookaside.fbsbx.com` (o que a documentação da Cloud API mostra). Qualquer outro, inclusive IP, é recusado sem pedido de rede, e o token nunca vai para outro domínio. Redirecionamento só é seguido se o destino passar na mesma conferência (até 3).
4. O arquivo é lido em pedaços e cortado assim que passa do limite, mesmo que o tamanho declarado tenha mentido. Tudo tem 60 segundos no máximo. O log do `httpx` fica em WARNING, para o endereço de download (que identifica o arquivo) nunca ir para o log.
5. O tipo é conferido pelos primeiros bytes (assinatura de PDF, JPEG ou PNG) e precisa ser o declarado.

Se a Meta passar a servir arquivos por outro domínio, o download falha fechado (o cliente recebe a recusa) até o domínio entrar em `DOMINIOS_DE_DOWNLOAD`.

### Rotas da equipe (porta 8002)

| Rota | O que faz |
|---|---|
| `GET /conversas` | Lista, com as que aguardam uma pessoa primeiro. O telefone vem mascarado |
| `GET /conversas/{id}` | A conversa inteira, com as fontes de cada resposta do atendente virtual e `arquivos`: id, nome, tipo, tamanho e data de cada arquivo do cliente (sem o conteúdo) |
| `GET /conversas/{id}/arquivos/{arquivo_id}` | O conteúdo do arquivo, sempre como anexo (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, sem cache). `404` se o arquivo não for daquela conversa |
| `POST /conversas/{id}/mensagens` | A equipe responde (`{"texto": "..."}`). A conversa passa a `com_humano`. `502` se o WhatsApp recusar |
| `POST /conversas/{id}/devolver` | Devolve ao atendente virtual |
| `DELETE /conversas/{id}` | Apaga a conversa, as mensagens e os arquivos |

Estas rotas e `/perguntas` exigem `Authorization: Bearer <AGENT_TOKEN>` ([ADR 0011](../../docs/adr/0011-autenticacao-entre-os-servicos.md)); sem ele a resposta é `401`. Só `/health` é aberto. O token é um só para a equipe e não identifica a pessoa, então a porta 8002 continua presa em `127.0.0.1` e **não deve ser exposta**.

```bash
curl -H "Authorization: Bearer $AGENT_TOKEN" http://localhost:8002/conversas
```

### Ligar numa conta real

Precisa de uma conta no [Meta for Developers](https://developers.facebook.com/) com o produto WhatsApp e de um endereço HTTPS público.

1. No painel da Meta, copie o **Phone number ID**, gere um **token de acesso** e copie o **App secret** (Configurações do app > Básico). Invente um token de verificação com 16 caracteres ou mais (`openssl rand -hex 24`).
2. Coloque no `.env`:

   ```
   WHATSAPP_PROVIDER=meta
   WHATSAPP_NUMERO_ID=...
   WHATSAPP_TOKEN=...
   WHATSAPP_APP_SECRET=...
   WHATSAPP_VERIFY_TOKEN=...
   NEGOCIO_NOME=Nome do seu negócio
   ```

3. Suba com o webhook: `docker compose --profile whatsapp up -d --build`.
4. Aponte um proxy com HTTPS (ou um túnel) para `127.0.0.1:8003`. **Só essa porta.**
5. No painel da Meta, em WhatsApp > Configuração, cadastre `https://seu-endereco/webhook` com o mesmo token de verificação e assine o campo `messages`.

| Variável | Padrão | Para que serve |
|---|---|---|
| `WHATSAPP_PROVIDER` | `fake` | `fake` (nada é enviado) ou `meta` |
| `WHATSAPP_NUMERO_ID`, `WHATSAPP_TOKEN` | vazio | Identificam o número e autorizam o envio |
| `WHATSAPP_APP_SECRET` | vazio | Confere a assinatura de tudo que chega no webhook |
| `WHATSAPP_VERIFY_TOKEN` | vazio | Combinado com a Meta ao cadastrar o webhook (16+ caracteres) |
| `WHATSAPP_API_VERSAO` | `v23.0` | Versão da Graph API. A Meta aposenta as antigas |
| `DATABASE_URL` | vazio | Postgres das conversas. Vazio: em memória (o docker compose já define) |
| `NEGOCIO_NOME` | vazio | Nome que o atendente virtual usa ao se apresentar |
| `RETENCAO_DIAS` | `30` | Dias de guarda das conversas ([LGPD](../../docs/lgpd.md)) |
| `TRANSFERIR_APOS` | `2` | "Não encontrei" seguidos até transferir para a equipe |
| `LIMITE_POR_MINUTO` | `10` | Mensagens por minuto de um mesmo cliente; acima disso são ignoradas |
| `ARQUIVO_MAXIMO_MB` | `10` | Tamanho máximo de cada arquivo do cliente (1 a 100) |
| `ARQUIVOS_POR_CONVERSA` | `20` | Quantos arquivos uma conversa guarda (1 a 200); acima disso, recusa educada |

Este caminho ainda não foi exercitado com uma conta real: os testes usam um servidor simulado no formato da Cloud API.

Testes: `pytest services/agent` (servidor MCP simulado, sem rede).
