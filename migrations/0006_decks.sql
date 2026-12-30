-- Question decks generated from a user's own notes. Never part of the shared catalog.
CREATE TABLE decks (
    id text PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    label text NOT NULL,
    -- Where the questions came from, so more can be added: a folder or a topic.
    vault text,
    folder text,
    topic text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX decks_user_idx ON decks (user_id, created_at);

CREATE TABLE deck_questions (
    id text PRIMARY KEY,
    deck_id text NOT NULL REFERENCES decks (id) ON DELETE CASCADE,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    source_path text NOT NULL,
    source_hash text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX deck_questions_deck_idx ON deck_questions (user_id, deck_id);
