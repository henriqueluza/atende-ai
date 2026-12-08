# desktop

Aplicativo de desktop do atende-ai, para quem administra o negócio: acompanhar as conversas do WhatsApp e assumir as que o atendente virtual transferiu, enviar documentos, pesquisar, testar o atendente e acompanhar a qualidade da busca. Electron + React + TypeScript.

## Como rodar

Pré-requisitos: Node 22 ou mais novo. Para usar dados de verdade, o sistema no ar (`docker compose up -d --wait` na raiz).

```bash
cd apps/desktop
npm ci
npm run dev        # abre a janela com recarga automática
npm start          # compila e abre como o app final
npm run dev:web    # só a tela, no navegador, com dados de exemplo
```

Sem o servidor no ar, a lista mostra o erro com o botão **Ver com dados de exemplo**: um acervo fictício de salão, guardado só na memória.

```bash
npm run typecheck && npm test && npm run build
```

## Telas

| Tela | O que faz |
|---|---|
| Conversas | Conversas do WhatsApp, com as que aguardam uma pessoa no topo e a contagem no menu. Mostra o histórico (cliente, atendente virtual, equipe e avisos do sistema; as fontes de cada resposta do atendente ficam recolhidas), responde como equipe, devolve ao atendente virtual e apaga a conversa (pedido de eliminação de dados, com confirmação). Os arquivos que o cliente mandou (PDF, JPG, PNG) aparecem acima do histórico com tipo, tamanho e data, e **Salvar** grava cada um onde você escolher; o aplicativo nunca abre nem mostra o conteúdo. O diálogo de salvar diz de qual cliente é o arquivo (telefone mascarado), e quem trocar de conversa ou de tela enquanto ele baixa vê na barra do topo que há um arquivo sendo salvo e, ao terminar, um aviso com o resultado. Atualiza sozinha a cada 5 segundos sem perder o texto digitado, a posição de leitura nem o foco. O telefone vem mascarado do servidor. Acima dos arquivos ficam os **horários e cobranças** do cliente (só leitura): os horários marcados que ainda vão acontecer (serviço, dia e hora) com a cobrança de cada um embaixo (valor em reais e situação: pendente, paga, cancelada). Cobrança de horário que não está na lista (cancelado ou que já passou) aparece em linha própria, com o dia e a hora do horário dela e, quando o servidor diz, se ele foi cancelado. Cobrança paga de horário cancelado vem primeiro, com **Devolver R$ …** na linha e no cabeçalho, porque a equipe precisa devolver o dinheiro; também é devolução quando a cobrança não diz, mas o horário de mesmo id na lista está cancelado. Cobrança paga cujo horário não se conhece (o servidor não informa a situação e o horário não está na lista) aparece sem destaque, com "Situação do horário não informada", em vez de parecer que está tudo certo. A agenda é relida a cada 30 segundos (cada leitura custa chamadas ao servidor de ferramentas); a conversa, a cada 5. Dia e hora aparecem como o servidor manda, no fuso do negócio, mesmo com o computador em outro fuso. Sem horário nem cobrança, não aparece nada; servidor sem agenda (ou de versão anterior, sem a rota) mostra uma linha discreta dizendo que a agenda não está ligada; agenda fora do ar vira um aviso que tenta de novo na próxima atualização. Marcar e cancelar continuam pela conversa com o atendente |
| Documentos | Lista o acervo com a situação de cada arquivo, envia (botão ou arrastando para a janela), troca a visibilidade e exclui. Atualiza sozinha enquanto houver arquivo na fila |
| Documento | Trechos indexados, com a página, e as etapas do processamento |
| Pesquisa | Trechos que o acervo devolve, com a nota e o corte do atendente. Público ou interno; híbrida, por significado ou por palavras |
| Testar atendente | A resposta que o cliente receberia, com as fontes ao lado. Só conteúdo público |
| Qualidade da busca | Acerto por execução e perguntas que falharam. "Avaliar de novo" repete o último conjunto |
| Configurações | Endereço dos três serviços e dados de exemplo |

Com **dados de exemplo** ligado (Configurações), nada é lido nem gravado no servidor. As conversas de exemplo são do salão e têm uma em cada situação; uma delas já passou de 24 horas, para mostrar a recusa do WhatsApp ao responder, e outra tem um PDF e uma imagem do cliente (salvar diz que é arquivo de exemplo e não grava nada). Três têm agenda: uma com horário marcado e cobrança paga, uma com cobrança pendente (e outra, paga, de um horário que já passou) e uma com o horário cancelado depois de pago (a que pede devolução; o horário não está na lista, como no servidor de verdade). Se o servidor em uso for de uma versão anterior e não tiver alguma função, a tela diz isso em vez de mostrar dado inventado.

## Como é por dentro

