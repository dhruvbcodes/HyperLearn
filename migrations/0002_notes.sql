CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE vaults (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, name)
);

-- Content-addressed per user: identical notes are stored and embedded once.
CREATE TABLE note_blobs (
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, hash)
);

-- No ANN index on purpose: exact scan is fast at personal-vault scale and keeps recall at 1.0.
CREATE TABLE chunks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL,
    blob_hash text NOT NULL,
    ordinal int NOT NULL,
    heading text NOT NULL DEFAULT '',
    content text NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(heading, '') || ' ' || content)
    ) STORED,
    embedding vector(256) NOT NULL,
    FOREIGN KEY (user_id, blob_hash) REFERENCES note_blobs (user_id, hash) ON DELETE CASCADE
);
CREATE INDEX chunks_tsv_idx ON chunks USING gin (tsv);
CREATE INDEX chunks_blob_idx ON chunks (user_id, blob_hash);

CREATE TABLE notes (
    vault_id bigint NOT NULL REFERENCES vaults (id) ON DELETE CASCADE,
    user_id bigint NOT NULL,
    path text NOT NULL,
    hash text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (vault_id, path),
    FOREIGN KEY (user_id, hash) REFERENCES note_blobs (user_id, hash)
);
CREATE INDEX notes_user_hash_idx ON notes (user_id, hash);
