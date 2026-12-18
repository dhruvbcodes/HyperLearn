import json

import pytest
from fastapi.testclient import TestClient

from tutor.api.app import create_app
from tutor.config import Settings


@pytest.fixture
def client():
    settings = Settings(_env_file=None, allowed_hosts=["testserver"], secret_key="s")  # noqa: S106
    with TestClient(create_app(settings)) as test_client:
        yield test_client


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
