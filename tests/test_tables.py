"""Sample tables: only the visible dataset, only for the learner's own SQL session."""

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.api.auth import hash_token
from tutor.config import Settings
from tutor.questions.tables import MAX_ROWS, sample_tables


def test_reads_tables_in_creation_order_with_nulls_and_a_row_cap():
    sql = (
        "CREATE TABLE zed (n INTEGER); CREATE TABLE ant (a TEXT, b INTEGER PRIMARY KEY);"
        "INSERT INTO ant VALUES (NULL, 1);"
        "INSERT INTO zed WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c "
        "WHERE x < 80) SELECT x FROM c;"
    )
    zed, ant = sample_tables(sql)
    assert (zed.name, ant.name) == ("zed", "ant")
    assert len(zed.rows) == MAX_ROWS
    assert ant.columns == ("a", "b")
    assert ant.rows == ((None, 1),)
    assert sample_tables(sql) is sample_tables(sql)  # cached per dataset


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


def start(client, auth, skill):
    return client.post("/sessions", json={"skill": skill}, headers=auth).json()["id"]


def test_shows_the_visible_dataset_and_never_the_hidden_one(client):
    auth = sign_up(client, 1, "alice")
    catalog = client.app.state.service.catalog
    response = client.get(f"/sessions/{start(client, auth, 'ties')}/tables", headers=auth)
    assert response.status_code == 200
    tables = response.json()["tables"]
    assert "employees" in [t["name"] for t in tables]
    employees = next(t for t in tables if t["name"] == "employees")
    assert employees["columns"] == ["id", "name", "department", "salary"]
    assert any("Asha" in row for row in employees["rows"])
    assert "Ines" in catalog.dataset_sql("hidden")  # otherwise this test proves nothing
    for secret in ("Ines", "hidden", "DENSE_RANK", "hints", "reference"):
        assert secret not in response.text


def test_only_the_owner_of_a_sql_session_gets_tables(client):
    alice, bob = sign_up(client, 1, "alice"), sign_up(client, 2, "bob")
    session_id = start(client, alice, "ties")
    assert client.get(f"/sessions/{session_id}/tables").status_code == 401
    assert client.get(f"/sessions/{session_id}/tables", headers=bob).status_code == 404
    assert client.get(f"/sessions/{uuid4()}/tables", headers=alice).status_code == 404
    rubric = start(client, alice, "rag-chunking")
    assert client.get(f"/sessions/{rubric}/tables", headers=alice).status_code == 404


def test_a_question_without_a_visible_dataset_has_no_tables(client):
    auth = sign_up(client, 1, "alice")
    session_id = start(client, auth, "ties")
    service = client.app.state.service
    question = service.catalog.get(
        client.get(f"/sessions/{session_id}", headers=auth).json()["question"]["id"]
    )
    without = question.model_copy(update={"datasets": ("hidden",)})
    service.catalog._questions[question.id] = without
    response = client.get(f"/sessions/{session_id}/tables", headers=auth)
    assert response.json() == {"tables": []}