```
electron/main.mjs      janela, permissões, IPC
electron/backend.mjs   único ponto que fala com a rede; valida toda entrada
electron/arquivos.mjs  salvar arquivo do cliente: download conferido, diálogo, gravação
electron/preload.cjs   ponte: expõe quatro funções à tela
src/api/tipos.ts       contrato entre tela e servidor
src/api/real.ts        servidor de verdade, via IPC
src/api/exemplo.ts     servidor de exemplo em memória
src/screens/           uma tela por arquivo
src/styles/            tokens e CSS (ver docs/design/atende-ai.md)
```

### O que o aplicativo chama

| Serviço | Chamadas |
|---|---|
| core-api (`8000`) | `GET/POST /documentos`, `POST /documentos/arquivo`, `GET/PATCH/DELETE /documentos/{id}`, `GET /busca`, `GET /avaliacao`, `POST /avaliacao/execucoes` |
| agent (`8002`) | `POST /perguntas`, `GET /conversas`, `GET/DELETE /conversas/{id}`, `GET /conversas/{id}/arquivos/{arquivo_id}`, `GET /conversas/{id}/agenda`, `POST /conversas/{id}/mensagens`, `POST /conversas/{id}/devolver` |
| os três | `GET /health` |

O formato de cada resposta está em `src/api/tipos.ts`.

## Segurança

- A tela roda em sandbox, sem Node, com isolamento de contexto. Ela não acessa a rede (`connect-src 'none'`): pede ao processo principal por IPC.
- O processo principal confere a origem de cada chamada, aceita só uma lista fixa de operações e valida todos os campos antes de montar a requisição.
- Endereço de servidor: só `http(s)`, sem usuário e senha. HTTP sem TLS só para `localhost`, porque o token e os documentos trafegariam abertos na rede.
- O token de administração do core-api ([ADR 0011](../../docs/adr/0011-autenticacao-entre-os-servicos.md)) é lido pelo processo principal, da variável `CORE_API_TOKEN_ADMIN` ou do `.env` da raiz do projeto. O das rotas da equipe do serviço do atendente (`AGENT_TOKEN`) é lido do mesmo jeito. Cada um só acompanha os pedidos ao seu serviço, e nenhum chega à tela.
- Arquivo do cliente: a tela manda só os dois ids (conferidos como UUID antes de qualquer pedido). O processo principal baixa com o `AGENT_TOKEN`, aceita só `application/pdf`, `image/jpeg` e `image/png` com a assinatura certa nos primeiros bytes, corta a leitura em 25 MB, sanea de novo o nome sugerido (sem caminho, sem caractere de controle, extensão do tipo de verdade) e grava só onde a pessoa escolheu no diálogo, com a extensão do tipo. A gravação é num temporário novo da mesma pasta (criado agora, só para a conta da pessoa, `0600`) que depois troca de lugar com o escolhido: o arquivo final fica `0600` mesmo substituindo um que existia, um link simbólico no lugar escolhido é trocado (o alvo dele fica intacto) e uma falha no meio não trunca o arquivo antigo nem deixa temporário. No Windows o modo `0600` praticamente não tem efeito: vale a permissão da pasta. O conteúdo não volta para a tela e o aplicativo nunca abre, executa nem mostra o arquivo.
- Agenda da conversa: a tela manda só o id da conversa (conferido como UUID na tela e de novo no processo principal, antes de qualquer pedido). A resposta é conferida campo a campo (horário no formato `AAAA-MM-DDTHH:MM` e que exista no calendário, valor em centavos inteiros, situações da lista fechada); item fora do contrato é descartado, e o início e a situação do horário de uma cobrança, se vierem fora do contrato, viram "não informado" sem derrubar a cobrança; id repetido é descartado (fica o primeiro) e cada lista para em 200 itens e o que vier a mais (um código de pagamento, por exemplo) não chega à tela. Os horários são mostrados como chegam, no fuso do negócio, sem conversão para o fuso da máquina.
- A janela não navega para fora, não abre outras janelas e nega todas as permissões de navegador.
- Dependências com versão exata e `package-lock.json`.

## Limitações conhecidas

- O aplicativo salva arquivos do cliente de até 25 MB. Se o serviço do atendente estiver configurado com `ARQUIVO_MAXIMO_MB` acima de 25, os arquivos maiores aparecem na lista mas não salvam (a tela diz que passaram do limite).
- Não há instalador: roda a partir do código. Empacotar (electron-builder ou Forge) e assinar ficam para depois.
- O conjunto de perguntas da avaliação é enviado pela linha de comando; o aplicativo só repete o último.
- Os tokens vêm do `.env` do projeto: ainda não há campo para eles em Configurações (vai ser preciso quando houver instalador).
- O texto das mensagens vem de clientes: é mostrado sempre como texto puro. A tela não tem como ver o telefone inteiro.
- A conversa de teste não guarda histórico entre aberturas do app.
