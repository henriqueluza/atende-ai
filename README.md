# atende-ai

Plataforma de conhecimento e atendimento com IA para pequenos negócios.

O sistema tem duas metades ligadas por um contrato MCP:

1. **Núcleo de conhecimento:** recebe os documentos do negócio, extrai e indexa o conteúdo e responde buscas (RAG).
2. **Agente de atendimento:** conversa com os clientes pelo WhatsApp, consulta o núcleo pelas ferramentas MCP e executa ações (agenda, cadastro, pagamento).

## Estrutura

```
services/
  core-api/      núcleo: ingestão, extração, RAG
  mcp-server/    ferramentas expostas para agentes
  agent/         agente (terminal, serviço HTTP e WhatsApp)
apps/
  desktop/       aplicativo de desktop para quem administra o acervo (Electron)
exemplos/        documentos de exemplo para ingerir
tests/           testes de integração entre os serviços
pipelines/       orquestração e jobs de dados
ml/              avaliação da busca e das ações (conjuntos de teste e mínimos do CI)
infra/           Docker e configuração de deploy
docs/
  adr/           decisões de arquitetura
  semanal/       resumo semanal (roteiro da apresentação)
```

## Status das etapas

| Etapa | O que entrega | Estado |
|---|---|---|
| 1. Esqueleto de ponta a ponta e contrato MCP | Documento entra, é indexado, e um agente no terminal responde citando a fonte | Concluída, na `main` (#21) |
| 2. Aprofundar o núcleo de conhecimento | PDF e OCR, pipeline de ingestão, busca híbrida, avaliação no CI, aplicativo de desktop | Concluída, na `main` (#27 e #33) |
| 3. Agente no WhatsApp respondendo dúvidas | WhatsApp, histórico de conversa, transferência para humano, LGPD | Implementada com o canal falso e servidor simulado; falta ligar numa conta real da Meta |
| 4. Ações e documentos pela conversa | Agenda e pagamento por MCP, documentos enviados pelo cliente | Implementada com agenda e pagamento falsos; falta ligar provedores reais |

## Como rodar

Pré-requisitos: Docker (com Docker Compose) e Python 3.12.

```bash
python infra/gerar_tokens.py         # cria o .env e sorteia os tokens; não precisa de chave de API
docker compose up -d --wait          # sobe banco, core-api, mcp-server e o atendente

python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"              # instala o agente e as ferramentas de teste

python -m agent.cli ingest exemplos/faq-salao.md --visibilidade publico
python -m agent.cli ask "Qual o horário de funcionamento?"
```

Saída esperada do último comando:

```
Resposta:
  Abrimos de terça a sábado, das 9h às 19h. Fechamos aos domingos, segundas e feriados. [faq-salao.md]

Fontes:
  [1] faq-salao.md (score 0.33)
      ## Horário de funcionamento
      Abrimos de terça a sábado, das 9h às 19h. Fechamos aos domingos, segundas e feriados.
```

PDF e imagem também entram, por uma fila. O comando volta na hora e o documento aparece na busca alguns segundos depois:

```bash
python -m agent.cli ingest tabela-de-precos.pdf --visibilidade publico
# Mostra a situação: na_fila, extraindo, indexado ou falhou. O token sai do .env sem aparecer na tela.
curl -s -H "Authorization: Bearer $(grep '^CORE_API_TOKEN_ADMIN=' .env | cut -d= -f2-)" localhost:8000/documentos
```

Quem administra o acervo usa o aplicativo de desktop: `cd apps/desktop && npm ci && npm start` ([como rodar](apps/desktop/README.md)).

Para ver a regra de visibilidade funcionando, envie o documento interno de exemplo e pergunte por algo que só ele tem. O agente responde que não encontrou:

```bash
python -m agent.cli ingest exemplos/custos-internos.md --visibilidade interno
python -m agent.cli ask "Qual a comissão da equipe?"
# Resposta:
#   Não encontrei essa informação no acervo.
```

Para experimentar o atendimento do WhatsApp sem conta na Meta, simule a conversa no terminal. Vale tudo que vale no WhatsApp: o aviso de privacidade, "atendente" e "apagar meus dados".

```bash
python -m agent.cli conversar
# você> Qual o horário de funcionamento?
# atendente> Olá! Sou um atendente virtual e respondo com base nas informações do negócio. (...)
# atendente> Abrimos de terça a sábado, das 9h às 19h. Fechamos aos domingos, segundas e feriados.
```

Na mesma conversa dá para marcar um horário, pagar e cancelar. O atendente só age depois do "sim" do cliente, e o valor vem do catálogo em `exemplos/servicos.toml`:

```bash
python -m agent.cli conversar
# você> Quero agendar corte masculino amanhã às 14h
# atendente> Confirma Corte masculino em 11/12/2026 às 14:00? Responda SIM para confirmar ou NÃO para desistir.
# você> sim
# atendente> Pronto! Seu horário de Corte masculino ficou marcado para 11/12/2026 às 14:00.
# você> Quero pagar
# atendente> Posso gerar o Pix de R$ 45,00 para pagar Corte masculino de 11/12/2026 às 14:00? Responda SIM (...)
# você> sim
# atendente> Pronto! Para pagar R$ 45,00, use este Pix copia e cola:
# PIX-DE-TESTE-NAO-PAGAVEL-<id da cobrança>
```

O Pix é de teste: nenhum banco aceita. Para simular o pagamento, deixe a conversa aberta e rode em outro terminal, com o id que aparece no fim do código:

```bash
docker compose exec mcp-server python -m mcp_server.simular_pagamento <id da cobrança>
# De volta à conversa:
# você> Meu pagamento caiu?
# atendente> Suas cobranças: Corte masculino, R$ 45,00: paga.
# você> Quero cancelar meu horário
# atendente> Confirma o cancelamento de Corte masculino de 11/12/2026 às 14:00? Esse horário já está pago; a equipe combina a devolução com você. (...)
# você> sim
# atendente> Pronto, o agendamento foi cancelado. Como ele já estava pago (R$ 45,00), chamei uma pessoa da equipe (...)
```

O atendente falso entende "amanhã" e datas como `11/12`, mas não dias da semana ("sexta"). O salão de exemplo fecha aos domingos e segundas: nesses dias não há horário livre.

O horário e a cobrança ficam no banco do servidor MCP; a conversa do `conversar` fica só na memória do comando. Ao fechá-lo sem cancelar, o horário continua ocupando a vaga e nenhuma conversa seguinte o enxerga: cancele antes de sair, como no exemplo. Para zerar a agenda de teste junto com todo o resto, `docker compose down -v`.

Para ligar no WhatsApp de verdade: [services/agent/README.md](services/agent/README.md#whatsapp).

### Variáveis de ambiente

Todas ficam no `.env` (que nunca vai para o Git). Os padrões do `.env.example` bastam para rodar, junto com os tokens e a senha do banco que `python infra/gerar_tokens.py` sorteia.

| Variável | Padrão | Para que serve |
|---|---|---|
| `POSTGRES_USER`, `POSTGRES_DB` | `atende`, `atende` | Banco local |
| `POSTGRES_PASSWORD` | sorteada | Senha do banco. Sorteada só quando falta; ver [Senha do banco](#senha-do-banco) |
| `CORE_API_TOKEN_ADMIN`, `CORE_API_TOKEN_BUSCA` | sorteados | Quem pode chamar o core-api: administração (aplicativo e linha de comando) e só busca pública (servidor MCP). Ver [ADR 0011](docs/adr/0011-autenticacao-entre-os-servicos.md) |
| `MCP_SERVER_TOKEN` | sorteado | Quem pode chamar o servidor MCP: serviço do agente, webhook do WhatsApp e linha de comando |
| `MCP_AGENDA_DB_PASSWORD` | sorteada | Senha do papel `mcp_agenda`, com que o servidor MCP guarda a agenda. Esse papel só enxerga o esquema `agenda` |
| `PAGAMENTO_SEGREDO` | sorteado | Assina a notificação de pagamento que o provedor envia ao servidor MCP. Sem ele o servidor não sobe |
| `AGENT_TOKEN` | sorteado | Quem pode usar as rotas da equipe no serviço do agente (`/perguntas`, `/conversas`): o aplicativo de desktop. O webhook não recebe |
| `DB_PORT`, `CORE_API_PORT`, `MCP_SERVER_PORT`, `AGENT_PORT`, `WHATSAPP_PORT` | `5432`, `8000`, `8001`, `8002`, `8003` | Portas na sua máquina (só em `127.0.0.1`) |
| `OCR_PROVIDER`, `OCR_IDIOMA` | `tesseract`, `por` | Leitura de imagem e PDF escaneado. `nenhum` desliga |
| `BUSCA_MODO`, `BUSCA_PESO_SEMANTICO` | `hibrida`, `0.5` | Modo padrão da busca e quanto vale o embedding na híbrida |
| `EMBEDDINGS_PROVIDER` | `fake` | `fake` (sem chave) ou `openai` (serviço no formato da API da OpenAI) |
| `EMBEDDINGS_DIM` | `1024` | Tamanho do vetor. Mudar exige recriar o banco: `docker compose down -v` |
| `EMBEDDINGS_BASE_URL`, `EMBEDDINGS_MODEL`, `EMBEDDINGS_API_KEY` | vazio | Só para `EMBEDDINGS_PROVIDER=openai` |
| `LLM_PROVIDER` | `fake` | `fake` (sem chave) ou `anthropic` (Claude redige a resposta) |
| `LLM_MODEL`, `ANTHROPIC_API_KEY` | `claude-opus-5-5`, vazio | Só para `LLM_PROVIDER=anthropic` |
| `SCORE_MINIMO` | `0.2` | Trechos com score abaixo disso são ignorados pelo agente. Depende do modelo de embedding |
| `WHATSAPP_PROVIDER` | `fake` | `fake` (nada é enviado) ou `meta` (API oficial do WhatsApp) |
| `WHATSAPP_NUMERO_ID`, `WHATSAPP_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN` | vazio | Só para `WHATSAPP_PROVIDER=meta`. Ver [agent](services/agent/README.md) |
| `SERVICOS_ARQUIVO` | `./exemplos/servicos.toml` | Catálogo de serviços (nome, duração, preço) e horário de funcionamento. É dele que sai o valor de toda cobrança |
| `AGENDA_PROVIDER`, `PAGAMENTO_PROVIDER` | `fake`, `fake` | Agenda numa tabela própria do Postgres e Pix de teste que nenhum banco aceita. São os únicos por enquanto |
| `NEGOCIO_FUSO` | `America/Sao_Paulo` | Fuso dos horários do negócio |
| `AGENDA_DIAS_ADIANTE`, `AGENDA_MAXIMO_POR_CLIENTE` | `60`, `3` | Até quantos dias à frente se marca; horários futuros por cliente |
| `COBRANCA_MAXIMA` | `100000` | Maior valor, em centavos, que o atendente cobra sozinho. Acima disso a equipe combina |
| `CONFIRMACAO_MINUTOS` | `10` | Minutos que uma ação espera o "sim" do cliente antes de ser descartada |
| `ARQUIVO_MAXIMO_MB`, `ARQUIVOS_POR_CONVERSA` | `10`, `20` | Arquivos que o cliente envia: tamanho de cada um e quantos a conversa guarda |
| `NEGOCIO_NOME` | vazio | Nome que o atendente virtual usa ao se apresentar |
| `RETENCAO_DIAS` | `30` | Dias que uma conversa fica guardada ([LGPD](docs/lgpd.md)) |
| `TRANSFERIR_APOS`, `LIMITE_POR_MINUTO` | `2`, `10` | "Não encontrei" seguidos até chamar a equipe; mensagens por minuto de um cliente |
| `CORE_API_HOSTS` | `localhost,127.0.0.1,core-api` | Valores de `Host` que o core-api aceita |
| `CORE_API_URL`, `MCP_SERVER_URL` | `http://localhost:8000`, `http://localhost:8001/mcp` | Para onde o agente aponta |

### Senha do banco

`python infra/gerar_tokens.py` sorteia a senha quando ela falta no `.env`. Depois disso ninguém mexe nela, nem o `--trocar`: o Postgres fixa a senha ao criar o volume, e uma senha diferente no `.env` deixaria os serviços sem acesso aos dados.

Quem criou o `.env` antes desta mudança tem a senha de exemplo, que é pública (o comando avisa). Para trocar:

```bash
# Sem dados para guardar: apaga o banco e sorteia outra senha.
docker compose down -v
sed -i.bak 's|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=|' .env && rm .env.bak
python infra/gerar_tokens.py && docker compose up -d --wait

# Mantendo os dados: troca a senha no banco e depois no .env.
NOVA=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
docker compose exec -T db sh -c 'psql -q -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<< "ALTER ROLE CURRENT_USER PASSWORD '$NOVA';"
sed -i.bak "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$NOVA|" .env && rm .env.bak
docker compose up -d --wait
```

### Testes

```bash
ruff check .
pytest                               # tudo em memória; os testes de Postgres são pulados
python ml/avaliacao/rodar.py         # mede a busca e reprova se ela piorar
python ml/avaliacao/acoes.py         # tenta manipular o atendente e confere as travas das ações

# Para rodar também contra o Postgres (o CI sempre roda):
docker compose exec db createdb -U atende atende_teste
DATABASE_URL_TESTE=postgresql://atende:SUA_SENHA@localhost:5432/atende_teste pytest
```

## Arquitetura atual

O que existe de fato ao fim da Etapa 4:

```mermaid
flowchart LR
    dono([Quem administra o negócio])
    cliente([Cliente no WhatsApp])
    meta["WhatsApp<br/>Cloud API da Meta"]
    pessoa([Pessoa no terminal])

    subgraph maquina["Na sua máquina"]
        app["aplicativo de desktop<br/>Electron"]
        cli["agent CLI<br/>ingest / ask / avaliar / conversar"]
    end

    subgraph docker["docker compose"]
        webhook["whatsapp<br/>POST /webhook (assinado)"]
        agente["agent<br/>/perguntas · /conversas"]
        llm["LLM<br/>falso (padrão) ou Claude"]
        mcp["mcp-server<br/>busca · agenda · cobrança<br/>POST /pagamentos/notificacao (assinada)"]
        core["core-api<br/>documentos · busca · avaliação"]
        fila["fila de ingestão<br/>PDF, OCR, chunking, embeddings"]
        db[("Postgres + pgvector<br/>documentos, trechos, arquivos<br/>conversas, mensagens")]
        agenda[("mesmo Postgres, esquema agenda<br/>agendamentos, cobranças<br/>(papel mcp_agenda)")]
    end

    dono --> app
    pessoa --> cli
    app -- "administra o acervo<br/>(inclui internos)" --> core
    app -- "testar atendente,<br/>assumir conversas" --> agente
    cliente <--> meta
    meta -- "mensagem do cliente" --> webhook
    webhook -- "resposta" --> meta
    agente -- "resposta da equipe" --> meta
    webhook -- "contrato MCP<br/>(acervo: só público)" --> mcp
    webhook --> llm
    webhook --> db
    agente --> db
    cli -- "ingest, avaliar" --> core
    cli -- "ask, conversar" --> mcp
    agente -- "contrato MCP<br/>(acervo: só público)" --> mcp
    agente --> llm
    mcp -- "HTTP, sempre com<br/>visibilidade=publico" --> core
    mcp --> agenda
    core --> db
    core -. "arquivo na fila" .-> fila
    fila --> db
```

Como ler o desenho:

- **Uma pergunta de cliente** (pelo `ask` ou pelo serviço `agent`) passa pelo servidor MCP e chega ao core-api. O servidor MCP é a única porta do atendente para o acervo, e por ela só passa conteúdo `publico`.
- **Uma mensagem do WhatsApp** chega assinada pela Meta ao serviço `whatsapp`, o único feito para receber a internet. Ele guarda a mensagem, busca pelo mesmo servidor MCP e responde pelo canal. Quando o cliente pede uma pessoa, ou o atendente virtual não sabe responder duas vezes seguidas, a conversa passa para a equipe, que responde pelo aplicativo.
- **Uma ação** (marcar, cancelar, cobrar) é uma ferramenta do servidor MCP. O modelo só propõe: o código do agente faz a pergunta de confirmação, espera o "sim" do cliente e só então chama a ferramenta, sempre com o id da conversa como cliente. O valor da cobrança sai do catálogo, no servidor. Cada ação fica registrada na conversa, e a equipe vê horários e cobranças no aplicativo.
- **O pagamento** não passa pelo atendente: ele entrega o código Pix, e a cobrança só vira "paga" quando o provedor avisa o servidor MCP por uma notificação assinada. O servidor MCP guarda agenda e cobranças com um papel do banco que não enxerga documentos nem conversas.
- **Um arquivo enviado pelo cliente** (PDF, JPG ou PNG) fica guardado junto da conversa, nunca entra no acervo, e passa a conversa para a equipe.
- **Administrar o acervo** (enviar, listar, excluir, pesquisar em documentos internos, avaliar) é falar direto com o core-api. Não existe ferramenta MCP para isso.
- **Texto e markdown** são indexados na hora. **PDF e imagem** entram na fila: uma thread do core-api lê o texto (com OCR quando é foto), divide em trechos e gera os embeddings.
- **A busca** soma duas notas: a semelhança do embedding e a fração das palavras da pergunta presentes no trecho.
- **O LLM** só redige a resposta a partir dos trechos que a busca devolveu. As fontes mostradas vêm da busca, não do texto do modelo.

A regra de visibilidade tem três travas independentes, e há teste para cada uma: a ferramenta MCP não tem parâmetro de visibilidade, o servidor MCP fixa `publico` em toda consulta, e o core-api assume `publico` quando ninguém informa. Há ainda uma quarta: o token que o servidor MCP recebe só permite buscar no conteúdo público ([ADR 0011](docs/adr/0011-autenticacao-entre-os-servicos.md)).

Cada parte tem um README com mais detalhe: [core-api](services/core-api/README.md), [mcp-server](services/mcp-server/README.md) (o contrato), [agent](services/agent/README.md), [desktop](apps/desktop/README.md), [ml](ml/README.md), [infra](infra/README.md), [tests](tests/README.md).

## Registro de mudanças

### Etapa 4: ações e documentos pela conversa (2026-12-10)

**O que foi feito**
- Servidor MCP: catálogo de serviços e agenda (`consultar_servicos`, `consultar_horarios`, `consultar_agendamentos`, `agendar`, `cancelar_agendamento`) e cobrança Pix (`gerar_cobranca`, `consultar_cobrancas`), com provedores falsos. Os dados ficam no esquema `agenda`, com um papel do banco só dele (#54, #59).
- Notificação de pagamento: `POST /pagamentos/notificacao`, assinada com `PAGAMENTO_SEGREDO`. É o único jeito de uma cobrança virar "paga" (#59).
- Agente: o modelo escolhe a ferramenta, num laço de no máximo 4 chamadas por mensagem. Ação que muda algo só roda depois do "sim" do cliente, conferido em código (#53, #65).
- Cobrança pela conversa: a pergunta de confirmação mostra o valor do catálogo; o código Pix vai ao cliente e não fica guardado na conversa, no log nem no que o modelo lê. Cancelar um horário já pago avisa o cliente e chama a equipe para combinar a devolução (#65).
- Documentos do cliente: PDF, JPG e PNG enviados pelo WhatsApp ficam junto da conversa, nunca no acervo, com limite de tamanho e de quantidade (#52).
- Aplicativo de desktop: a tela **Conversas** mostra os arquivos, os horários e as cobranças de cada conversa, com o aviso de devolução (#58, #63).
- Avaliação das ações: dois conjuntos (um modelo totalmente manipulado e mensagens de cliente tentando manipular) conferem sete travas no CI (#66).
- Linha de comando: `conversar` passa a usar as ações, como o WhatsApp.

**Decisões**
- Ações como ferramentas MCP, provedor atrás de interface, confirmação e identidade do cliente decididas em código, valor só do catálogo: [ADR 0012](docs/adr/0012-acoes-pela-conversa.md).

**Como verificar**
- `pytest` e `python ml/avaliacao/acoes.py`.
- `pytest services/agent/tests/test_cli.py -k agenda_so_depois_do_sim`: no terminal, nada é marcado nem cobrado antes do "sim".
- Com o sistema no ar, a conversa de "Como rodar": marcar, pagar com `simular_pagamento`, perguntar se o pagamento caiu e cancelar.
- Verificado à mão no docker compose completo, pelo `conversar`: horário marcado, Pix de teste gerado, pagamento simulado, cobrança "paga" e cancelamento de horário pago transferido para a equipe.

**Quem já tinha o sistema rodando**
- `python infra/gerar_tokens.py` (acrescenta `MCP_AGENDA_DB_PASSWORD` e `PAGAMENTO_SEGREDO` ao `.env`) e `docker compose up -d --build`. Sem isso o docker compose não sobe.

**Limitações conhecidas / próximo passo**
- **Agenda e pagamento são falsos.** Nenhum provedor real foi ligado: o Pix gerado não é pagável e o pagamento só acontece com `simular_pagamento`. Ligar um provedor de cada é o próximo passo, e pede conta em cada um.
- **O atendente não devolve dinheiro.** Cancelar um horário pago só avisa a equipe, que combina a devolução por fora.
- **O Claude nunca rodou com chave real** neste fluxo. O laço de ferramentas foi testado com um cliente simulado, e a avaliação das ações rodou só com o LLM falso e com o adversário.
- O LLM falso reconhece poucos jeitos de pedir: "amanhã" e datas, não dias da semana; nome inteiro do serviço.
- "Apagar meus dados" apaga a conversa, mas não libera os horários marcados nem apaga as cobranças (#55).
- O aplicativo mostra "Situação do horário não informada" numa cobrança paga cujo horário foi cancelado: o servidor ainda não informa o horário de cada cobrança (#64).
- Com uma cobrança na mensagem, o agente pode passar de 4 chamadas ao servidor MCP, porque as consultas que o código faz para montar a pergunta não entram na conta do limite (#68).
- A janela do aplicativo (Electron) não foi conferida à mão nesta etapa: os dados foram conferidos pelo mesmo código do processo principal, num navegador.
- Continuam valendo: embedder real não escolhido, WhatsApp nunca ligado numa conta real, dependências Python sem lock.

### Autenticação entre os serviços, parte 3: serviço do agente (2026-12-07)

Última parte da [ADR 0011](docs/adr/0011-autenticacao-entre-os-servicos.md). Agora todo serviço confere quem o chama.

**O que foi feito**
- As rotas da equipe (`/perguntas`, `/conversas`) só atendem quem apresenta o token (`AGENT_TOKEN`). Sem token: `401`. `/health` continua aberto.
- Sem o token, ou com ele igual ao `MCP_SERVER_TOKEN`, o serviço não sobe.
- O contêiner do webhook do WhatsApp não recebe este token: quem tomar a peça exposta à internet não lê as conversas por aqui.
- O aplicativo de desktop envia o token nas telas "Testar atendente" e "Conversas". Cada token só vai para o seu serviço.
- `python infra/gerar_tokens.py` sorteia também este token.

**Como verificar**
- `pytest services/agent/tests/test_autenticacao_agente.py`: cada rota sem token, com token errado e com os tokens dos outros serviços.
- `cd apps/desktop && npm test`: o token certo em cada pedido e nenhum em `/health`.

**Quem já tinha o sistema rodando**
- `python infra/gerar_tokens.py` (acrescenta o token novo ao `.env`), `docker compose up -d --build` e abrir o aplicativo de novo.

**Limitações conhecidas**
- O token não expira e não identifica a pessoa: quem lê o `.env` tem o acesso, e não há registro de quem respondeu cada conversa.
- No aplicativo, os tokens vêm do `.env` do projeto. Ainda não há campo em Configurações (vai ser preciso quando houver instalador).

### Autenticação entre os serviços, parte 2: servidor MCP (2026-12-07)

**O que foi feito**
- O servidor MCP só atende quem apresenta o token do atendente (`MCP_SERVER_TOKEN`). Sem token: `401`. `/health` continua aberto.
- Sem o token, ou com ele igual ao que o servidor usa no núcleo, o servidor não sobe.
- Serviço do agente, webhook do WhatsApp e linha de comando (`ask`, `conversar`) passaram a enviar o token.
- `python infra/gerar_tokens.py` sorteia também este token.

**Como verificar**
- `pytest services/mcp-server/tests/test_autenticacao_mcp.py`: cada rota sem token e com token errado.
- `pytest tests/test_mcp_pela_rede.py`: o servidor MCP sobe numa porta de verdade e o agente só chega ao acervo com o token.

**Quem já tinha o sistema rodando**
- `python infra/gerar_tokens.py` (acrescenta o token novo ao `.env`) e `docker compose up -d --build`.

**Limitações conhecidas / próximo passo**
- **O serviço do agente ainda não exige token.** As rotas da equipe (`/perguntas`, `/conversas`) continuam protegidas só pela porta em `127.0.0.1`. É o próximo PR.

### Autenticação entre os serviços, parte 1: core-api (2026-12-07)

**O que foi feito**
- O core-api só atende quem apresenta um token. Sem token: `401`. `/health` continua aberto.
- Dois tokens: o de administração faz tudo; o de busca só busca no conteúdo público e é o único entregue ao servidor MCP.
- Sem os tokens, ou com token curto ou repetido, o serviço não sobe.
- Servidor MCP, linha de comando (`ingest`, `avaliar`) e aplicativo de desktop passaram a enviar o token.
- `python infra/gerar_tokens.py` cria o `.env` e sorteia os tokens. O repositório não traz token nenhum.

**Decisões**
- Token por serviço, dois poderes no core-api, sem modo desligado: [ADR 0011](docs/adr/0011-autenticacao-entre-os-servicos.md).

**Como verificar**
- `pytest services/core-api/tests/test_autenticacao.py`: cada rota sem token, token errado, e o token de busca tentando ler conteúdo interno.
- Com o sistema no ar: `curl -i localhost:8000/documentos` responde `401`; os comandos de "Como rodar" continuam funcionando.

**Quem já tinha o sistema rodando**
- `python infra/gerar_tokens.py` (acrescenta os tokens ao `.env` que já existe) e `docker compose up -d --build`.

**Limitações conhecidas / próximo passo**
- **O servidor MCP e o serviço do agente ainda não exigem token.** As rotas da equipe (`/perguntas`, `/conversas`) continuam protegidas só pela porta em `127.0.0.1`. São os próximos PRs.
- O token não expira e não identifica a pessoa. Trocar: `python infra/gerar_tokens.py --trocar`.
- O aplicativo lê o token do `.env` do projeto. Ainda não há campo para ele em Configurações.

### Senha do banco sorteada (2026-12-07)

**O que foi feito**
- O `.env.example` não traz mais senha do banco. `python infra/gerar_tokens.py` sorteia uma quando ela falta.
- Senha que já existe no `.env` nunca é trocada, nem com `--trocar`.
- Quem ainda usa a senha de exemplo antiga recebe um aviso a cada execução do comando.

**Como verificar**
- `pytest tests/test_gerar_tokens.py`: instalação nova, senha que já existe e o aviso.

**Quem já tinha o sistema rodando**
- Nada muda sozinho. Se o `.env` é anterior a esta mudança, troque a senha seguindo [Senha do banco](#senha-do-banco).

**Limitações conhecidas**
- O backup do banco e os outros usuários do Postgres não são cobertos: só a senha do usuário da aplicação.

### Etapa 3: agente no WhatsApp (2026-11-27)

**O que foi feito**
- Canal do WhatsApp pela API oficial (Cloud API da Meta): serviço `whatsapp` com o webhook, assinatura conferida em toda entrega e entrega repetida reconhecida. Canal falso como padrão, sem chave.
- Histórico de conversa: conversas e mensagens no Postgres; as últimas falas vão ao modelo como contexto, e pergunta de continuação ("E no domingo?") é buscada junto com a anterior.
- Transferência para humano: a pedido do cliente ("atendente") ou depois de dois "não encontrei" seguidos. A equipe responde e devolve a conversa por `/conversas`, no serviço do agente.
- LGPD: aviso de privacidade na primeira mensagem, "apagar meus dados" pelo próprio WhatsApp, prazo de guarda com limpeza automática, telefone mascarado para a equipe e logs sem dado pessoal. Detalhes em [docs/lgpd.md](docs/lgpd.md).
- Aplicativo de desktop: tela **Conversas**, com as que aguardam uma pessoa no topo, histórico com as fontes de cada resposta, resposta da equipe, devolver e apagar.
- Linha de comando: `conversar` simula o WhatsApp no terminal.
- Proteções do atendimento: limite de mensagens por minuto por cliente, mensagem longa demais não vai à busca, só texto é aceito.

**Decisões**
- API oficial da Meta, webhook em serviço separado do que a equipe usa: [ADR 0009](docs/adr/0009-canal-whatsapp.md).
- Três situações por conversa, regras fixas antes do modelo, ainda sem framework de agente: [ADR 0010](docs/adr/0010-conversas-e-transferencia-para-humano.md).

**Como verificar**
- `pytest`: o fluxo inteiro tem teste, em memória e no Postgres. `pytest tests/test_whatsapp_ponta_a_ponta.py` entrega notificações assinadas como a Meta envia, passa pelo servidor MCP e pelo core-api de verdade, e confere que documento interno não chega ao cliente.
- `python -m agent.cli conversar`, com o sistema no ar: perguntar, escrever "atendente", escrever "apagar meus dados".
- `cd apps/desktop && npm start`, com dados de exemplo ligados em Configurações: a tela Conversas tem uma conversa em cada situação.

**Limitações conhecidas / próximo passo**
- **Não foi testado contra a Meta de verdade.** Falta uma conta WhatsApp Business e um endereço HTTPS público. O envio e o webhook seguem o formato documentado da Cloud API e foram testados com servidor simulado.
- **As rotas da equipe continuam sem autenticação**, na porta 8002 presa em `127.0.0.1`. Quem tem acesso à máquina lê as conversas. Só o webhook (porta 8003) deve ser exposto.
- A equipe só percebe uma transferência com o aplicativo aberto: não há notificação.
- Depois de 24 horas sem mensagem do cliente, o WhatsApp recusa a resposta da equipe (seria preciso um modelo de mensagem aprovado pela Meta).
- Só texto: áudio, imagem e documento recebem um pedido para escrever. Documentos enviados pelo cliente são da Etapa 4.
- Reconhecer "quero uma pessoa" e pergunta de continuação é por palavras, não pelo modelo. A qualidade das respostas no WhatsApp ainda não é medida.
- Se o serviço do webhook cair enquanto redige uma resposta, aquela mensagem fica sem resposta.
- Continuam valendo: embedder real não escolhido, Claude nunca executado com chave real, dependências Python sem lock.

### Etapa 2: núcleo de conhecimento e aplicativo de desktop (2026-11-23)

**O que foi feito**
- PDF e imagem: `POST /documentos/arquivo` recebe PDF, PNG, JPG e WEBP. Página com texto é lida direto; página escaneada e imagem passam por OCR (Tesseract em português).
- Fila de ingestão: o arquivo entra como `na_fila`, uma thread do core-api lê e indexa, e a lista mostra o andamento ("Lendo a página 2 de 3") ou o motivo da falha.
- Busca híbrida: `GET /busca?modo=hibrida|semantica|palavras`. A híbrida é o padrão. Busca por palavras em português, sem diferenciar acento, e índice aproximado (HNSW) para os vetores.
- Avaliação no CI: 30 perguntas de cliente sobre `exemplos/`; o PR é reprovado se a busca piorar. O servidor guarda as execuções em `POST /avaliacao/execucoes`.
- Administração do acervo: `GET /documentos`, `GET /documentos/{id}` (trechos e etapas), `PATCH /documentos/{id}` (visibilidade) e `DELETE /documentos/{id}`.
- Atendente por HTTP: serviço `agent` no docker compose (`POST /perguntas`), o mesmo fluxo do `ask`.
- Aplicativo de desktop em `apps/desktop` (Electron + React): Documentos, Documento, Pesquisa, Testar atendente, Qualidade da busca e Configurações. Como rodar: [apps/desktop](apps/desktop/README.md).
- Linha de comando: `ingest` aceita PDF e imagem; novo comando `avaliar`.

**Decisões**
- pypdfium2 + Tesseract, com o arquivo tratado como não confiável: [ADR 0005](docs/adr/0005-extracao-de-pdf-e-ocr.md).
- Fila na própria tabela de documentos, processada por uma thread do core-api: [ADR 0006](docs/adr/0006-fila-de-ingestao.md).
- Nota híbrida = metade embedding, metade cobertura de palavras; corte do atendente em 0,2: [ADR 0007](docs/adr/0007-busca-hibrida.md).
- Avaliação por documento esperado, com mínimos no CI: [ADR 0008](docs/adr/0008-avaliacao-da-busca.md).
- Aplicativo em Electron, com a tela isolada e toda a rede no processo principal. Direção visual: [docs/design/atende-ai.md](docs/design/atende-ai.md).

**Como verificar**
- `pytest` e `python ml/avaliacao/rodar.py`.
- Com o sistema no ar: `python -m agent.cli ingest um-arquivo.pdf --visibilidade publico`, esperar alguns segundos e perguntar por algo que só o PDF tem.
- `cd apps/desktop && npm ci && npm start`: arrastar um PDF para a janela, acompanhar a situação e pesquisar.
- Verificado à mão no docker compose completo: PDF com texto, PDF escaneado de duas páginas e foto JPG com acentos foram lidos; PDF corrompido ficou como "Falhou"; conteúdo interno não chegou ao atendente.

**Limitações conhecidas / próximo passo**
- **A busca foi medida só com o embedder falso.** A escolha de um modelo real de embedding continua pendente (precisa de chave). Ao escolher, medir de novo e reajustar peso e corte.
- Com o embedder falso, "Que horas vocês abrem?" ainda traz primeiro o trecho errado (o certo vem entre os três primeiros).
- O OCR não foi medido em foto de celular nem em letra de mão. Tabela em PDF vira texto corrido.
- Falha no processamento não é tentada de novo sozinha, e trocar de modelo de embedding ainda exige reenviar os documentos.
- **Continua sem autenticação** em todos os serviços, com as portas presas em `127.0.0.1`.
- O chunking continua o da Etapa 1 (agora há como medir uma mudança nele).
- O aplicativo não tem instalador, e as perguntas de avaliação são enviadas pela linha de comando, não pelo aplicativo.
- As dependências Python seguem sem arquivo de lock.

### Etapa 1: esqueleto de ponta a ponta e contrato MCP (2026-11-18)

**O que foi feito**
- Plataforma: `pyproject.toml`, `docker-compose.yml`, `.env.example` e CI instalando o projeto com Postgres + pgvector (#10).
- Contrato MCP: a ferramenta `buscar_conhecimento(pergunta, k)` documentada (#11).
- Núcleo: `POST /documentos`, chunking, embeddings e `GET /busca` com filtro de visibilidade (#12).
- Núcleo: armazenamento em Postgres + pgvector e embedding real opcional (#13).
- Servidor MCP implementando o contrato sobre o core-api (#14).
- Agente: interface de LLM com versão falsa e Claude (#16).
- Agente: comandos `ingest` e `ask`, respondendo com trecho e documento de origem (#17).
- Integração: teste de ponta a ponta e teste de vazamento de documento interno (#18).

**Decisões**
- Contrato MCP devolve `{"resultados": [...]}` e a ferramenta não tem parâmetro de visibilidade: [ADR 0001](docs/adr/0001-contrato-mcp.md).
- Um trecho por título markdown, com limite de 800 caracteres: [ADR 0002](docs/adr/0002-chunking.md).
- Embeddings atrás de interface, com implementação falsa como padrão e modelo real ainda não escolhido: [ADR 0003](docs/adr/0003-embeddings.md).
- LLM atrás de interface, Claude como modelo real, sem framework de agente nesta etapa: [ADR 0004](docs/adr/0004-llm-do-agente.md).

**Como verificar**
- Os comandos de "Como rodar" acima, num clone limpo.
- `pytest tests/test_ponta_a_ponta.py`: o documento entra e o agente responde citando a fonte.
- `pytest tests/test_vazamento.py`: documento `interno` nunca chega ao agente.
- CI verde em todos os PRs, com os testes rodando também contra o Postgres.
- Revisão independente de segurança e de código feita por agentes sobre a pilha inteira: nenhum caminho de vazamento de conteúdo interno encontrado; os ajustes apontados entraram nos próprios PRs.

**Limitações conhecidas / próximo passo**
- **Sem autenticação** no core-api e no servidor MCP. As portas só abrem em `127.0.0.1`. Tem que ser resolvido antes de qualquer deploy.
- **Com o embedder falso a busca compara palavras, não significado.** "Que horas vocês abrem?" não encontra "Horário de funcionamento": devolve o trecho de cancelamento, por causa da palavra "horas". E uma pergunta fora do acervo às vezes encontra um trecho por coincidência (21% das perguntas aleatórias no FAQ de exemplo). A Etapa 2 escolhe um modelo real com medição.
- Só texto e markdown. PDF, imagem e OCR entram na Etapa 2.
- Chunking de tamanho fixo escolhido sem medição, sem índice aproximado no banco e sem reprocessamento ao trocar de modelo. Tudo isso é da Etapa 2.
- O Claude como LLM foi testado só com um cliente simulado. Falta uma execução com chave real.
- O nome do arquivo é a identidade do documento: reenviar `faq.md` substitui o anterior, inclusive a visibilidade, sem aviso. Dois arquivos com o mesmo nome em pastas diferentes colidem.
- As dependências têm faixa de versão, mas não há arquivo de lock, e as actions do CI estão presas por tag, não por SHA.
- Nenhum teste automático sobe o `docker compose`. Foi verificado à mão.

## Como contribuir

Leia o [CONTRIBUTING.md](CONTRIBUTING.md) antes do primeiro PR. Resumo: ninguém envia direto na `main`, todo trabalho entra por PR pequeno, com CI verde e uma aprovação.

## Equipe

| Área | Dono | Revisor da vez |
|---|---|---|
| Ingestão e pipeline | a definir | a definir |
| Busca e RAG | a definir | a definir |
| ML e extração | a definir | a definir |
| MCP | a definir | a definir |
| Agente | a definir | a definir |
| Plataforma (CI, infra, avaliação) | @neozmmv | a definir |
