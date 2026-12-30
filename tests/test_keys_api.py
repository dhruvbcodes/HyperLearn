"""Own API keys end to end against real Postgres: storage, isolation, errors, and no leaks."""

# ruff: noqa: F811 (imported fixtures are used by name)

import base64
import json
import logging
from concurrent.futures import ThreadPoolExecutor

import httpx
import psycopg
import pytest
from pydantic import ValidationError

from deck_fakes import ANSWER, DeckLLM
from test_decks_postgres import event, llm, make, send, start, synced, vault  # noqa: F401
from test_notes_postgres import (  # noqa: F401 (fixtures)
    BASE_URL,
    alice,
    bob,
    client,
    count,
    db_url,
)
from tutor.config import Settings
from tutor.llm import providers
from tutor.llm.keys import KeyCipher

pytestmark = pytest.mark.skipif(BASE_URL is None, reason="TEST_DATABASE_URL not set")

SECRET = "sk-SENTINEL-do-not-leak-0123456789-wxyz"  # noqa: S105
OTHER = "sk-ant-SENTINEL-second-key-0123456789-qrst"
MASTER = base64.b64encode(b"k" * 32).decode()


class Provider:
    """A fake for all four hosts. `status` and `reply` script what it does next."""

    def __init__(self) -> None:
        self.status = 200
        self.down = False
        self.requests: list[httpx.Request] = []
        self.model = DeckLLM()

    def client(self, timeout_s: float = 5) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError(f"refused {SECRET}", request=request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": f"bad {SECRET}"}})
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json=self.completion(request))

    def completion(self, request: httpx.Request) -> dict:
        body = json.loads(request.content)
        anthropic = request.url.host == "api.anthropic.com"
        if anthropic:
            schema, prompt = body["output_config"]["format"]["schema"], body["messages"][0]
        else:
            schema, prompt = body["response_format"]["json_schema"]["schema"], body["messages"][1]
        content = self.answer(set(schema["properties"]), prompt["content"])
        if anthropic:
            return {"content": [{"type": "text", "text": content}], "stop_reason": "end_turn"}
        message = {"role": "assistant", "content": content}
        return {"choices": [{"message": message, "finish_reason": "stop"}]}

    def answer(self, fields: set[str], prompt: str) -> str:
        if "judgements" in fields:
            rating = {"rating": "met", "evidence": ANSWER, "feedback": "ok"}
            return json.dumps({"judgements": [{"criterion_id": c, **rating} for c in ("c1", "c2")]})
        if "questions" in fields:
            from deck_fakes import questions_from

            made = questions_from(prompt, 2, start=len(self.requests) * 2)
            return json.dumps({"questions": [q.model_dump() for q in made]})
        return json.dumps({"answer": "own words", "grounded": False, "cited_ids": []})


@pytest.fixture
def provider(client, monkeypatch):
    fake = Provider()
    monkeypatch.setattr(providers, "new_client", fake.client)

    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr(providers, "pause", instant)
    client.app.state.keys.cipher = KeyCipher(b"k" * 32)
    return fake


class Browser:
    """A cookie login: key routes accept nothing else."""

    def __init__(self, client, db_url, github_id: int) -> None:
        from itsdangerous import TimestampSigner

        from tutor.api.security import SESSION_COOKIE

        with psycopg.connect(db_url) as conn:
            row = conn.execute(
                "SELECT id, session_version FROM users WHERE github_id = %s", (github_id,)
            ).fetchone()
        session = base64.b64encode(json.dumps({"user_id": row[0], "sv": row[1]}).encode())
        signed = TimestampSigner("test-secret").sign(session).decode()
        self.id = row[0]
        self.client = client
        self.headers = {"cookie": f"{SESSION_COOKIE}={signed}", "sec-fetch-site": "same-origin"}

    def request(self, method: str, url: str, **kwargs):
        kwargs["headers"] = {**self.headers, **kwargs.get("headers", {})}
        return self.client.request(method, url, **kwargs)

    def put(self, key: str = SECRET, provider: str = "openai"):
        return self.request("PUT", "/llm-key", json={"provider": provider, "key": key})

    def get(self):
        return self.request("GET", "/llm-key")

    def delete(self):
        return self.request("DELETE", "/llm-key")


