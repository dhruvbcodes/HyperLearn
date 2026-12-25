"""The progress summary: the pure function and GET /progress."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.api.auth import hash_token
from tutor.config import Settings
from tutor.progress.scheduler import Review
from tutor.progress.summary import summarize
from tutor.questions.labels import skill_label, topic_label
from tutor.storage.models import Attempt

NOW = datetime(2026, 1, 10, tzinfo=UTC)
SKILLS = {"topic-a": ["ties", "gaps"], "topic-b": ["new-one"]}


def attempt(skill, question, *, correct=True, hints=0, at=NOW):
    return Attempt(uuid4(), uuid4(), question, 1, skill, correct, "", hints, at)


def test_every_catalog_skill_has_a_row_in_order():
    rows = summarize(SKILLS, [], [], NOW)
    assert [(r.topic, r.skill) for r in rows] == [
        ("topic-a", "ties"),
        ("topic-a", "gaps"),
        ("topic-b", "new-one"),
    ]
    assert all(
        (r.attempts, r.independent, r.last_attempt_at, r.due_at, r.due) == (0, 0, None, None, False)
        for r in rows
    )


def test_counts_distinct_independent_solves_and_due_dates():
    later = NOW + timedelta(hours=1)
    attempts = [
        attempt("ties", "q1"),
        attempt("ties", "q1", at=later),  # the same question again counts once
        attempt("ties", "q2", hints=1),
        attempt("ties", "q3", correct=False),
        attempt("retired", "q9"),
    ]
    reviews = [
        Review("ties", 1, NOW),  # due exactly now
        Review("gaps", 3, NOW + timedelta(days=3)),
        Review("retired", 1, NOW - timedelta(days=1)),
    ]
    ties, gaps, _ = summarize(SKILLS, attempts, reviews, NOW)
    assert (ties.attempts, ties.independent, ties.last_attempt_at) == (4, 1, later)
    assert (ties.due, gaps.due) == (True, False)
    assert gaps.due_at == NOW + timedelta(days=3)


def test_labels_fall_back_to_the_slug():
    assert skill_label("ties") == "Ties and ranking"
    assert topic_label("sql-window-functions") == "SQL window functions"
    assert skill_label("some-new-skill") == "Some new skill"


@pytest.fixture
def client():
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], secret_key="test-secret")  # noqa: S106
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def sign_up(client, github_id, login):
    token = f"hl_{login}"
    repo = client.app.state.repo
    user_id = asyncio.run(repo.upsert_github_user(github_id, login))
    asyncio.run(repo.create_api_token(user_id, "t", hash_token(token)))
    return {"Authorization": f"Bearer {token}"}


def test_progress_needs_auth(client):
    assert client.get("/progress").status_code == 401


def test_progress_is_per_user_and_leaks_no_answers(client):
    alice, bob = sign_up(client, 1, "alice"), sign_up(client, 2, "bob")
    catalog = client.app.state.service.catalog
    session = client.post("/sessions", json={"skill": "ties"}, headers=alice).json()
    question = catalog.get(session["question"]["id"])
    client.post(
        f"/sessions/{session['id']}/events",
        json={
            "event_id": str(uuid4()),
            "type": "answer",
            "question_id": question.id,
            "question_version": question.version,
            "answer": question.reference_sql,
        },
        headers=alice,
    )

    response = client.get("/progress", headers=alice)
    rows = {r["skill"]: r for r in response.json()["skills"]}
    assert list(rows) == [s for skills in catalog.skills_by_topic().values() for s in skills]
    assert (rows["ties"]["attempts"], rows["ties"]["independent"]) == (1, 1)
    assert rows["ties"]["label"] == "Ties and ranking"
    assert rows["ties"]["topic_label"] == "SQL window functions"
    assert rows["ties"]["due_at"] and not rows["ties"]["due"]
    assert response.json()["due_count"] == 0
    assert question.id not in response.text and "SELECT" not in response.text

    theirs = client.get("/progress", headers=bob).json()
    assert all(r["attempts"] == 0 and r["due_at"] is None for r in theirs["skills"])
