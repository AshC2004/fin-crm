-- fin-crm schema: RLS is the authorization backstop.
-- The app connects as crm_app (NON-owner, so RLS applies); migrations run as crm.
-- Every request sets app.user_id / app.role via set_config(..., true) per transaction.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email         VARCHAR(320) NOT NULL UNIQUE,
    password_hash VARCHAR(128) NOT NULL,
    role          VARCHAR(16)  NOT NULL CHECK (role IN ('admin', 'agent')),
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE customers (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id   UUID NOT NULL REFERENCES users(id),
    name       VARCHAR(200) NOT NULL,
    email      VARCHAR(320) NOT NULL,
    phone      VARCHAR(32)  NOT NULL DEFAULT '',
    status     VARCHAR(16)  NOT NULL DEFAULT 'lead'
               CHECK (status IN ('lead', 'active', 'dormant', 'churned')),
    attributes JSONB        NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX idx_customers_owner ON customers(owner_id);

CREATE TABLE interactions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    author_id   UUID NOT NULL REFERENCES users(id),
    kind        VARCHAR(16) NOT NULL CHECK (kind IN ('note', 'call', 'email', 'meeting')),
    body        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_interactions_customer ON interactions(customer_id, created_at DESC);

CREATE TABLE audit_log (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id),
    action      VARCHAR(64) NOT NULL,
    customer_id UUID,
    detail      JSONB NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_audit_user ON audit_log(user_id, created_at DESC);

-- ── Row-Level Security ─────────────────────────────────────────────────────
-- Missing context ⇒ current_setting(..., true) returns NULL ⇒ zero rows. Fail closed.

ALTER TABLE customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE customers FORCE ROW LEVEL SECURITY;
CREATE POLICY customers_owner ON customers
    USING (owner_id = current_setting('app.user_id', true)::uuid
           OR current_setting('app.role', true) = 'admin')
    WITH CHECK (owner_id = current_setting('app.user_id', true)::uuid
           OR current_setting('app.role', true) = 'admin');

ALTER TABLE interactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE interactions FORCE ROW LEVEL SECURITY;
CREATE POLICY interactions_via_customer ON interactions
    USING (EXISTS (SELECT 1 FROM customers c WHERE c.id = customer_id))
    WITH CHECK (EXISTS (SELECT 1 FROM customers c WHERE c.id = customer_id)
                AND author_id = current_setting('app.user_id', true)::uuid);

ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log FORCE ROW LEVEL SECURITY;
CREATE POLICY audit_own ON audit_log
    USING (user_id = current_setting('app.user_id', true)::uuid
           OR current_setting('app.role', true) = 'admin')
    WITH CHECK (user_id = current_setting('app.user_id', true)::uuid);

-- users: readable by self/admin only; writes go through the app's signup path
-- which runs as the migration owner (RLS bypassed deliberately for bootstrap).
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
CREATE POLICY users_self ON users
    USING (id = current_setting('app.user_id', true)::uuid
           OR current_setting('app.role', true) = 'admin');

-- App role: no DDL, no BYPASSRLS, RLS enforced.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'crm_app') THEN
        CREATE ROLE crm_app LOGIN PASSWORD 'crm_app';
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO crm_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON customers, interactions, audit_log TO crm_app;
GRANT SELECT ON users TO crm_app;