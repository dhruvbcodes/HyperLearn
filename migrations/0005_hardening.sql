-- Shared rate limits, storage quotas, token expiry and revocable browser sessions.

-- Fixed-window counters. No foreign key: user_id 0 holds global budgets such as the LLM budget.
CREATE TABLE rate_limits (
    user_id bigint NOT NULL,
    bucket text NOT NULL,
    window_start timestamptz NOT NULL,
    count int NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, bucket, window_start)
);

ALTER TABLE note_blobs ADD COLUMN bytes int NOT NULL DEFAULT 0;
UPDATE note_blobs b SET bytes = coalesce(
    (SELECT sum(octet_length(c.content)) FROM chunks c
     WHERE c.user_id = b.user_id AND c.blob_hash = b.hash), 0);

ALTER TABLE api_tokens
    ADD COLUMN expires_at timestamptz NOT NULL DEFAULT now() + interval '90 days';

-- Bumped by "log out everywhere"; a cookie carrying an older number is rejected.
ALTER TABLE users ADD COLUMN session_version int NOT NULL DEFAULT 1;
