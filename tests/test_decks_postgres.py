"""Decks from notes, end to end against real Postgres: API, sessions, limits and isolation."""

# ruff: noqa: F811 (imported fixtures are used by name)

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest

from deck_fakes import ANSWER, DeckLLM, notes_in, questions_from
from test_notes_postgres import (  # noqa: F401 (fixtures)
    BASE_URL,
    alice,
    bob,
    client,
    count,
    db_url,
    sync,
)
from tutor.llm.budget import LlmBudget

pytestmark = pytest.mark.skipif(BASE_URL is None, reason="TEST_DATABASE_URL not set")

NOTES = {
    "bio/plants.md": "# Photosynthesis\nPhotosynthesis turns light into chemical energy inside "
    "the chloroplast of a plant cell, using water and carbon dioxide.\n",
    "bio/cells/organs.md": "# Mitochondria\nMitochondria release energy from glucose through "
    "cellular respiration, which happens in every living cell. The energy is stored as ATP, "
    "the molecule that cells spend whenever they build, move or repair anything.\n",
    "history/rome.md": "# Rome\nThe Roman Republic was governed by two consuls who were elected "
    "every year and could veto each other's decisions.\n",
    "history/greece.md": "# Athens\nAthenian democracy let citizens vote directly on laws in the "
    "assembly, which met about forty times a year.\n",
    "tiny/short.md": "# T\nToo short to ask about.\n",
}


@pytest.fixture
def vault(tmp_path):
    folder = tmp_path / "vault"
    for path, text in NOTES.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return folder


@pytest.fixture
def llm(client):
    model = DeckLLM()
    client.app.state.llm_factory = lambda: model
    client.app.state.settings.generate_per_minute = 100
    return model


@pytest.fixture
def synced(alice, vault, llm):
    sync(alice, vault)
    return alice


def make(who, **body):
    return who.post("/decks", json=body or {"folder": "bio"})


def made(who, **body):
    response = make(who, **body)
    assert response.status_code == 201, response.text
    return response.json()


def event(session, kind, **extra):
    q = session["question"]
    return {
        "event_id": str(uuid4()),
        "type": kind,
        "question_id": q["id"],
        "question_version": q["version"],
        **extra,
    }


def start(who, skill):
    response = who.post("/sessions", json={"skill": skill})
    assert response.status_code == 201, response.text
    return response.json()


def send(who, session, body):
    return who.post(f"/sessions/{session['id']}/events", json=body)


def calls_spent(db_url):
    with psycopg.connect(db_url) as conn:
        return conn.execute(
            "SELECT coalesce(sum(count), 0) FROM rate_limits WHERE bucket LIKE 'llm%'"
        ).fetchone()[0]


def test_folder_deck_uses_only_that_folder_and_lists_it(synced, llm):
    body = made(synced, folder="bio")
    assert body["label"] == "bio" and body["added"] == 2 and body["skipped"] == 0
    assert body["id"].startswith("deck-") and len(body["id"]) == 37
    prompt = llm.calls[0][1]
    assert "chloroplast" in prompt and "Mitochondria" in prompt and "consuls" not in prompt
    assert synced.get("/decks").json() == [
        {"id": body["id"], "label": "bio", "questions": 2, "stale": 0}
    ]


def test_topic_deck_and_whole_vault_labels(synced, llm):
    assert made(synced, topic="  Roman consuls ", vault="demo")["label"] == "Roman consuls"
    assert "consuls" in llm.calls[0][1] and "Roman consuls" in llm.calls[0][1]
    assert made(synced, folder="bio/cells")["label"] == "cells"
    assert made(synced, folder="", vault="demo")["label"] == "demo"
    assert len(notes_in(llm.calls[2][1])) == 5


def test_folders_are_listed_with_counts(synced, bob):
    assert synced.get("/vaults/demo/folders").json() == [
        {"folder": "", "notes": 5},
        {"folder": "bio", "notes": 2},
        {"folder": "bio/cells", "notes": 1},
        {"folder": "history", "notes": 2},
        {"folder": "tiny", "notes": 1},
    ]
    assert bob.get("/vaults/demo/folders").status_code == 404


