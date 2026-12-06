-- Step 2: signed-in users and their saved conversations. Safe to re-run.
-- Guests are never stored; only people who sign in with Google get rows here.

CREATE TABLE IF NOT EXISTS app.users (
    id            bigserial PRIMARY KEY,
    email         text NOT NULL UNIQUE,
    name          text,
    settings      jsonb NOT NULL DEFAULT '{}'::jsonb,   -- e.g. {"auto_summary": true}
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_seen_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.conversations (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          bigint NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    title            text NOT NULL DEFAULT 'New chat',
    closed           boolean NOT NULL DEFAULT false,      -- free chats close after 10 questions
    summary          text,                                -- written when the chat closed
    carried_summary  text,                                -- summary brought in from the previous chat
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversations_user_recent ON app.conversations (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS app.messages (
    id               bigserial PRIMARY KEY,
    conversation_id  uuid NOT NULL REFERENCES app.conversations(id) ON DELETE CASCADE,
    role             text NOT NULL CHECK (role IN ('user', 'assistant')),
    kind             text NOT NULL DEFAULT 'answer',      -- answer | chat | report | summary | notice
    content          text NOT NULL,
    details          jsonb,                               -- SQL, result, model (never an API key)
    created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON app.messages (conversation_id, id);
