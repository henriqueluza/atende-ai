# ADR 0010: histórico de conversa e transferência para humano

- **Data:** 2026-11-27
- **Status:** aceita

## Contexto

No terminal cada pergunta era independente. No WhatsApp o cliente conversa: pergunta "e no domingo?", manda "oi", pede para falar com alguém. E o atendente virtual não pode ser o fim da linha quando não sabe responder. O ADR 0004 deixou para esta etapa a decisão sobre framework de agente e tool use.

## Decisão

**Conversas no Postgres**, em duas tabelas do próprio agente (`conversas` e `mensagens`), com repositório em memória para testes, como no core-api. Uma conversa por telefone. Cada mensagem guarda autor (`cliente`, `agente`, `humano`, `sistema`), texto e, nas do atendente virtual, as fontes usadas.

**Histórico para o modelo:** as últimas 6 falas vão dentro da mensagem, numa marcação `<conversa>` com o mesmo tratamento dos trechos (são contexto, não instruções, e não conseguem fechar a marcação). A busca continua sendo feita com a pergunta atual; quando ela não acha nada e começa como continuação ("E...", "Mas e..."), é refeita junto com a pergunta anterior do cliente.

**Três situações** por conversa:

| Situação | Quem responde |
|---|---|
| `com_agente` | o atendente virtual |
| `aguardando_humano` | ninguém ainda: foi transferida e a equipe não respondeu |
| `com_humano` | a equipe; o virtual fica calado |

A transferência acontece quando o cliente pede (palavras como "atendente", "humano", "falar com alguém") ou quando o virtual não soube responder duas vezes seguidas (`TRANSFERIR_APOS`). A equipe responde pelo aplicativo de desktop (`POST /conversas/{id}/mensagens`) e devolve a conversa quando termina (`POST /conversas/{id}/devolver`). Uma conversa com a equipe parada há 24 horas volta sozinha ao virtual na próxima mensagem do cliente: depois desse prazo o WhatsApp não deixa mais a equipe responder.

**Regras fixas antes do modelo.** Pedido de pessoa, pedido de apagar dados, cumprimento, mensagem longa demais e limite por minuto são decididos por código, sem LLM. São poucos casos, precisam ser previsíveis e funcionam igual com o LLM falso.

**Sem framework de agente e sem tool use, ainda.** O fluxo continua sendo "buscar, depois redigir", com uma ferramenta só. A decisão fica para a Etapa 4, quando houver agenda e pagamento.

**A citação da fonte sai do texto enviado ao cliente** (`[faq-salao.md]` não diz nada a ele) e fica guardada junto da mensagem, para a equipe conferir no aplicativo.

## Alternativas consideradas

- **Reescrever a pergunta com o LLM antes de buscar** ("e no domingo?" vira "o salão abre no domingo?"): resolve bem mais casos de continuação, mas dobra as chamadas ao modelo e não existe com o LLM falso. É o próximo passo natural quando houver chave e avaliação de respostas.
- **Deixar o modelo decidir quando transferir:** mais flexível, mas uma transferência que depende do humor do modelo é difícil de testar e de explicar. Com tool use, na Etapa 4, vira uma ferramenta a mais.
- **Histórico como mensagens alternadas da API** (`user`/`assistant`): o modelo trataria as falas antigas do atendente como dele e as do cliente como instruções. Dentro de uma marcação, tudo é dado.
- **Banco separado para as conversas:** isola melhor os dados pessoais do acervo, mas é mais uma peça para operar. Ficam no mesmo Postgres, em tabelas que só o agente toca.
- **Avisar a equipe por e-mail ou por outro WhatsApp:** útil, mas é outro canal para configurar. Por enquanto a equipe vê no aplicativo quantas conversas aguardam.

## Consequências

- Reconhecer pedido de pessoa por palavras tem falso positivo ("o atendente virtual é ruim" transfere) e falso negativo ("me liga"). O erro mais comum é o que protege o cliente: chamar uma pessoa sem precisar.
- A busca de continuação só pega frases que começam com "E" ou "Mas e". "E aí, quanto custa?" funciona; "quanto custa isso?" depende da busca achar algo sozinha.
- A equipe só fica sabendo de uma transferência se estiver com o aplicativo aberto.
- Duas mensagens do mesmo cliente que chegam juntas são atendidas em paralelo, e as respostas podem sair fora de ordem.
- A qualidade das respostas no WhatsApp ainda não é medida (a avaliação do ADR 0008 mede só a busca). Guardar as fontes de cada resposta é o primeiro passo para isso.
- O que fica guardado e por quanto tempo está em [docs/lgpd.md](../lgpd.md).
