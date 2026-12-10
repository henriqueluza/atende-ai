# Dados pessoais no atendimento pelo WhatsApp (LGPD)

Este documento descreve o que o sistema faz com dados pessoais. Ele não substitui a avaliação jurídica de quem usa o sistema: o negócio que atende os clientes é o **controlador** e precisa, no mínimo, de uma política de privacidade própria e de um canal de contato do encarregado.

## O que é guardado

| Dado | Onde | Por quê |
|---|---|---|
| Telefone do cliente | tabela `conversas` | Sem ele não há como responder |
| Texto das mensagens (cliente, atendente virtual, equipe) | tabela `mensagens` | Dar contexto à conversa e deixar a equipe assumir |
| Trechos do acervo usados em cada resposta | tabela `mensagens` | A equipe confere de onde veio a resposta |
| Identificador da mensagem no WhatsApp | tabela `mensagens` | Reconhecer entrega repetida |
| Ação que espera o "sim" do cliente (ferramenta, serviço, dia e hora ou código do agendamento) | tabela `pendencias`, uma por conversa | Executar só o que o cliente confirmou. Sai na confirmação, na desistência, na mensagem seguinte ou em `CONFIRMACAO_MINUTOS` (padrão 10) |
| Registro de cada ação executada (o quê, quando, resultado) | tabela `mensagens`, como mensagem de sistema | A equipe vê o que o atendente fez em nome do cliente ([ADR 0012](adr/0012-acoes-pela-conversa.md)) |
| Arquivos que o cliente envia (PDF, JPG, PNG): conteúdo, nome saneado, tipo, tamanho e data | tabela `arquivos_da_conversa` | A equipe vê o documento que o cliente mandou (receita, comprovante, exame) |
| Horários marcados: id da conversa, serviço, início, fim e situação | tabela `agenda.agendamentos` (servidor MCP, que só alcança esse esquema) | Marcar, consultar e cancelar horários pela conversa ([ADR 0012](adr/0012-acoes-pela-conversa.md)). Não tem telefone nem texto: o cliente aparece só pelo id da conversa |
| Cobranças dos agendamentos: id da conversa, agendamento, serviço, valor, código Pix, situação e datas (criada, paga, cancelada) | tabela `agenda.cobrancas` (servidor MCP, no mesmo esquema) | Gerar e consultar o Pix de um horário pela conversa (ADR 0012, itens 5 e 6). Não tem telefone, nome, CPF, dado bancário nem dado de cartão: o cliente aparece só pelo id da conversa. Quem pagou e de que conta fica com o provedor de pagamento, não aqui |

O que **não** é guardado: nome do perfil, foto de perfil, áudio, vídeo, figurinha, localização ou arquivo de outro tipo. Mensagem que não é texto nem arquivo aceito é registrada só como "(mensagem que não é texto)".

### Arquivos enviados pelo cliente

- **Onde ficam:** junto da conversa, numa tabela própria, com apagamento em cascata pela conversa. **Nunca** no acervo: o que o cliente manda não vira fonte de resposta ([ADR 0012](adr/0012-acoes-pela-conversa.md), item 8).
- **Quem vê:** só a equipe, pelas rotas `/conversas` (com o token da equipe). O download sai sempre como anexo, para nenhum navegador abrir o conteúdo sozinho.
- **Quem não vê:** o modelo (o conteúdo nunca vai à Anthropic), o core-api e os logs. O log registra só o id do arquivo e o motivo de uma recusa, nunca o nome, a legenda, o conteúdo ou o endereço de download da Meta (o log do `httpx` fica em WARNING).
- **O que vai para o histórico:** uma mensagem do cliente com o nome saneado e a legenda. Como qualquer mensagem, ela pode ir ao modelo nas falas anteriores (com `LLM_PROVIDER=anthropic`).
- **Limites:** `ARQUIVO_MAXIMO_MB` (padrão 10) por arquivo e `ARQUIVOS_POR_CONVERSA` (padrão 20).
- **Dado sensível:** um exame ou documento pessoal é dado pessoal sensível na maioria dos casos. O cliente escolhe enviar; o aviso de privacidade não fala de arquivos especificamente.

