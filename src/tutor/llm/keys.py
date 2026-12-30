"""A user's own API key: sealed at rest, opened only for the request that needs it."""

import os
from dataclasses import dataclass
from datetime import datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel

from tutor.llm.providers import PROVIDERS, ChatLLM, ProviderError, build_llm
from tutor.storage.postgres import PostgresRepository
from tutor.workflow.errors import (
    OwnKeyProviderDown,
    OwnKeyQuota,
    OwnKeyRefused,
    OwnKeyUnreadable,
)

NONCE_BYTES = 12
OWN_ERRORS = {"refused": OwnKeyRefused, "quota": OwnKeyQuota, "unavailable": OwnKeyProviderDown}


def bound_to(user_id: int, provider: str) -> bytes:
    """Authenticated but not secret: a row copied to another user or provider will not open."""
    return f"llm-key:{user_id}:{provider}".encode()


class KeyCipher:
    """AES-256-GCM. Stored form: a fresh random nonce, then the ciphertext and tag."""

    def __init__(self, master_key: bytes) -> None:
        self._aead = AESGCM(master_key)

    def seal(self, user_id: int, provider: str, api_key: str) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, api_key.encode(), bound_to(user_id, provider))
        return nonce + sealed

    def open(self, user_id: int, provider: str, blob: bytes) -> str:
        try:
            nonce, sealed = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
            return self._aead.decrypt(nonce, sealed, bound_to(user_id, provider)).decode()
        except (InvalidTag, ValueError):
            raise OwnKeyUnreadable from None


@dataclass(frozen=True)
class StoredKey:
    provider: str
    last4: str
    created_at: datetime


class KeyRepository:
    """One row per user. Every query names user_id."""

    def __init__(self, repo: PostgresRepository) -> None:
        self._repo = repo

    async def info(self, user_id: int) -> StoredKey | None:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT provider, last4, created_at FROM llm_keys WHERE user_id = %s", (user_id,)
            )
            row = await cur.fetchone()
        return StoredKey(**row) if row else None

    async def sealed(self, user_id: int) -> tuple[str, bytes] | None:
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "SELECT provider, ciphertext FROM llm_keys WHERE user_id = %s", (user_id,)
            )
            row = await cur.fetchone()
        return (row["provider"], bytes(row["ciphertext"])) if row else None

    async def save(self, user_id: int, provider: str, sealed: bytes, last4: str) -> StoredKey:
        """One statement, so concurrent saves leave exactly one whole row."""
        async with self._repo.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO llm_keys (user_id, provider, ciphertext, last4) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (user_id) DO UPDATE SET "
                "provider = excluded.provider, ciphertext = excluded.ciphertext, "
                "last4 = excluded.last4, created_at = now() "
                "RETURNING provider, last4, created_at",
                (user_id, provider, sealed, last4),
            )
            row = await cur.fetchone()
        return StoredKey(**row)

    async def delete(self, user_id: int) -> None:
        async with self._repo.connection() as conn:
            await conn.execute("DELETE FROM llm_keys WHERE user_id = %s", (user_id,))


class OwnKeyLLM:
    """The user's own model. Its failures say that it is theirs that failed."""

    def __init__(self, llm: ChatLLM) -> None:
        self._llm = llm

    async def structured[T: BaseModel](self, system: str, user: str, schema: type[T]) -> T:
        try:
            return await self._llm.structured(system, user, schema)
        except ProviderError as exc:
            raise OWN_ERRORS[exc.kind] from None


class OwnKeys:
    """`cipher` is None when the server has no encryption key: the feature is then off."""

    def __init__(self, repo: KeyRepository, cipher: KeyCipher | None, timeout_s: float) -> None:
        self.repo = repo
        self.cipher = cipher
        self._timeout_s = timeout_s

    async def llm_for(self, user_id: int) -> OwnKeyLLM | None:
        """None only if the user saved no key. A saved key that cannot be used is an error,
        never a reason to send their notes to the shared model instead."""
        row = await self.repo.sealed(user_id)
        if row is None:
            return None
        name, sealed = row
        if self.cipher is None or name not in PROVIDERS:
            raise OwnKeyUnreadable
        api_key = self.cipher.open(user_id, name, sealed)
        return OwnKeyLLM(build_llm(PROVIDERS[name], api_key, self._timeout_s))
