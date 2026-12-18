import json

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.config import Settings

KEY = "demo-key"
KEYED = {"X-Demo-Key": KEY}


def make_client(**overrides):
    settings = Settings(
        _env_file=None,
        allowed_hosts=["testserver"],
        secret_key="s",  # noqa: S106
        **overrides,
    )
    return TestClient(create_app(settings))


@pytest.fixture
def client():
    with make_client(demo_key=KEY) as test_client:
        test_client.headers.update(KEYED)
        yield test_client


def test_demo_page_is_hidden_without_a_configured_key():
    with make_client() as unconfigured:
        assert unconfigured.get("/demo/questions", headers=KEYED).status_code == 404


@pytest.mark.parametrize("headers", [{}, {"X-Demo-Key": "wrong"}, {"X-Demo-Key": ""}])
def test_demo_page_needs_the_right_key(headers):
    with make_client(demo_key=KEY) as keyed:
        assert keyed.get("/demo/questions", headers=headers).status_code == 404


def test_demo_page_has_the_json_block_and_a_strict_csp(client):
    response = client.get("/demo/questions")
    assert response.status_code == 200
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert 'src="/static/demo.js"' in response.text
    assert "CC BY 4.0" in response.text
    block = response.text.split('id="data">')[1].split("</script>")[0]
    questions = json.loads(block)
    assert len(questions) == 4
    assert {q["skill"] for q in questions} == {"ties", "partitions", "frames", "gaps"}


def test_demo_script_is_served_and_the_page_has_no_inline_script(client):
    assert client.get("/static/demo.js").status_code == 200
    html = client.get("/demo/questions").text
    scripts = html.split("<script")[1:]
    assert all('src="' in s or 'type="application/json"' in s for s in scripts)


def test_questions_are_not_drawn_without_script(client):
    assert "<article" not in client.get("/demo/questions").text  # the browser draws them