### Horários e cobranças pela conversa

- **O código de pagamento não é guardado pelo agente.** O Pix copia e cola vai ao cliente na mensagem de sucesso, mas no histórico da conversa essa mensagem fica com "[código Pix enviado ao cliente; não fica guardado]" no lugar do código. Ele não entra no registro de sistema da ação nem no log, e não vai ao modelo: o resultado das consultas chega ao modelo só com os campos de uma lista fechada, sem o código e sem link ou QR code de pagamento. A pendência de cobrança guarda o valor mostrado na pergunta (para conferir a resposta do servidor), nunca o código. Quem guarda o código é o servidor MCP, junto da cobrança.
- **O que a equipe passa a ver:** pela rota `GET /conversas/{id}/agenda` (com o token da equipe), os horários futuros do cliente daquela conversa (serviço, início, fim e situação) e as cobranças (serviço, valor, situação, e o início e a situação do horário de cada uma), lidos na hora do servidor MCP. O código de pagamento não vai para a equipe. O agente não guarda nada disso: cada pedido consulta o servidor, sempre com o id da conversa da URL como cliente.

## O que o cliente fica sabendo

A primeira resposta de toda conversa é um aviso: quem está respondendo é um atendente virtual, a conversa fica guardada por um número de dias, e como falar com uma pessoa ou apagar os dados. O texto está em `aviso_de_privacidade` (`services/agent/agent/atendimento.py`).

## Prazo de guarda

`RETENCAO_DIAS` (padrão 30). De hora em hora o serviço apaga as mensagens e os arquivos mais antigos que o prazo e as conversas paradas há mais tempo que ele. Depois disso, um novo contato do mesmo telefone é uma conversa nova, com novo aviso.

## Direitos do titular

| Direito | Como é atendido |
|---|---|
| Eliminação | O cliente escreve "apagar meus dados" e a conversa inteira, com os arquivos, é apagada na hora, em qualquer situação, junto com a ação pendente e o registro das ações. A equipe faz o mesmo pelo aplicativo ("Apagar conversa") ou por `DELETE /conversas/{id}` |
| Acesso | `GET /conversas/{id}` devolve tudo que existe sobre a conversa, com a lista de arquivos; cada arquivo sai por `GET /conversas/{id}/arquivos/{arquivo_id}`, e os horários e as cobranças por `GET /conversas/{id}/agenda`. A entrega ao cliente é feita pela equipe |
| Revisão por pessoa | O cliente escreve "atendente" e a conversa passa para a equipe |
| Informação | O aviso da primeira mensagem |

## Quem mais recebe os dados (operadores)

| Operador | O que recebe | Quando |
|---|---|---|
| Meta (WhatsApp) | Telefone, todas as mensagens e os arquivos (a Meta já os tem: o cliente enviou por ela) | Sempre: é o canal |
| Anthropic | A pergunta, as últimas 6 falas da conversa, os trechos do acervo e, quando o servidor MCP oferece a agenda, o resultado das consultas (serviços, horários livres, os agendamentos e as cobranças do próprio cliente, estas sem o código de pagamento). **Não** recebe o telefone nem o id da conversa | Só com `LLM_PROVIDER=anthropic` |
| Serviço de embeddings | O texto da pergunta | Só com `EMBEDDINGS_PROVIDER=openai` |

Com os padrões (`fake`), nada sai da máquina além do WhatsApp.

## Cuidados no código

