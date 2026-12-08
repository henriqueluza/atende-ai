# ADR 0011: autenticação entre os serviços

- **Data:** 2026-12-07
- **Status:** aceita

## Contexto

Desde a Etapa 1 nenhum serviço confere quem o chama. A proteção era a porta presa em `127.0.0.1` e a conferência do `Host`. Isso deixa qualquer programa da máquina ler e apagar o acervo, inclusive os documentos internos, e impede qualquer deploy.

Quem chama quem hoje:

| Quem chama | Chama | Para quê |
|---|---|---|
| Aplicativo de desktop e linha de comando | core-api | Administrar o acervo: enviar, listar, apagar, avaliar, buscar no interno |
| Servidor MCP | core-api | Buscar no conteúdo público, a pedido do atendente |
| Atendente (serviço, webhook e terminal) | servidor MCP | Usar a ferramenta de busca |
| Aplicativo de desktop | serviço do agente | Testar o atendente e cuidar das conversas |
| Meta | webhook do WhatsApp | Entregar mensagens (já vem assinado, [ADR 0009](0009-canal-whatsapp.md)) |

## Decisão

Cada serviço exige um token de quem o chama, no cabeçalho `Authorization: Bearer`. O token vem do ambiente, é comparado em tempo constante, e **não existe modo sem autenticação**: sem o token configurado o serviço não sobe.

A implementação entra por serviço. Esta ADR vale para todos; o primeiro é o core-api.

No core-api são **dois tokens, com poderes diferentes**:

- `CORE_API_TOKEN_ADMIN`: tudo. É de quem administra o acervo (aplicativo e linha de comando).
- `CORE_API_TOKEN_BUSCA`: só `GET /busca` no conteúdo público. É o único que o servidor MCP recebe.

Regras:

- Tudo que não é `/health` exige token. A conferência fica num ponto só, antes das rotas, então rota nova nasce exigindo o de administração.
- Sem token ou com token errado: `401`. Token de busca fora da busca pública: `403`.
- Cada token tem pelo menos 32 caracteres e os dois têm que ser diferentes.
- Os tokens são sorteados na máquina de quem roda, por `python infra/gerar_tokens.py`, e ficam no `.env`. O repositório não traz token nenhum, nem de exemplo.
- O token nunca é escrito em log, mensagem de erro ou na tela do aplicativo.
- Fora da própria máquina o token só viaja por HTTPS: o aplicativo e a linha de comando recusam endereço remoto sem `https://`.

O servidor MCP segue o mesmo molde, com um token só: `MCP_SERVER_TOKEN`, de quem o chama (serviço do agente, webhook do WhatsApp e linha de comando). Ele tem que ser diferente do token que o servidor usa no núcleo. Quando passa a guardar a agenda, o servidor MCP entra no banco só com um papel restrito ao esquema dela, nunca com a credencial do dono ([ADR 0012](0012-acoes-pela-conversa.md), item 10).

O serviço do agente fecha o desenho com o `AGENT_TOKEN`, exigido nas rotas da equipe (`/perguntas` e `/conversas`). Quem o tem é o aplicativo de desktop. O contêiner do webhook do WhatsApp, que roda o mesmo código e é o único feito para receber a internet, não recebe este token, e o serviço recusa subir se ele for igual ao `MCP_SERVER_TOKEN` (que o webhook tem). No aplicativo, o token é escolhido pelo serviço chamado e não pelo endereço: dois serviços configurados no mesmo endereço não recebem o token um do outro.

## Alternativas consideradas

- **Um token só para o core-api:** mais simples, mas o servidor MCP passaria a ter poder de ler documento interno e de apagar o acervo. Ele é a peça mais exposta, porque atende um agente que lê texto escrito por clientes. Com dois tokens, a regra de visibilidade não depende de o servidor MCP se comportar.
- **Login de pessoa, com senha e sessão (ou OAuth):** vai ser preciso quando houver mais de uma pessoa com permissões diferentes. Hoje quem chama são programas, numa máquina, de um negócio. Sessão, expiração e troca de senha seriam superfície de ataque sem ganho.
- **Certificado em cada serviço (mTLS):** mais forte, mas exige emitir e renovar certificados. É peso demais para um negócio pequeno.
- **Deixar a autenticação para um proxy na frente:** não protege as chamadas entre os serviços nem quem roda sem proxy, e a regra ficaria fora do código, sem teste.
- **Token de exemplo no `.env.example`, para funcionar de primeira:** seria uma credencial conhecida por qualquer pessoa que leia o repositório. Preferimos um comando a mais.
- **Autenticação opcional, ligada só quando a variável existe:** quem esquece a variável fica aberto sem perceber.

## Consequências

- Rodar o sistema ganha um passo: `python infra/gerar_tokens.py` no lugar de `cp .env.example .env`. Quem já tinha um `.env` roda o mesmo comando, que só acrescenta o que falta.
- A regra de visibilidade ganha uma trava independente das outras três: o token do servidor MCP não lê conteúdo interno, mesmo que ele peça.
- O token não expira. Para trocar: `python infra/gerar_tokens.py --trocar` e recriar os serviços. Quem consegue ler o `.env` tem o acesso; a proteção é contra outros programas, páginas abertas no navegador e a rede, não contra quem já usa a máquina como o mesmo usuário.
- Dentro do `docker compose` os serviços conversam sem TLS: o token trafega na rede interna do Docker.
- O aplicativo de desktop lê os seus dois tokens (administração do core-api e rotas da equipe) do `.env` do projeto (ou da variável de ambiente), no processo principal. Quando houver instalador, vai precisar de um campo em Configurações, guardado no cofre do sistema operacional.
- Não há limite de tentativas. Com um token sorteado deste tamanho, adivinhar é inviável; rever se algum serviço for exposto à internet.
- Não há identidade por pessoa nem registro de quem fez o quê. Rever quando houver mais de um usuário.