def test_add_more_uses_the_saved_source_and_skips_repeats(synced, llm):
    deck = made(synced, folder="history")
    more = made(synced, deck_id=deck["id"])
    assert more == {"id": deck["id"], "label": "history", "added": 2, "skipped": 0}
    assert "consuls" in llm.calls[1][1] and "chloroplast" not in llm.calls[1][1]
    assert "Explain idea number 0" in llm.calls[1][1]  # told what was already asked
    llm.script = lambda prompt: questions_from(prompt, 5)  # 0..3 exist already
    assert made(synced, deck_id=deck["id"])["added"] == 1
    assert synced.get("/decks").json()[0]["questions"] == 5


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"folder": "bio", "topic": "cells"},
        {"vault": "demo"},
        {"topic": "   "},
        {"topic": "x" * 201},
        {"topic": "a\x00b"},
        {"folder": "../etc"},
        {"folder": ".hidden"},
        {"deck_id": "deck-1", "folder": "bio"},
        {"folder": "bio", "extra": 1},
        {"folder": "bio", "vault": "bad;name"},
    ],
)
def test_invalid_input_never_reaches_the_model(synced, llm, db_url, body):
    assert synced.post("/decks", json=body).status_code == 422
    assert llm.calls == [] and calls_spent(db_url) == 0


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"folder": "tiny"}, 422),
        ({"folder": "nowhere"}, 422),
        ({"folder": "bio", "vault": "nope"}, 404),
        ({"deck_id": "deck-unknown"}, 404),
    ],
)
def test_too_little_or_missing_source_spends_nothing(synced, llm, db_url, body, status):
    response = synced.post("/decks", json=body)
    assert response.status_code == status, response.text
    assert llm.calls == [] and calls_spent(db_url) == 0


def test_without_a_model_nothing_is_made(synced):
    synced.app.state.llm_factory = lambda: None
    assert make(synced).status_code == 503
    assert synced.get("/decks").json() == []


def test_unusable_model_output_is_a_502_and_stores_no_deck(synced, llm, db_url):
    llm.script = lambda prompt: []
    response = make(synced)
    assert response.status_code == 502
    assert response.json() == {"detail": "Could not make good questions. Try again."}
    assert count(db_url, "decks") == 0


def test_a_failing_model_leaks_nothing(synced):
    class Broken:
        async def structured(self, *args):
            raise RuntimeError("secret note text")

    synced.app.state.llm_factory = Broken
    response = make(synced)
    assert response.status_code == 502 and "secret" not in response.text


def test_generation_is_rate_limited_and_budgeted(synced, llm, db_url):
    synced.app.state.settings.generate_per_minute = 2
    assert [make(synced).status_code for _ in range(3)] == [201, 201, 429]
    assert calls_spent(db_url) == 4  # two shared calls, each counted for the user and globally


def test_per_user_daily_cap(synced, llm):
    app = synced.app
    app.state.llm_budget = LlmBudget(app.state.repo, 90, user_daily_calls=1)
    assert make(synced).status_code == 201
    response = make(synced)
    assert response.status_code == 503 and "your" in response.json()["detail"]
    assert len(llm.calls) == 1


def test_full_session_flow_on_a_generated_question(synced, llm):
    deck = made(synced, folder="bio")
    session = start(synced, deck["id"])
    question = session["question"]
    assert question["id"].startswith("gen-") and question["topic"] == "my-notes"
    assert question["grader_type"] == "rubric" and len(question["criteria"]) == 2
    assert question["source_note"] in ("bio/plants.md", "bio/cells/organs.md")
    assert session["source_changed"] is False

    hint = event(session, "hint")
    first = send(synced, session, hint).json()
    assert (first["hint_level"], first["hints_total"]) == (1, 2)
    assert send(synced, session, hint).json()["session"]["hints_used"] == 1  # replay

    answer = event(session, "answer", answer=ANSWER)
    done = send(synced, session, answer)
    assert done.status_code == 200, done.text
    assert done.json()["correct"] is True and done.json()["session"]["next_action"] == "done"
    assert send(synced, session, answer).json() == done.json()
    assert len(llm.calls) == 2  # one generation, one grading
    assert send(synced, session, event(session, "hint")).status_code == 409

    [review] = [r for r in synced.get("/reviews/today").json()] or [None]
    assert review is None  # hinted and correct: due in two days
    row = next(r for r in synced.get("/progress").json()["skills"] if r["skill"] == deck["id"])
    assert (row["label"], row["topic_label"]) == ("bio", "From your notes")
    assert row["attempts"] == 1 and row["due_at"] is not None
    export = synced.get("/reviews/export.md").text
    assert "## bio" in export and "Attempts: 1 (1 correct, 1 with hints)" in export
    # The next question is the one not tried yet.
    assert start(synced, deck["id"])["question"]["id"] != question["id"]


