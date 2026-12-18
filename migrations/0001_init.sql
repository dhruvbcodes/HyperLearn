CREATE TABLE users (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    github_id bigint UNIQUE,
    login text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_tokens (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name text NOT NULL,
    token_hash bytea NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz
);

CREATE TABLE sessions (
    id uuid PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    skill text NOT NULL,
    question_id text NOT NULL,
    question_version int NOT NULL,
    status text NOT NULL CHECK (status IN ('awaiting_answer', 'completed')),
    hint_event_ids uuid[] NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sessions_user_created_idx ON sessions (user_id, created_at);

CREATE TABLE attempts (
    event_id uuid PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    question_id text NOT NULL,
    question_version int NOT NULL,
    skill text NOT NULL,
    correct boolean NOT NULL,
    feedback text NOT NULL,
    hints_used int NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX attempts_user_created_idx ON attempts (user_id, created_at);
CREATE INDEX attempts_user_question_idx ON attempts (user_id, question_id);

CREATE TABLE reviews (
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    skill text NOT NULL,
    interval_days int NOT NULL,
    due_at timestamptz NOT NULL,
    PRIMARY KEY (user_id, skill)
);
CREATE INDEX reviews_user_due_idx ON reviews (user_id, due_at);