@pytest.fixture
def web(client, db_url, alice):
    return Browser(client, db_url, 1)


@pytest.fixture
def web_bob(client, db_url, bob):
    return Browser(client, db_url, 2)


@pytest.fixture(autouse=True)
def no_leaks(caplog):
    """Whatever a test does, neither key reaches a log record or a traceback."""
    caplog.set_level(logging.DEBUG)
    yield
    for when in ("setup", "call"):
        for record in caplog.get_records(when):
            text = record.getMessage() + str(record.exc_info) + str(record.exc_text)
            assert "SENTINEL" not in text, record.name
    assert "SENTINEL" not in caplog.text


def clean(response):
    assert "SENTINEL" not in response.text + str(response.headers)
    return response


def rows(db_url):
    with psycopg.connect(db_url) as conn:
        return conn.execute(
            "SELECT user_id, provider, ciphertext, last4 FROM llm_keys ORDER BY user_id"
        ).fetchall()


def test_save_show_replace_and_remove(web, provider, db_url):
    empty = clean(web.get()).json()
    assert empty["key"] is None
    assert [p["id"] for p in empty["providers"]] == ["groq", "openai", "gemini", "anthropic"]
    assert all(p["model"] and p["label"] for p in empty["providers"])

    saved = clean(web.put(f"  {SECRET}\n"))
    assert saved.status_code == 200, saved.text
    assert saved.json()["provider"] == "openai" and saved.json()["last4"] == "wxyz"
    assert saved.json()["created_at"]
    assert provider.requests[0].headers["authorization"] == f"Bearer {SECRET}"  # trimmed
    [(_, name, sealed, last4)] = rows(db_url)
    assert (name, last4) == ("openai", "wxyz") and SECRET.encode() not in bytes(sealed)
    assert clean(web.get()).json()["key"]["last4"] == "wxyz"

    assert clean(web.put(OTHER, "anthropic")).status_code == 200
    [(_, name, resealed, last4)] = rows(db_url)
    assert (name, last4) == ("anthropic", "qrst") and bytes(resealed) != bytes(sealed)
    assert provider.requests[-1].url.host == "api.anthropic.com"

    assert web.delete().status_code == 204
    assert rows(db_url) == [] and web.get().json()["key"] is None
    assert web.delete().status_code == 204


@pytest.mark.parametrize(
    "body",
    [
        {"provider": "openai", "key": "short"},
        {"provider": "openai", "key": SECRET + " two"},
        {"provider": "openai", "key": SECRET + "é"},
        {"provider": "openai", "key": SECRET + "\x00x"},
        {"provider": "openai", "key": SECRET * 20},
        {"provider": "openai", "key": [SECRET]},
        {"provider": SECRET, "key": SECRET},
        {"provider": [SECRET], "key": SECRET},
        {"provider": "openai", "key": SECRET, SECRET: SECRET},
        {"provider": "openai", "api_key": SECRET},
        {"provider": "openai", "key": SECRET, "base_url": "https://evil.example"},
        [SECRET],
        SECRET,
    ],
)
def test_bad_input_is_refused_without_echoing_it(web, provider, db_url, body):
    response = clean(web.request("PUT", "/llm-key", json=body))
    assert response.status_code == 422 and isinstance(response.json()["detail"], str)
    assert rows(db_url) == [] and provider.requests == []


