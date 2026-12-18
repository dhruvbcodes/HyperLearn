"""GitHub OAuth login, API tokens, and the `current_user` dependency."""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from typing import Annotated
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse

from tutor.api.schemas import TokenInfo, TokenRequest, TokenResponse, UserResponse
from tutor.config import Settings
from tutor.storage.base import Repository
from tutor.storage.models import User
from tutor.workflow.errors import LoginFailed, LoginUnavailable, TokenNotFound, Unauthorized

GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"  # noqa: S105
GITHUB_USER = "https://api.github.com/user"
TOKEN_PREFIX = "hl_"  # noqa: S105
DEV_GITHUB_ID = 0
SESSION_VERSION_KEY = "sv"

HttpClientFactory = Callable[[], httpx.AsyncClient]


def default_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def get_repo(request: Request) -> Repository:
    return request.app.state.repo


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


Repo = Annotated[Repository, Depends(get_repo)]
Config = Annotated[Settings, Depends(get_settings)]


async def cookie_user(request: Request, repo: Repo) -> User:
    """Browser session only. Used where a leaked or ambient token must not suffice."""
    user_id = request.session.get("user_id")
    user = await repo.get_user(user_id) if isinstance(user_id, int) else None
    # A cookie from before "log out everywhere" carries an older version and is dead.
    if user is None or request.session.get(SESSION_VERSION_KEY) != user.session_version:
        raise Unauthorized
    return user


async def current_user(request: Request, repo: Repo) -> User:
    header = request.headers.get("authorization")
    if header is None:
        return await cookie_user(request, repo)
    scheme, _, token = header.partition(" ")
    user = None
    if scheme.lower() == "bearer" and token.startswith(TOKEN_PREFIX):
        user = await repo.user_for_token(hash_token(token))
    if user is None:
        raise Unauthorized  # a bad Authorization header never falls back to the cookie
    return user


CurrentUser = Annotated[User, Depends(current_user)]
CookieUser = Annotated[User, Depends(cookie_user)]

router = APIRouter()


async def login_session(request: Request, repo: Repository, user_id: int) -> None:
    user = await repo.get_user(user_id)
    if user is None:
        raise Unauthorized
    request.session.clear()  # drop any pre-login state, so a planted session cannot be reused
    request.session["user_id"] = user_id
    request.session[SESSION_VERSION_KEY] = user.session_version


@router.get("/auth/login")
async def login(request: Request, settings: Config) -> RedirectResponse:
    if not (settings.github_client_id and settings.public_url):
        raise LoginUnavailable
    state = secrets.token_urlsafe(32)
    request.session["oauth_state"] = state
    query = urlencode(
        {
            "client_id": settings.github_client_id,
            "redirect_uri": f"{settings.public_url.rstrip('/')}/auth/callback",
            "state": state,
            "scope": "",  # public profile only
        }
    )
    return RedirectResponse(f"{GITHUB_AUTHORIZE}?{query}")


async def fetch_github_profile(
    client: httpx.AsyncClient, settings: Settings, code: str
) -> tuple[int, str]:
    """Trade the code for a token and read the profile. Raises on any failure."""
    assert settings.github_client_secret is not None  # noqa: S101 (checked by caller)
    exchange = await client.post(
        GITHUB_TOKEN,
        headers={"Accept": "application/json"},
        data={
            "client_id": settings.github_client_id,
            "client_secret": settings.github_client_secret.get_secret_value(),
            "code": code,
        },
    )
    exchange.raise_for_status()
    access_token = exchange.json()["access_token"]
    profile = await client.get(
        GITHUB_USER,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
        },
    )
    profile.raise_for_status()
    data = profile.json()
    github_id, login_name = data["id"], data["login"]
    if not isinstance(github_id, int) or not isinstance(login_name, str):
        raise ValueError("unexpected profile shape")
    return github_id, login_name


@router.get("/auth/callback")
async def callback(
    request: Request,
    repo: Repo,
    settings: Config,
    code: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    expected = request.session.pop("oauth_state", None)
    if not (code and state and expected):
        raise LoginFailed
    if not hmac.compare_digest(expected.encode(), state.encode()):
        raise LoginFailed
    if settings.github_client_secret is None:
        raise LoginUnavailable
    try:
        async with request.app.state.http_client_factory() as client:
            github_id, login_name = await fetch_github_profile(client, settings, code)
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        raise LoginFailed from None  # never echo GitHub's response
    await login_session(request, repo, await repo.upsert_github_user(github_id, login_name))
    return RedirectResponse("/")


@router.post("/auth/logout", status_code=204)
async def logout(request: Request) -> Response:
    request.session.clear()
    return Response(status_code=204)


@router.post("/auth/logout-everywhere", status_code=204)
async def logout_everywhere(request: Request, user: CookieUser, repo: Repo) -> Response:
    """Invalidate every browser session of this user, including this one. API tokens stay."""
    await repo.bump_session_version(user.id)
    request.session.clear()
    return Response(status_code=204)


@router.get("/auth/me")
async def me(user: CurrentUser) -> UserResponse:
    return UserResponse(login=user.login)


@router.post("/tokens", status_code=201)
async def create_token(body: TokenRequest, user: CookieUser, repo: Repo) -> TokenResponse:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    await repo.create_api_token(user.id, body.name, hash_token(token))
    return TokenResponse(name=body.name, token=token)  # shown once; only the hash is stored


@router.get("/tokens")
async def list_tokens(user: CookieUser, repo: Repo) -> list[TokenInfo]:
    return [
        TokenInfo(
            id=t.id,
            name=t.name,
            created_at=t.created_at,
            last_used_at=t.last_used_at,
            expires_at=t.expires_at,
        )
        for t in await repo.list_api_tokens(user.id)
    ]


@router.delete("/tokens/{token_id}", status_code=204)
async def revoke_token(token_id: int, user: CookieUser, repo: Repo) -> Response:
    if not await repo.delete_api_token(user.id, token_id):
        raise TokenNotFound
    return Response(status_code=204)


# Local shortcut. app.py mounts it only when both dev_login and debug are on.
dev_router = APIRouter()


@dev_router.post("/auth/dev-login")
async def dev_login(request: Request, repo: Repo) -> UserResponse:
    await login_session(request, repo, await repo.upsert_github_user(DEV_GITHUB_ID, "dev"))
    return UserResponse(login="dev")
