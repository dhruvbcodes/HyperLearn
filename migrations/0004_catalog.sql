-- Questions refreshed ahead of time by `tutor-import`. The app only reads this table.
CREATE TABLE catalog_questions (
    id text PRIMARY KEY,
    provider text NOT NULL,
    provider_id text NOT NULL,
    version int NOT NULL CHECK (version >= 1),
    content_hash text NOT NULL,
    topic text NOT NULL,
    skill text NOT NULL,
    difficulty text NOT NULL,
    prompt text NOT NULL,
    grader_type text NOT NULL CHECK (grader_type IN ('sql', 'rubric')),
    payload jsonb NOT NULL,
    source_url text,
    license text,
    imported_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_id),
    CHECK (id = provider || ':' || provider_id)
);
CREATE INDEX catalog_questions_topic_idx ON catalog_questions (topic, skill);
