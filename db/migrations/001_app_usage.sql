-- App-owned data lives in its own schema, separate from the read-only taxi data in "public".
CREATE SCHEMA IF NOT EXISTS app;

-- One row per AI call: what ran, how many tokens, estimated cost.
CREATE TABLE IF NOT EXISTS app.usage_events (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    session_id    TEXT,
    provider      TEXT NOT NULL,          -- gemini | claude | openai
    model         TEXT NOT NULL,
    job           TEXT NOT NULL,          -- sql | answer | ...
    own_key       BOOLEAN NOT NULL,       -- true = the user's key paid for it
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    est_cost_usd  NUMERIC(12, 6) NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_usage_events_created_at ON app.usage_events (created_at);

-- Daily counter of questions answered on the free demo key (all users together).
CREATE TABLE IF NOT EXISTS app.daily_free_questions (
    usage_date DATE PRIMARY KEY,
    questions  INTEGER NOT NULL DEFAULT 0 CHECK (questions >= 0)
);