- **Logs sem dado pessoal:** os registros identificam a conversa pelo id interno. Telefone, texto de mensagem e credenciais não são escritos, e há teste para isso nos pontos de falha. O log de acesso do core-api registra a chamada de busca sem a pergunta.
- **Telefone mascarado para a equipe:** as rotas `/conversas` devolvem só os quatro últimos dígitos. A equipe responde pelo sistema e não precisa do número.
- **Entrada autenticada:** o webhook só processa o que vem assinado pela Meta.
- **Documento interno não chega ao cliente:** o atendente continua enxergando o acervo só pelo servidor MCP, que fixa `visibilidade=publico`. Há teste de vazamento pelo caminho do WhatsApp.
- **Ação só com o cliente certo:** nas ferramentas de agenda, o cliente é sempre o id da conversa, preenchido pelo código. O modelo não escolhe de quem é o horário, e um cliente só consulta e cancela os próprios ([ADR 0012](adr/0012-acoes-pela-conversa.md)). O servidor MCP recebe esse id, nunca o telefone.
- **Cobrança sem dado de pagador:** o atendente gera um Pix, não recebe pagamento. Dado de cartão nunca passa pela conversa nem pelo servidor. A notificação do provedor traz só o id da cobrança, a situação e o valor; o servidor recusa qualquer campo a mais (nome, documento ou conta do pagador não têm onde entrar). O log da notificação tem só o tipo da recusa e o id da cobrança.
- **Limite por cliente:** acima de `LIMITE_POR_MINUTO` mensagens por minuto, as mensagens são ignoradas e não são guardadas. A contagem fica só na memória do serviço, por um minuto.

## O que falta

- **Sem login por pessoa nas rotas da equipe.** `/conversas` exige um token ([ADR 0011](adr/0011-autenticacao-entre-os-servicos.md)) e fica na porta 8002, presa em `127.0.0.1`. O token é um só para a equipe toda: quem lê o `.env` lê as conversas, e não há registro de quem leu ou respondeu. Precisa de login antes de qualquer uso fora de um computador só.
- **Sem criptografia própria.** As mensagens e os arquivos ficam em claro no Postgres. A proteção em repouso depende do disco e do banco de quem hospeda.
- **Horários marcados não são apagados com a conversa.** Nem o "apagar meus dados" nem o prazo de guarda removem as linhas de `agenda.agendamentos`. Depois que a conversa some, o horário fica ligado a um id que não aponta mais para telefone nenhum, mas continua guardado. Falta decidir o prazo de guarda da agenda e ligar a eliminação da conversa à dela.
- **Cobranças também não são apagadas com a conversa**, pelo mesmo motivo dos horários (`agenda.cobrancas`). Registro de pagamento pode ter prazo de guarda próprio, por obrigação fiscal: decidir junto com o da agenda.
- **O sistema não devolve dinheiro.** Cobrança paga continua paga quando o horário é cancelado, e um pagamento que chega depois do cancelamento também é registrado como pago. A devolução é feita pela equipe, fora do sistema. Falta mostrar essas cobranças no aplicativo (ADR 0012, item 6 da ordem de entrega).
- **O backup do banco não é coberto** pela limpeza nem pelo "apagar meus dados".
- **Sem registro de quem da equipe leu ou respondeu** cada conversa.
- **Dado sensível escrito pelo cliente** (saúde, por exemplo) é guardado como qualquer mensagem e, com o Claude ligado, enviado à Anthropic.
- **"Apagar meus dados" não mexe na agenda.** Os horários marcados ficam no servidor MCP, ligados ao id da conversa apagada, até a equipe cancelar. O id não leva ao telefone depois que a conversa some, mas o horário (serviço, dia e hora) continua lá.
- **Arquivo sem verificação de vírus.** O tipo é conferido pelos primeiros bytes e o download sai como anexo, mas um PDF pode trazer conteúdo malicioso. Quem baixa deve abrir num leitor atualizado.
- **Sem registro de quem baixou** cada arquivo, pelo mesmo motivo do token único da equipe.
- A base legal de cada tratamento (execução de contrato, legítimo interesse, consentimento) é decisão do controlador e não está definida aqui.