def test_broken_json_is_refused_without_echoing_it(web, provider):
    response = clean(
        web.request(
            "PUT",
            "/llm-key",
            content=f'{{"key": "{SECRET}"',
            headers={"content-type": "application/json"},
        )
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("status", "down", "code", "words"),
    [
        (401, False, 422, "The provider refused this key"),
        (403, False, 422, "The provider refused this key"),
        (429, False, 429, "limit"),
        (500, False, 502, "reach"),
        (200, True, 502, "reach"),
    ],
)
def test_a_key_that_fails_the_check_is_not_stored(web, provider, db_url, status, down, code, words):
    provider.status, provider.down = status, down
    response = clean(web.put())
    assert response.status_code == code and words in response.json()["detail"]
    assert rows(db_url) == []


def test_saving_is_rate_limited(web, provider):
    assert [web.put().status_code for _ in range(6)] == [200] * 5 + [429]
    assert len(provider.requests) == 5


def test_only_a_browser_login_may_touch_keys(web, alice, client, provider, db_url):
    for method in ("GET", "PUT", "DELETE"):
        assert alice.request(method, "/llm-key").status_code == 401  # bearer token
        assert client.request(method, "/llm-key").status_code in (401, 403)
    body = {"provider": "openai", "key": SECRET}
    crossed = web.request("PUT", "/llm-key", json=body, headers={"sec-fetch-site": "cross-site"})
    assert crossed.status_code == 403 and rows(db_url) == []


def test_without_the_encryption_key_the_feature_is_off(web, client):
    for response in (web.get(), web.put(), web.delete()):
        assert clean(response).status_code == 503


def test_keys_are_per_user(web, web_bob, provider, db_url):
    web.put()
    assert web_bob.get().json()["key"] is None
    assert web_bob.delete().status_code == 204
    assert len(rows(db_url)) == 1
    web_bob.put(OTHER, "groq")
    web_bob.delete()
    assert web.get().json()["key"]["provider"] == "openai"


def test_deleting_the_user_deletes_the_key(web, provider, db_url):
    web.put()
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("DELETE FROM users WHERE id = %s", (web.id,))
    assert rows(db_url) == []


def test_concurrent_saves_leave_one_whole_key(web, provider, db_url):
    choices = [(SECRET, "openai"), (OTHER, "anthropic")] * 2
    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(lambda c: web.put(*c).status_code, choices))
    assert codes == [200] * 4
    [(user_id, name, sealed, last4)] = rows(db_url)
    key = web.client.app.state.keys.cipher.open(user_id, name, bytes(sealed))
    assert (key, last4) in ((SECRET, "wxyz"), (OTHER, "qrst"))
    assert (name == "openai") == (key == SECRET)


def test_own_key_serves_every_feature_without_touching_shared_budgets(
    web, web_bob, synced, provider, llm, db_url
):
    web.put()
    deck = synced.post("/decks", json={"folder": "bio"})
    assert deck.status_code == 201, deck.text
    explained = synced.post("/explain", json={"query": "what are consuls"})
    assert explained.json()["answer"].endswith("own words")
    session = start(synced, deck.json()["id"])
    graded = send(synced, session, event(session, "answer", answer=ANSWER))
    assert graded.json()["correct"] is True
    assert llm.calls == []  # the shared key saw nothing
    posts = [r for r in provider.requests if r.method == "POST"]
    assert len(posts) == 3 and {r.url.host for r in posts} == {"api.openai.com"}
    with psycopg.connect(db_url) as conn:
        query = "SELECT count(*) FROM rate_limits WHERE bucket LIKE 'llm-%%' AND bucket <> %s"
        assert conn.execute(query, ("llm-key",)).fetchone()[0] == 0


