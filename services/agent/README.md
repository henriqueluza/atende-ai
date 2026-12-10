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
| `atendimento.py` | O que fazer com cada mensagem: aviso de privacidade, histórico, transferência, apagar dados ([ADR 0010](../../docs/adr/0010-conversas-e-transferencia-para-humano.md)) e a confirmação das ações |
| `acoes.py` | Ferramentas pela conversa: o registro fechado, a conferência dos argumentos, os textos fixos e o laço de ferramentas ([ADR 0012](../../docs/adr/0012-acoes-pela-conversa.md)) |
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

É o mesmo fluxo, com o canal falso: o aviso de privacidade na primeira mensagem, o histórico, "atendente" para chamar uma pessoa e "apagar meus dados". As conversas ficam só na memória do comando. As ações (agendar, cancelar, cobrar) também valem, com a mesma confirmação: o que for marcado fica na agenda do servidor MCP, mesmo depois de fechar o comando.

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
| `GET /conversas/{id}/agenda` | Os horários futuros e as cobranças do cliente desta conversa, lidos na hora do servidor MCP (abaixo). Sem o código de pagamento |
| `GET /conversas/{id}/arquivos/{arquivo_id}` | O conteúdo do arquivo, sempre como anexo (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, sem cache). `404` se o arquivo não for daquela conversa |
| `POST /conversas/{id}/mensagens` | A equipe responde (`{"texto": "..."}`). A conversa passa a `com_humano`. `502` se o WhatsApp recusar |
| `POST /conversas/{id}/devolver` | Devolve ao atendente virtual |
| `DELETE /conversas/{id}` | Apaga a conversa, as mensagens e os arquivos |

Estas rotas e `/perguntas` exigem `Authorization: Bearer <AGENT_TOKEN>` ([ADR 0011](../../docs/adr/0011-autenticacao-entre-os-servicos.md)); sem ele a resposta é `401`. Só `/health` é aberto. O token é um só para a equipe e não identifica a pessoa, então a porta 8002 continua presa em `127.0.0.1` e **não deve ser exposta**.

```bash
curl -H "Authorization: Bearer $AGENT_TOKEN" http://localhost:8002/conversas
```

`GET /conversas/{id}/agenda` é o contrato combinado com o aplicativo (não mude um lado sem o outro):

```json
{
  "disponivel": true,
  "agendamentos": [{"id": "…", "servico": "Corte masculino", "inicio": "2026-11-28T14:00", "fim": "2026-11-28T14:30", "situacao": "marcado"}],
  "cobrancas": [{"id": "…", "agendamento": "…", "servico": "Corte masculino", "valor_centavos": 4500, "situacao": "pendente", "inicio": "2026-11-28T14:00", "agendamento_situacao": "marcado"}]
}
```

