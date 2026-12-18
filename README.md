# HyperLearn

An adaptive tutor that serves practice questions and revisits mistakes. First track: SQL window
functions. Milestone 1 is in progress; see
[the plan](docs/superpowers/plans/2026-12-03-milestone-1.md).

## Run

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run uvicorn --factory tutor.api.app:create_app --reload
```

Open http://127.0.0.1:8000. There is no authentication yet, so keep it on localhost.

## Check

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
```