def test_own_key_works_with_no_shared_key_and_keeps_per_minute_limits(web, synced, provider):
    synced.app.state.llm_factory = lambda: None
    synced.app.state.settings.explain_per_minute = 2
    web.put()
    codes = [synced.post("/explain", json={"query": "consuls"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert make(synced).status_code == 201


def test_removing_the_key_returns_to_the_shared_one(web, synced, provider, llm):
    web.put()
    web.delete()
    assert make(synced).status_code == 201 and len(llm.calls) == 1


FAILURES = [
    (401, False, 422, "refused your key"),
    (429, False, 429, "quota"),
    (503, False, 502, "unavailable"),
    (200, True, 502, "unavailable"),
]


@pytest.mark.parametrize(("status", "down", "code", "words"), FAILURES)
def test_own_key_failures_are_named_and_never_fall_back_or_count(
    web, synced, provider, llm, db_url, status, down, code, words
):
    deck = synced.post("/decks", json={"folder": "bio"}).json()  # made with the shared key
    session = start(synced, deck["id"])
    web.put()
    llm.calls.clear()
    provider.status, provider.down = status, down

    for response in (
        synced.post("/explain", json={"query": "consuls"}),
        synced.post("/decks", json={"folder": "history"}),
    ):
        assert clean(response).status_code == code, response.text
        assert words in response.json()["detail"]
    answer = event(session, "answer", answer=ANSWER)
    for _ in range(2):  # through the graph's stored error, then the same event again
        response = clean(send(synced, session, answer))
        assert response.status_code == code, response.text
        assert words in response.json()["detail"]
    assert llm.calls == [] and count(db_url, "attempts") == 0
    assert synced.get(f"/sessions/{session['id']}").json()["next_action"] == "answer_or_hint"

    provider.status, provider.down = 200, False
    assert send(synced, session, answer).json()["correct"] is True


def tamper(db_url, sql: str):
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(sql)


def assert_key_unreadable(web, synced, provider, llm):
    llm.calls.clear()
    provider.requests.clear()
    for response in (synced.post("/explain", json={"query": "consuls"}), make(synced)):
        assert clean(response).status_code == 409, response.text
        assert "Add it again" in response.json()["detail"]
    session = start(synced, "rag-retrieval")
    response = send(synced, session, event(session, "answer", answer=ANSWER))
    assert response.status_code == 409 and "Add it again" in response.json()["detail"]
    assert llm.calls == [] and provider.requests == []


def test_a_tampered_key_is_not_used(web, synced, provider, llm, db_url):
    web.put()
    tamper(
        db_url,
        "UPDATE llm_keys SET ciphertext = set_byte(ciphertext, 20, "
        "(get_byte(ciphertext, 20) + 1) % 256)",
    )
    assert_key_unreadable(web, synced, provider, llm)


def test_a_row_copied_from_another_user_is_not_used(web, web_bob, synced, provider, llm, db_url):
    web_bob.put()
    tamper(db_url, f"UPDATE llm_keys SET user_id = {web.id}")  # noqa: S608 (test id)
    assert_key_unreadable(web, synced, provider, llm)


def test_a_key_moved_to_another_provider_is_not_used(web, synced, provider, llm, db_url):
    web.put()
    tamper(db_url, "UPDATE llm_keys SET provider = 'groq'")
    assert_key_unreadable(web, synced, provider, llm)


def test_a_changed_or_missing_master_key_never_falls_back(web, synced, provider, llm):
    web.put()
    synced.app.state.keys.cipher = KeyCipher(b"z" * 32)
    assert_key_unreadable(web, synced, provider, llm)
    synced.app.state.keys.cipher = None
    assert make(synced).status_code == 409 and llm.calls == []


@pytest.mark.parametrize("value", ["short", base64.b64encode(b"k" * 16).decode(), "!" * 44])
def test_a_wrong_encryption_key_stops_startup_without_printing_it(value):
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, key_encryption_key=value)
    assert value not in str(caught.value)


def test_encryption_key_setting(monkeypatch):
    monkeypatch.setenv("TUTOR_KEY_ENCRYPTION_KEY", MASTER)
    assert Settings(_env_file=None).key_encryption_key.get_secret_value() == MASTER
    monkeypatch.setenv("TUTOR_KEY_ENCRYPTION_KEY", "")
    assert Settings(_env_file=None).key_encryption_key is None