def test_the_quote_and_reference_answer_never_leave_the_server(synced, llm, db_url):
    deck = made(synced, folder="history")
    session = start(synced, deck["id"])
    bodies = [json.dumps(session)]
    for body in (event(session, "hint"), event(session, "answer", answer=ANSWER)):
        bodies.append(send(synced, session, body).text)
    for url in (f"/sessions/{session['id']}", "/decks", "/progress", "/reviews/export.md"):
        bodies.append(synced.get(url).text)
    everything = "".join(bodies)
    assert "SECRET-REFERENCE" not in everything and "source_quote" not in everything
    assert "reference_answer" not in everything
    assert "were elected" not in everything and "vote directly" not in everything


def test_suggested_covers_decks(synced, llm):
    deck = made(synced, folder="bio")
    session = start(synced, deck["id"])
    send(synced, session, event(session, "answer", answer=ANSWER))
    with psycopg.connect(synced.app.state.settings.database_url, autocommit=True) as conn:
        conn.execute("UPDATE reviews SET due_at = now() - interval '1 day'")
    assert synced.post("/sessions", json={}).json()["question"]["skill"] == deck["id"]


def test_changed_notes_make_questions_stale_and_pick_them_last(synced, llm, vault):
    llm.script = lambda prompt: [
        q.model_copy(update={"prompt": f"About: {body[:40]}"})
        for q, (_, body) in zip(questions_from(prompt, 2), notes_in(prompt), strict=True)
    ]
    deck = made(synced, folder="history")
    open_session = start(synced, deck["id"])
    changed = open_session["question"]["source_note"]
    (vault / changed).write_text("# New\nThis note was rewritten completely.\n")
    sync(synced, vault)
    assert synced.get("/decks").json()[0]["stale"] == 1
    again = synced.get(f"/sessions/{open_session['id']}").json()
    assert again["source_changed"] is True
    for _ in range(3):
        session = start(synced, deck["id"])
        assert session["question"]["source_note"] != changed and not session["source_changed"]
        send(synced, session, event(session, "answer", answer=ANSWER))
    for path in NOTES:
        if path.startswith("history/"):
            (vault / path).unlink()
    sync(synced, vault)
    assert start(synced, deck["id"])["source_changed"] is True  # stale stays usable


def test_delete_removes_the_review_and_ends_its_sessions(synced, llm, db_url):
    deck = made(synced, folder="bio")
    session = start(synced, deck["id"])
    send(synced, session, event(session, "answer", answer=ANSWER))
    pending = start(synced, deck["id"])
    assert synced.request("DELETE", f"/decks/{deck['id']}").status_code == 204
    assert count(db_url, "deck_questions") == 0 and count(db_url, "reviews") == 0
    assert count(db_url, "attempts") == 1
    for response in (
        synced.get(f"/sessions/{pending['id']}"),
        send(synced, pending, event(pending, "hint")),
        send(synced, pending, event(pending, "answer", answer=ANSWER)),
        synced.get(f"/sessions/{session['id']}"),
        synced.get(f"/sessions/{pending['id']}/tables"),
        synced.post("/explain", json={"session_id": pending["id"]}),
    ):
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "Session not found"}
    assert synced.post("/sessions", json={"skill": deck["id"]}).status_code == 404
    assert synced.post("/sessions", json={}).status_code == 201
    assert all(r["skill"] != deck["id"] for r in synced.get("/progress").json()["skills"])


