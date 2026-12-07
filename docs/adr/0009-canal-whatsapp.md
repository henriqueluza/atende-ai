# ADR 0009: canal do WhatsApp

- **Data:** 2026-11-27
- **Status:** aceita

## Contexto

O atendente precisa conversar com clientes pelo WhatsApp. Isso traz o primeiro ponto do sistema exposto à internet (o WhatsApp entrega as mensagens chamando um endereço nosso) e a primeira credencial que dá poder de falar em nome do negócio.

## Decisão

API oficial do WhatsApp (Cloud API, da Meta), atrás de uma interface `Canal` com versão falsa como padrão, igual a embeddings e LLM. Sem biblioteca nova: o envio é uma chamada HTTP com `httpx` e a assinatura do webhook é HMAC-SHA256 da biblioteca padrão.

O webhook é um serviço separado (`agent.whatsapp`, porta 8003) que só tem `GET /webhook` (verificação), `POST /webhook` e `/health`. As rotas de quem administra (`/conversas`) ficam no serviço do agente, na porta 8002, que continua presa em `127.0.0.1`. Os dois leem as conversas do mesmo Postgres.

No `POST /webhook`:

- o corpo é lido até 256 KB e a assinatura `X-Hub-Signature-256` é conferida sobre os bytes recebidos, em tempo constante, antes de qualquer interpretação. Sem assinatura válida, nada é processado;
- só são aceitas mensagens do nosso número (`phone_number_id`); avisos de entrega e tudo que foge do formato esperado são ignorados;
- a resposta `200` sai na hora e o atendimento roda depois. A Meta repete a entrega quando demora, então cada mensagem é reconhecida pelo identificador dela (`wamid`) e a repetição não gera segunda resposta.

## Alternativas consideradas

- **Bibliotecas não oficiais** (Evolution API, Baileys, whatsapp-web.js): mais fáceis de ligar num número comum, mas simulam o WhatsApp Web, violam os termos de uso e o número pode ser banido. Para um negócio, perder o número é o pior resultado possível.
- **Twilio ou outro intermediário:** onboarding mais simples, mas mais um operador recebendo os dados dos clientes (LGPD) e custo por mensagem. A interface `Canal` deixa essa troca barata se for preciso.
- **Webhook no mesmo serviço do agente:** uma peça a menos, mas `/perguntas` e `/conversas` não têm autenticação. Separar os serviços faz a exposição ser decidida por porta, não por alguém lembrar de configurar o proxy caminho a caminho.
- **Processar antes de responder ao webhook:** mais simples, mas uma resposta do modelo pode passar do tempo que a Meta espera, e ela reentregaria a mensagem.

## Consequências

- Sem credenciais nada muda: o canal falso não envia nada, e `python -m agent.cli conversar` simula a conversa no terminal.
- Para ligar de verdade é preciso uma conta WhatsApp Business na Meta, um endereço HTTPS público apontado para a porta 8003 e as quatro credenciais no `.env`. Passo a passo em `services/agent/README.md`.
- Só mensagem de texto. Áudio, imagem e documento recebem um pedido para escrever (documentos enviados pelo cliente são da Etapa 4).
- Depois de 24 horas sem mensagem do cliente o WhatsApp só aceita mensagens de modelo aprovado ("template"). Não usamos modelos: a equipe vê o motivo da recusa e a conversa volta ao atendente virtual.
- A resposta ao cliente é processada em memória depois do `200`. Se o serviço cair nesse intervalo, a mensagem fica sem resposta (a Meta não reentrega o que já foi aceito). Uma fila durável resolve, quando o volume justificar.
- A versão da Graph API fica em `WHATSAPP_API_VERSAO`. A Meta aposenta versões antigas: é manutenção periódica.
- **Não foi testado contra a Meta de verdade** (precisa de conta e credenciais). Os testes cobrem o formato documentado da Cloud API com um servidor simulado.
