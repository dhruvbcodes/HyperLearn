"""Stage latency lines carry the request id and never any content."""

import asyncio
import logging
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.api.auth import hash_token
from tutor.config import Settings
from tutor.timing import stage


def stage_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "tutor.timing"]


def test_a_failed_stage_is_logged_without_the_error_text(caplog):
    caplog.set_level(logging.INFO, "tutor.timing")
    with pytest.raises(ValueError), stage("llm"):
        raise ValueError("secret prompt")
    (line,) = stage_lines(caplog)
    assert line.startswith("request_id=- stage=llm duration_ms=")
    assert line.endswith("ok=false")
    assert "secret" not in line


def test_a_graded_answer_logs_its_stage_with_the_request_id(caplog):
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], secret_key="test-secret")  # noqa: S106
    with TestClient(create_app(settings)) as client:
        repo = client.app.state.repo
        user_id = asyncio.run(repo.upsert_github_user(1, "alice"))
        asyncio.run(repo.create_api_token(user_id, "t", hash_token("hl_t")))
        auth = {"Authorization": "Bearer hl_t"}
        session = client.post("/sessions", json={"skill": "ties"}, headers=auth).json()
        caplog.set_level(logging.INFO, "tutor.timing")
        response = client.post(
            f"/sessions/{session['id']}/events",
            json={
                "event_id": str(uuid4()),
                "type": "answer",
                "question_id": session["question"]["id"],
                "question_version": session["question"]["version"],
                "answer": "SELECT 'my-private-answer'",
            },
            headers=auth,
        )
    assert response.status_code == 200
    (line,) = stage_lines(caplog)
    assert f"request_id={response.headers['x-request-id']} stage=grade_sql " in line
    assert line.endswith("ok=true")
    assert "my-private-answer" not in caplog.text
