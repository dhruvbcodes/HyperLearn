-- A user's own model API key, encrypted by the application (AES-256-GCM, nonce first).
CREATE TABLE llm_keys (
    user_id bigint PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    provider text NOT NULL,
    ciphertext bytea NOT NULL,
    last4 text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
