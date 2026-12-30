"""The user's own model API key: save, show which one, remove. Browser login only.

The body is read by hand: a validation error from the framework would echo the input, and
the input is a secret.
"""

import json
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from tutor.api.auth import CookieUser
from tutor.api.limits import enforce
from tutor.llm.keys import OwnKeys, StoredKey
from tutor.llm.providers import PROVIDERS, Provider, ProviderError, check_key
from tutor.workflow.errors import (
    InvalidKeyRequest,
    KeysUnavailable,
    OwnKeyProviderDown,
    OwnKeyQuota,
    OwnKeyRefused,
)

router = APIRouter()

SAVES_PER_MINUTE = 5
MIN_KEY_CHARS = 20  # so the stored last four say almost nothing
MAX_KEY_CHARS = 400
CHECK_FAILED = {
    "refused": (OwnKeyRefused, "The provider refused this key"),
    "quota": (
        OwnKeyQuota,
        "The provider's quota or rate limit is reached, so the key was not saved.",
    ),
    "unavailable": (OwnKeyProviderDown, "Could not reach the provider. Nothing was saved."),
}


def own_keys(request: Request) -> OwnKeys:
    keys = request.app.state.keys
    if keys is None or keys.cipher is None:
        raise KeysUnavailable
    return keys


Keys = Annotated[OwnKeys, Depends(own_keys)]


def parse(raw: bytes) -> tuple[Provider, str]:
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise InvalidKeyRequest from None
    if not isinstance(body, dict) or set(body) != {"provider", "key"}:
        raise InvalidKeyRequest
    name, api_key = body["provider"], body["key"]
    if not isinstance(name, str) or name not in PROVIDERS:
        raise InvalidKeyRequest("Choose one of the listed providers")
    if not isinstance(api_key, str):
        raise InvalidKeyRequest
    api_key = api_key.strip()
    printable = all("!" <= c <= "~" for c in api_key)  # ASCII, no spaces or control bytes
    if not (MIN_KEY_CHARS <= len(api_key) <= MAX_KEY_CHARS and printable):
        raise InvalidKeyRequest("That does not look like an API key")
    return PROVIDERS[name], api_key


def shown(stored: StoredKey) -> dict:
    return {
        "provider": stored.provider,
        "last4": stored.last4,
        "created_at": stored.created_at.isoformat(),
    }


@router.put("/llm-key")
async def save_key(request: Request, user: CookieUser, keys: Keys) -> dict:
    await enforce(request, user.id, "llm-key", SAVES_PER_MINUTE)
    provider, api_key = parse(await request.body())
    try:
        await check_key(provider, api_key)  # no database connection is held meanwhile
    except ProviderError as exc:
        error, message = CHECK_FAILED[exc.kind]
        raise error(message) from None
    sealed = keys.cipher.seal(user.id, provider.id, api_key)
    return shown(await keys.repo.save(user.id, provider.id, sealed, api_key[-4:]))


@router.get("/llm-key")
async def show_key(user: CookieUser, keys: Keys) -> dict:
    stored = await keys.repo.info(user.id)
    return {
        "key": shown(stored) if stored else None,
        "providers": [{"id": p.id, "label": p.label, "model": p.model} for p in PROVIDERS.values()],
    }


@router.delete("/llm-key", status_code=204)
async def remove_key(user: CookieUser, keys: Keys) -> Response:
    await keys.repo.delete(user.id)
    return Response(status_code=204)
