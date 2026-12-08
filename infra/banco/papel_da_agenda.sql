-- Papel e esquema da agenda (ADR 0012). Rodado por um superusuário a cada subida, pelo
-- serviço db-preparo do docker compose (ver preparar.psql). Pode ser repetido à vontade.
--
-- O servidor MCP entra no banco só como mcp_agenda: um papel sem nenhum poder especial, dono do
-- esquema agenda e sem privilégio em nada fora dele (acervo, conversas, mensagens). Assim a
-- regra de visibilidade da ADR 0011 continua não dependendo de o servidor MCP se comportar.
--
-- A senha vem de current_setting('atende.senha_mcp_agenda'), posta antes por quem roda este
-- arquivo. Ela não está no texto de nenhum comando que vá para o log.

DO $$
DECLARE
    senha text := current_setting('atende.senha_mcp_agenda', true);
BEGIN
    IF senha IS NULL OR length(senha) < 32 THEN
        RAISE EXCEPTION 'MCP_AGENDA_DB_PASSWORD ausente ou curta: rode python infra/gerar_tokens.py';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mcp_agenda') THEN
        CREATE ROLE mcp_agenda;
    END IF;
    -- Acerta a senha com a do .env e tira qualquer poder que alguém tenha dado ao papel.
    EXECUTE format(
        'ALTER ROLE mcp_agenda WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION '
        'NOBYPASSRLS NOINHERIT PASSWORD %L',
        senha
    );
END
$$;

-- O papel não é membro de nenhum outro: não herda acesso de ninguém.
DO $$
DECLARE
    grupo text;
BEGIN
    FOR grupo IN
        SELECT r.rolname
        FROM pg_auth_members m
        JOIN pg_roles r ON r.oid = m.roleid
        JOIN pg_roles u ON u.oid = m.member
        WHERE u.rolname = 'mcp_agenda'
    LOOP
        EXECUTE format('REVOKE %I FROM mcp_agenda', grupo);
    END LOOP;
END
$$;

CREATE SCHEMA IF NOT EXISTS agenda AUTHORIZATION mcp_agenda;
ALTER SCHEMA agenda OWNER TO mcp_agenda;
ALTER ROLE mcp_agenda SET search_path = agenda;

-- Fora do esquema agenda, nada: nem criar objetos nem ler tabelas, diretamente ou pelo PUBLIC
-- (o pseudo-papel de todos). As tabelas do acervo e das conversas não dão nada ao PUBLIC; o
-- REVOKE garante que continue assim mesmo se alguém tiver dado.
DO $$
DECLARE
    esquema text;
BEGIN
    FOR esquema IN
        SELECT nspname FROM pg_namespace
        WHERE nspname <> 'agenda'
          AND nspname <> 'information_schema'
          AND nspname NOT LIKE 'pg\_%'
    LOOP
        EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM PUBLIC, mcp_agenda', esquema);
        EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM PUBLIC, mcp_agenda', esquema);
        EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM PUBLIC, mcp_agenda', esquema);
    END LOOP;
END
$$;