def test_another_user_sees_what_they_would_for_an_unknown_id(synced, bob, llm):
    deck = made(synced, folder="bio")
    session = start(synced, deck["id"])
    ghost = f"deck-{uuid4().hex}"

    def same(a, b):
        assert (a.status_code, a.json()) == (b.status_code, b.json())
        assert a.status_code == 404

    same(make(bob, deck_id=deck["id"]), make(bob, deck_id=ghost))
    same(
        bob.post("/sessions", json={"skill": deck["id"]}),
        bob.post("/sessions", json={"skill": ghost}),
    )
    same(bob.request("DELETE", f"/decks/{deck['id']}"), bob.request("DELETE", f"/decks/{ghost}"))
    unknown = f"/sessions/{uuid4()}"
    same(bob.get(f"/sessions/{session['id']}"), bob.get(unknown))
    same(
        send(bob, session, event(session, "hint")),
        bob.post(f"{unknown}/events", json={**event(session, "hint")}),
    )
    service = synced.app.state.service
    found = synced._client.portal.call(service.decks.find, 2, session["question"]["id"])
    assert found is None
    assert bob.get("/decks").json() == []
    assert len(synced.get("/decks").json()) == 1
    assert "bio" not in bob.get("/reviews/export.md").text


def test_generated_questions_are_invisible_to_mcp_demo_and_the_catalog(synced, llm):
    made(synced, folder="bio")
    catalog = synced.app.state.service.catalog
    assert not any(q.id.startswith("gen-") or q.topic == "my-notes" for q in catalog.all())
    synced.app.state.settings.demo_key = None
    response = synced._client.post(
        "/mcp",
        headers=synced._headers | {"Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "find_questions", "arguments": {"topic": "my-notes", "limit": 20}},
        },
    )
    assert response.status_code == 200, response.text
    assert "gen-" not in response.text and "Explain idea" not in response.text
    assert "gen-" not in synced.get("/demo/questions").text


def test_no_database_connection_is_held_while_the_model_runs(synced, llm, db_url):
    """With a one-connection pool, a held connection would stall the query made mid-call."""
    repo = synced.app.state.repo

    class Peeking(DeckLLM):
        async def structured(self, system, user, schema):
            async with repo._pool.connection(timeout=2) as conn:
                await conn.execute("SELECT 1")
            assert repo._pool.get_stats()["pool_available"] >= 1
            return await super().structured(system, user, schema)

    model = Peeking()
    synced.app.state.llm_factory = lambda: model
    synced._client.portal.call(repo._pool.resize, 0, 1)
    try:
        deck = made(synced, folder="bio")
        session = start(synced, deck["id"])
        answer = event(session, "answer", answer=ANSWER)
        assert send(synced, session, answer).status_code == 200
        assert synced.post("/explain", json={"query": "cells"}).status_code == 200
    finally:
        synced._client.portal.call(repo._pool.resize, 0, 8)


def parallel(who, bodies):
    with ThreadPoolExecutor(len(bodies)) as pool:
        return list(pool.map(lambda body: make(who, **body), bodies))


def test_deck_limit_is_exact_under_concurrency(synced, llm, db_url, monkeypatch):
    monkeypatch.setattr("tutor.decks.repository.MAX_DECKS", 2)
    codes = sorted(r.status_code for r in parallel(synced, [{"folder": "bio"}] * 6))
    assert codes == [201, 201, 409, 409, 409, 409]
    assert count(db_url, "decks") == 2
    spent = calls_spent(db_url)
    assert make(synced).status_code == 409 and calls_spent(db_url) == spent  # refused up front


def test_question_limit_is_exact_under_concurrency(synced, llm, db_url, monkeypatch):
    monkeypatch.setattr("tutor.decks.repository.MAX_QUESTIONS", 5)
    responses = parallel(synced, [{"folder": "bio"}] * 6)
    assert count(db_url, "deck_questions") == 5
    assert sum(r.json()["added"] for r in responses if r.status_code == 201) == 5
    assert {r.status_code for r in responses} <= {201, 409}
    response = make(synced)
    assert response.status_code == 409 and "question" in response.json()["detail"]


def test_user_cap_is_exact_under_concurrency(synced, llm, db_url):
    app = synced.app
    app.state.llm_budget = LlmBudget(app.state.repo, 90, user_daily_calls=3)
    codes = sorted(r.status_code for r in parallel(synced, [{"folder": "bio"}] * 8))
    assert codes == [201, 201, 201, 503, 503, 503, 503, 503]
    assert len(llm.calls) == 3