- `agendamentos` é o que `consultar_agendamentos` devolve: os horários futuros e marcados (os cancelados não aparecem). `inicio` e `fim` vêm como o servidor MCP devolve (`AAAA-MM-DDTHH:MM`, no fuso do negócio). Cobrança: `pendente`, `paga` ou `cancelada`. O código de pagamento não vem.
- Cada cobrança traz também o horário dela: `inicio` e `agendamento_situacao` (`marcado` ou `cancelado`). É assim que a equipe vê uma cobrança paga de um horário cancelado (dinheiro a devolver). Enquanto o servidor MCP não manda esses dois campos (issue #64), eles vêm `null`; valor fora do formato também vira `null`, sem derrubar a rota.
- No máximo 50 itens em cada lista e valor de até R$ 1 milhão (`valor_centavos` até 100000000, o teto do aplicativo). Acima disso, ou com qualquer campo fora do contrato, a resposta é 503 genérico.
- `disponivel: false`, com as listas vazias, quando o servidor de ferramentas não oferece agenda (instalação sem catálogo) ou o serviço não tem ferramentas. Com agenda e sem cobrança, `cobrancas` vem vazia e `disponivel` continua `true`.
- `404` quando a conversa não existe (ou o id nem é UUID), antes de qualquer chamada ao servidor. `503 {"detail": "Agenda indisponível no momento."}` quando o servidor falha, recusa, demora mais de 10 s ou responde fora do contrato; o detalhe fica só no log, com o tipo do erro. `401` sem o token.
- O `cliente` enviado ao servidor MCP é sempre o id da conversa da URL, conferido como UUID.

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
| `CONFIRMACAO_MINUTOS` | `10` | Por quanto tempo uma ação pendente espera o "sim" do cliente (1 a 60) |
| `NEGOCIO_FUSO` | `America/Sao_Paulo` | Fuso do negócio: é nele que "amanhã" e "às 14h" são lidos. O mesmo que o servidor MCP usa na agenda |
| `ARQUIVO_MAXIMO_MB` | `10` | Tamanho máximo de cada arquivo do cliente (1 a 100) |
| `ARQUIVOS_POR_CONVERSA` | `20` | Quantos arquivos uma conversa guarda (1 a 200); acima disso, recusa educada |

Este caminho ainda não foi exercitado com uma conta real: os testes usam um servidor simulado no formato da Cloud API.

## Ações pela conversa (agenda)

Quando o servidor MCP oferece as ferramentas de agenda, o atendimento do WhatsApp e o `conversar`, que o simula no terminal, passam a consultar horários, agendar, cancelar e cobrar ([ADR 0012](../../docs/adr/0012-acoes-pela-conversa.md)). O `ask` e o `/perguntas` continuam só com busca e redação, sem ações.

**O modelo propõe, o código confirma.**

| Ferramenta | Tipo | O que o agente faz |
|---|---|---|
| `consultar_servicos`, `consultar_horarios`, `consultar_agendamentos`, `consultar_cobrancas` | consulta | Roda direto. O resultado volta ao modelo como dado, só com os campos do contrato de cada consulta (lista fechada: o código de pagamento, um link ou QR code de pagamento e qualquer campo novo ficam de fora), textos de até 120 caracteres e listas de até 50 itens |
| `agendar`, `cancelar_agendamento`, `gerar_cobranca` | ação | Não roda. Vira uma pendência e o cliente recebe uma pergunta fixa ("Confirma Corte masculino em 28/11/2026 às 14:00? Responda SIM...") |
| `buscar_conhecimento` | busca | Continua no passo fixo de antes: os trechos chegam ao modelo junto com a pergunta |
| qualquer outra | | Ignorada, mesmo que o servidor liste (o registro em `acoes.py` é fechado) |

- **Quem é o cliente não é parâmetro do modelo.** O `cliente` sai do esquema que o modelo vê e é sempre preenchido com o id da conversa. Se o modelo mandar um, o valor é descartado.
- **Argumentos conferidos em código** antes de virar pendência: data `AAAA-MM-DD`, início `AAAA-MM-DDTHH:MM` (datas que existem), serviço só com letras (até 60), código de agendamento `[A-Za-z0-9-]`. Argumento inválido não vira pendência: o modelo fica sabendo e pode tentar de novo.
- **A agenda confirma antes da pergunta.** Antes de criar a pendência, o código confere na agenda o que a pergunta vai mostrar. Para `agendar`, consulta `consultar_horarios(servico, dia)`, a não ser que essa consulta já tenha sido feita nesta mensagem; serviço que não existe ou horário ocupado volta ao modelo como erro, sem pendência. Para `cancelar_agendamento` e `gerar_cobranca`, procura o código entre os agendamentos do próprio cliente (`consultar_agendamentos` com o id da conversa); não achou, volta erro ao modelo. A pergunta usa o serviço, o dia e a hora como a agenda devolveu, nunca o texto do modelo, e a pendência (e o registro) leva o nome do serviço como está no catálogo. Para `gerar_cobranca`, a pergunta mostra também o valor, que nunca vem do modelo: o da cobrança que já existe para o agendamento (`consultar_cobrancas`) ou, sem ela, o preço do catálogo (`consultar_servicos`). O serviço é procurado no catálogo como o servidor compara (sem acento, sem diferença de maiúsculas e de espaços; a pontuação conta: "Corte + Barba" não é "Corte Barba"); nenhum ou mais de um com o mesmo nome, nada de pergunta com valor chutado: o cliente recebe "Não consegui conferir o preço desse serviço no catálogo. Para pagar, fale com a equipe: escreva "atendente".". O valor mostrado fica guardado com a pendência (fora dos argumentos que vão ao servidor) e é conferido no "sim" (abaixo). Já paga, a resposta é "Este agendamento já está pago." sem pergunta; preço zero, "Esse serviço não é cobrado: não há pagamento a fazer."; sem como conferir o valor, nada de pergunta. Essas consultas do código são no máximo uma de cada por pendência (até três numa cobrança) e não contam para o limite do modelo.
- **No máximo 4 chamadas de ferramenta por mensagem.** Passou disso, o cliente recebe "Não consegui concluir esse pedido" e conta como um "não encontrei" para a transferência.
- **A mensagem seguinte decide**, comparada inteira e já sem acento e pontuação: "sim", "confirmo", "pode", "ok", "isso mesmo" (e parecidas) executam; "não", "cancela", "deixa" descartam e respondem que nada foi feito (numa pendência de cancelamento, "cancela" e "cancelar" não contam como "não": a mensagem segue o caminho normal); qualquer outra coisa, ou passar de `CONFIRMACAO_MINUTOS`, descarta e trata a mensagem normalmente. "Sim, mas cancele o do número X" não é confirmação.
- **Executa uma vez só.** A pendência sai do banco num comando só (`DELETE ... RETURNING`) antes de chamar a ferramenta: entrega repetida do webhook ou dois "sim" seguidos não executam duas vezes.
- **Pedir uma pessoa, mandar um arquivo (que passa a conversa à equipe), "apagar meus dados", a equipe responder e apagar a conversa** descartam a pendência. Se a pergunta de confirmação não chega ao cliente (o WhatsApp recusa o envio), a pendência também sai. As vencidas são apagadas do banco na limpeza de hora em hora.
- **Uma mensagem por vez em cada conversa.** O serviço trata as mensagens de um mesmo telefone uma de cada vez, arquivos inclusive (trava só na memória do processo), para duas mensagens juntas não trocarem a pendência debaixo da pergunta mostrada.
- **Resultado desconhecido vai para a equipe.** A ação espera no máximo 30 s pela resposta do servidor (a busca continua com o tempo de antes). Se o pedido não saiu daqui (conexão recusada), nada aconteceu: o cliente recebe a mensagem de problema técnico e o registro diz "não executada". Se saiu e a resposta se perdeu (demora, conexão caída, resposta fora do contrato), a ação pode ter acontecido: o registro diz "resultado desconhecido, conferir", o cliente é avisado de que não deu para confirmar, e a conversa vai para a equipe, sem "tente de novo" (que poderia marcar duas vezes). Uma chave de idempotência no contrato fica para depois.
- **O texto livre do modelo não acompanha uma ação pendente.** O cliente lê só a pergunta fixa, e depois só a frase fixa de sucesso ou a frase da ferramenta quando ela recusa ("Esse horário não está mais livre."). Falha de rede vira a mensagem genérica de problema técnico. Falha interna da ferramenta (sem frase pronta) vira "Não consegui concluir esse pedido agora", sem nenhum detalhe do servidor.
- **Toda ação executada fica na conversa** como mensagem de sistema, para a equipe ver no aplicativo: o quê, quando e o resultado. Ela não vai ao cliente nem ao modelo, e some com "apagar meus dados".
- **Resposta sem fonte, de propósito.** Sem ferramentas de agenda, o modelo nem é chamado quando a busca não acha trecho. Com elas, o modelo é chamado mesmo assim, porque precisa poder perguntar "para qual dia?", e uma resposta sem trecho e sem resultado de ferramenta chega ao cliente. A trava contra invenção nessas respostas passa a ser a instrução ao modelo: quando nenhum trecho nem resultado de ferramenta sustenta a resposta, ele diz que não encontrou. As ações não dependem disso. Será medido pelo conjunto de avaliação das ações ([ADR 0012](../../docs/adr/0012-acoes-pela-conversa.md), Consequências).

- **A cobrança.** `gerar_cobranca` é idempotente no servidor: pedir de novo devolve a mesma cobrança e o mesmo código. No "sim", o cliente recebe "Pronto! Para pagar R$ 45,00, use este Pix copia e cola:" e o código; se a cobrança já foi paga entre a pergunta e o "sim", recebe "Este agendamento já está pago.", sem código, e o registro diz "já estava paga". Se o valor cobrado não é o que a pergunta mostrou (o catálogo mudou até o "sim", ou a cobrança ativa não estava entre as 20 mais recentes), o cliente não recebe código: recebe o valor certo, o aviso de que mudou do informado e que uma pessoa da equipe vai conferir; o registro anota os dois valores e a conversa passa à equipe. Pendente sem código (o servidor pode não mandar) dá "Pronto! A cobrança foi gerada. A equipe envia o código de pagamento por aqui." e também passa a conversa à equipe. Resposta fora do contrato (valor negativo ou acima de R$ 1 milhão, situação que não é texto, cobrança de outro agendamento, código com caractere de controle ou longo demais, paga com código) é tratada como resultado desconhecido: registro "resultado desconhecido, conferir" e a conversa vai para a equipe. **Cancelar um horário já pago.** Na pergunta de `cancelar_agendamento`, com `consultar_cobrancas` no servidor, o código consulta as cobranças: havendo cobrança `paga` do agendamento, a pergunta acrescenta "Esse horário já está pago; a equipe combina a devolução com você." (consulta que falha não impede a pergunta). Quem decide é uma segunda consulta, depois que o cancelamento dá certo no "sim", e ela pega também o pagamento que chegou entre a pergunta e o "sim". Com cobrança paga, o cliente recebe "Pronto, o agendamento foi cancelado. Como ele já estava pago (R$ 45,00), chamei uma pessoa da equipe para combinar a devolução com você. Ela responde por aqui assim que puder." (o valor é o da cobrança), o registro anota "cobrança paga <id>: devolução a combinar" e a conversa passa à equipe. Se essa consulta falha ou vem fora do contrato, o cancelamento já aconteceu: o cliente recebe o texto normal, o registro diz "conferir se havia pagamento" e a conversa passa à equipe. Sem cobrança paga, ou sem a ferramenta de cobrança, nada muda. O atendente não promete prazo nem valor de devolução além do valor pago; a devolução é da equipe, fora do sistema. As recusas do servidor ("Agendamento não encontrado.", "Esse horário já passou. Fale com a equipe sobre o pagamento." e as outras do contrato) chegam ao cliente como estão. **O código de pagamento não é guardado:** no histórico a mensagem fica com "[código Pix enviado ao cliente; não fica guardado]" no lugar dele, e ele não entra no registro de sistema, no log nem no que vai ao modelo. O cliente dizer que pagou ou mandar comprovante não muda nada: a instrução do Claude diz que valor e situação de pagamento só vêm das ferramentas.
- **O catálogo de serviços.** O servidor só aceita o nome inteiro de um serviço ("Corte masculino", sem diferenciar acento, maiúscula e espaços). `consultar_servicos` devolve os nomes aceitos; resultado fora do contrato (sem lista de objetos com nome de texto curto) vira problema técnico. A instrução do Claude manda consultar os serviços antes de consultar horários ou agendar quando não souber o nome exato.

Com o Claude (`LLM_PROVIDER=anthropic`), o modelo escolhe pela API de tool use, uma ferramenta por vez. Sem chave, o `LLMFalso` escolhe por palavras-chave, de forma determinística. Dá para demonstrar e testar, mas é bem limitado:

| O cliente escreve | O `LLMFalso` faz |
|---|---|
| "agendar"/"marcar" + dia | consulta os serviços (`consultar_servicos`) e escolhe um (abaixo) |
| "agendar"/"marcar" + serviço + dia + hora ("quero agendar um corte masculino amanhã às 14h") | pede `agendar` |
| "agendar"/"marcar" + serviço + dia, sem hora | consulta os horários livres |
| "agendar" sem dia | pede o serviço, o dia e a hora |
| "horário livre"/"vaga"/"disponível" + dia | consulta os serviços e depois os horários livres do escolhido |
| a resposta a "Qual deles?" ("corte masculino amanhã às 14h") | continua o pedido de agenda, como se tivesse "agendar" |
| "cancelar"/"desmarcar" | consulta os agendamentos; com um só (ou o código dele na frase), pede `cancelar_agendamento`; com vários, lista com os códigos |
| "meus agendamentos" | lista os agendamentos |
| "quero pagar", "me manda o pix", "gerar a cobrança", "pagar" e o código (intenção de pagar; agendar na mesma frase vence) | consulta os agendamentos; com um só (ou o código dele na frase), pede `gerar_cobranca`; com vários, pergunta qual, com os códigos |
| "já paguei?", "minhas cobranças", "já está pago?", "meu pagamento caiu?", "o pagamento entrou?", "recebeu meu pix?", "confirmou o pagamento?" (a situação; "aceitam pix?" fica no acervo) | lista as cobranças com a situação que o servidor devolve |
| qualquer outra coisa | responde com o trecho do acervo, como antes |

Como o `LLMFalso` escolhe o serviço pelo catálogo: vale o nome inteiro que aparece na mensagem e, entre vários, o mais longo ("manicure e pedicure" ganha de "manicure"). Sem nome inteiro, compara palavra por palavra: com um só serviço candidato, usa esse; com vários, pergunta qual ("Temos Corte feminino, Corte masculino e Corte infantil. Qual deles?") sem chamar mais nada; sem nenhum, lista os serviços. O roteiro "consultar horários" gasta 2 chamadas do modelo (`consultar_servicos` e `consultar_horarios`); o roteiro "agendar" gasta 2 do modelo (`consultar_servicos` e `agendar`, que vira a pendência) e 1 consulta do código (`consultar_horarios`, fora do limite), e o `agendar` de fato depois do "sim". Se o servidor não oferece `consultar_servicos`, o serviço é só a primeira palavra depois de "agendar", "marcar" ou "para", como antes.

Limites do `LLMFalso`: o dia é "hoje", "amanhã", "depois de amanhã", `10/12`, `10/12/2026` ou `2026-12-10` (não entende "sábado" nem "semana que vem"); a hora é `14h`, `14h30`, `14:00` ou "às 9".

Testes: `pytest services/agent` (servidor MCP simulado, sem rede). As ações usam um servidor de ferramentas falso em memória, `tests/agenda_falsa.py`, que também serve ao teste de ponta a ponta em `tests/test_acoes_ponta_a_ponta.py`.
