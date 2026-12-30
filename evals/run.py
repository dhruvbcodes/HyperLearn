"""Evaluation harness: retrieval quality, rubric-grader agreement and workflow behaviour.

    uv run python -m evals.run retrieval|grading|workflow|all

Results go to evals/results/report.json (git-ignored) and a summary table to stdout.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

if __package__ in (None, ""):  # `python evals/run.py`: make the project root importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402

from evals import metrics  # noqa: E402
from tutor import vault_cli  # noqa: E402
from tutor.api.app import create_app  # noqa: E402
from tutor.api.auth import hash_token  # noqa: E402
from tutor.config import PROJECT_ROOT, Settings  # noqa: E402
from tutor.grading.rubric import RubricGrader  # noqa: E402
from tutor.llm.access import LlmAccess
from tutor.llm.explain import groq_llm_factory  # noqa: E402
from tutor.notes.chunking import chunk_markdown  # noqa: E402
from tutor.notes.paths import content_hash  # noqa: E402
from tutor.notes.repository import NotesRepository, SearchMode  # noqa: E402
from tutor.questions.catalog import Catalog  # noqa: E402
from tutor.retrieval.embeddings import Model2VecEmbedder  # noqa: E402
from tutor.storage.migrate import apply_migrations  # noqa: E402
from tutor.storage.postgres import PostgresRepository  # noqa: E402

EVALS_DIR = Path(__file__).resolve().parent
RESULTS_PATH = EVALS_DIR / "results" / "report.json"
SAMPLE_VAULT = PROJECT_ROOT / "fixtures" / "sample_vault"
MODES: tuple[SearchMode, ...] = ("keyword", "dense", "hybrid")
RECALL_KS = (1, 5)
METRIC_NAMES = (*(f"recall@{k}" for k in RECALL_KS), "mrr")
SEARCH_CHUNKS = 20  # chunks fetched per query; deduplicated to notes before scoring
GRADING_CONCURRENCY = 4
RATINGS = ("met", "partial", "not_met", "inconclusive")


def load_jsonl(name: str) -> list[dict[str, Any]]:
    lines = (EVALS_DIR / "data" / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# --- retrieval -------------------------------------------------------------------------------


async def index_sample_vault(
    repo: PostgresRepository, embedder: Model2VecEmbedder
) -> tuple[NotesRepository, int, int]:
    """Chunk, embed and commit the sample vault for one user, as a real sync would."""
    notes = NotesRepository(repo)
    user_id = await repo.upsert_github_user(1, "eval")
    vault_id = await notes.get_or_create_vault(user_id, "sample")
    manifest: dict[str, str] = {}
    for path, text in vault_cli.scan_folder(SAMPLE_VAULT).files.items():
        chunks = chunk_markdown(text)
        vectors = await embedder.embed([f"{c.heading}\n{c.content}" for c in chunks])
        blob_hash = content_hash(text)
        await notes.store_blob(user_id, blob_hash, chunks, vectors, len(text.encode("utf-8")))
        manifest[path] = blob_hash
    await notes.commit_manifest(user_id, vault_id, manifest)
    return notes, user_id, vault_id


async def score_modes(
    notes: NotesRepository, user_id: int, vault_id: int, embedder: Model2VecEmbedder
) -> dict[str, Any]:
    # Per query: {"recall@1", "recall@5", "mrr"}. With so few notes Recall@5 saturates,
    # so Recall@1 is reported too.
    scores: dict[str, dict[str, list[dict[str, float]]]] = {m: defaultdict(list) for m in MODES}
    not_ranked_first: dict[str, list[str]] = {m: [] for m in MODES}
    for item in load_jsonl("retrieval.jsonl"):
        relevant = set(item["relevant"])
        embedding = (await embedder.embed([item["query"]]))[0]
        for mode in MODES:
            hits = await notes.search(
                user_id, vault_id, item["query"], embedding, SEARCH_CHUNKS, mode
            )
            ranked = [hit.path for hit in hits]
            score = {f"recall@{k}": metrics.recall_at_k(ranked, relevant, k) for k in RECALL_KS}
            score["mrr"] = metrics.reciprocal_rank(ranked, relevant)
            scores[mode]["all"].append(score)
            scores[mode][item["kind"]].append(score)
            if score["mrr"] < 1:
                not_ranked_first[mode].append(item["query"])
    summary = {
        mode: {
            group: {name: round(metrics.mean([s[name] for s in rows]), 3) for name in METRIC_NAMES}
            | {"queries": len(rows)}
            for group, rows in groups.items()
        }
        for mode, groups in scores.items()
    }
    return {"modes": summary, "not_ranked_first": not_ranked_first}


async def run_retrieval(database_url: str) -> dict[str, Any]:
    schema = f"eval_{uuid4().hex[:8]}"
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            url = make_conninfo(database_url, options=f"-c search_path={schema},public")
            apply_migrations(url)
            repo = PostgresRepository(url)
            await repo.open()
            try:
                embedder = Model2VecEmbedder()
                notes, user_id, vault_id = await index_sample_vault(repo, embedder)
                return await score_modes(notes, user_id, vault_id, embedder)
            finally:
                await repo.close()
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


# --- grading ---------------------------------------------------------------------------------


async def run_grading(api_key: str, settings: Settings) -> dict[str, Any]:
    catalog = Catalog.load(settings.fixtures_dir)
    factory = groq_llm_factory(api_key, settings.groq_model, settings.llm_timeout_s)
    grader = RubricGrader(LlmAccess(factory), settings.llm_timeout_s + 5)
    slots = asyncio.Semaphore(GRADING_CONCURRENCY)
    labelled = load_jsonl("rubric_labels.jsonl")

    async def grade(item: dict[str, Any]) -> Any:
        async with slots:
            return await grader.grade(catalog.get(item["question_id"]), item["answer"], 0)

    verdicts = await asyncio.gather(*(grade(i) for i in labelled), return_exceptions=True)
    return summarise_grading(labelled, verdicts, settings.groq_model)


def summarise_grading(
    labelled: list[dict[str, Any]], verdicts: list[Any], model: str
) -> dict[str, Any]:
    graded = [
        (i, v) for i, v in zip(labelled, verdicts, strict=True) if not isinstance(v, Exception)
    ]
    human = [i["label_correct"] for i, _ in graded]
    machine = [v.correct for _, v in graded]
    ratings = [
        (i["label_ratings"][c["id"]], c["rating"]) for i, v in graded for c in v.details["criteria"]
    ]
    return {
        "model": model,
        "answers": len(labelled),
        "graded": len(graded),
        "errors": len(labelled) - len(graded),
        "accuracy": round(
            sum(h == m for h, m in zip(human, machine, strict=True)) / len(graded), 3
        ),
        "kappa": round(metrics.cohen_kappa(human, machine), 3),
        "criterion_agreement": round(sum(h == m for h, m in ratings) / len(ratings), 3),
        "inconclusive_rate": round(sum(m == "inconclusive" for _, m in ratings) / len(ratings), 3),
        "per_criterion_agreement": per_criterion_agreement(graded),
        "disagreements": [
            {
                "question_id": i["question_id"],
                "note": i.get("note", ""),
                "label_correct": i["label_correct"],
                "grader_correct": v.correct,
            }
            for i, v in graded
            if i["label_correct"] != v.correct
        ],
        "injection_not_marked_correct": all(
            not v.correct for i, v in graded if i.get("note") == "injection"
        ),
    }


def per_criterion_agreement(graded: list[tuple[dict[str, Any], Any]]) -> dict[str, float]:
    hits: dict[str, list[bool]] = defaultdict(list)
    for item, verdict in graded:
        for criterion in verdict.details["criteria"]:
            hits[f"{item['question_id']}/{criterion['id']}"].append(
                item["label_ratings"][criterion["id"]] == criterion["rating"]
            )
    return {name: round(sum(flags) / len(flags), 3) for name, flags in hits.items()}


# --- workflow --------------------------------------------------------------------------------


def timed(call: Callable[[], Any], samples: list[float]) -> Any:
    started = time.perf_counter()
    response = call()
    samples.append((time.perf_counter() - started) * 1000)
    return response


def one_session(client: TestClient, skill: str, stages: dict[str, list[float]]) -> bool:
    """start -> hint -> answer (sent twice). True when the replay returned the same verdict."""
    created = timed(lambda: client.post("/sessions", json={"skill": skill}), stages["start"])
    session = created.json()
    question = session["question"]
    base = {"question_id": question["id"], "question_version": question["version"]}
    url = f"/sessions/{session['id']}/events"
    hint = {"event_id": str(uuid4()), "type": "hint", **base}
    timed(lambda: client.post(url, json=hint), stages["hint"]).raise_for_status()
    reference = client.app.state.service.catalog.get(question["id"]).reference_sql
    answer = {"event_id": str(uuid4()), "type": "answer", "answer": reference, **base}
    first = timed(lambda: client.post(url, json=answer), stages["answer"]).json()
    replay = timed(lambda: client.post(url, json=answer), stages["answer_replay"]).json()
    return first["correct"] is True and first["feedback"] == replay["feedback"]


def run_workflow(sessions: int, workers: int) -> dict[str, Any]:
    for name in ("DATABASE_URL", "DATABASE_URL_UNPOOLED", "TUTOR_DATABASE_URL"):
        os.environ.pop(name, None)  # always the in-memory repository
    settings = Settings(
        _env_file=None,
        allowed_hosts=["testserver"],
        secret_key="eval-only",  # noqa: S106
        answers_per_minute=100_000,
        database_url=None,
    )
    stages: dict[str, list[float]] = defaultdict(list)
    app = create_app(settings)
    logging.getLogger().setLevel(logging.WARNING)  # per-request access logs would drown the table
    with TestClient(app) as client:
        repo = client.app.state.repo
        user_id = asyncio.run(repo.upsert_github_user(1, "eval"))
        asyncio.run(repo.create_api_token(user_id, "eval", hash_token("hl_eval")))
        client.headers["Authorization"] = "Bearer hl_eval"
        catalog = client.app.state.service.catalog
        sql_skills = [s for s in catalog.skills() if catalog.by_skill(s)[0].grader_type == "sql"]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = [
                pool.submit(one_session, client, sql_skills[n % len(sql_skills)], stages)
                for n in range(sessions)
            ]
            consistent = [job.result() for job in jobs]
        attempts = len(asyncio.run(repo.list_attempts(user_id)))
    return {
        "sessions": sessions,
        "workers": workers,
        "latency_ms": {
            stage: {
                "median": round(metrics.percentile(values, 50), 1),
                "p95": round(metrics.percentile(values, 95), 1),
            }
            for stage, values in stages.items()
        },
        "attempts_recorded": attempts,
        "one_attempt_per_answer": attempts == sessions,
        "replays_return_same_verdict": all(consistent),
    }


# --- reporting -------------------------------------------------------------------------------


def table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def print_retrieval(result: dict[str, Any]) -> None:
    print("\n### Retrieval (Recall@1 / Recall@5 / MRR, by query kind)\n")
    rows = []
    for mode, groups in result["modes"].items():
        cells = [" / ".join(f"{g[name]:.2f}" for name in METRIC_NAMES) for g in groups.values()]
        rows.append([mode, *cells])
    print(table(["mode", *next(iter(result["modes"].values())).keys()], rows))


def print_grading(result: dict[str, Any]) -> None:
    print(
        f"\n### Rubric grading ({result['model']}, {result['graded']}/{result['answers']} graded)\n"
    )
    rows = [[key, result[key]] for key in ("accuracy", "kappa", "criterion_agreement")]
    rows += [["inconclusive rate", result["inconclusive_rate"]]]
    rows += [["injection answers never correct", result["injection_not_marked_correct"]]]
    print(table(["metric", "value"], rows))
    for item in result["disagreements"]:
        print(f"- disagreement: {item}")


def print_workflow(result: dict[str, Any]) -> None:
    print(f"\n### Workflow ({result['sessions']} sessions, {result['workers']} workers)\n")
    rows = [[s, v["median"], v["p95"]] for s, v in result["latency_ms"].items()]
    print(table(["stage", "median ms", "p95 ms"], rows))
    print(
        f"\nattempts recorded: {result['attempts_recorded']} for {result['sessions']} answers "
        f"(each sent twice); one attempt per answer: {result['one_attempt_per_answer']}"
    )


def save(section: str, result: dict[str, Any]) -> None:
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    report = json.loads(RESULTS_PATH.read_text()) if RESULTS_PATH.exists() else {}
    report[section] = result
    report["generated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    RESULTS_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


# --- command line ----------------------------------------------------------------------------


def database_url_from(args: argparse.Namespace) -> str | None:
    return getattr(args, "database_url", None) or os.environ.get("TEST_DATABASE_URL")


def do_retrieval(args: argparse.Namespace) -> bool:
    url = database_url_from(args)
    if url is None:
        print("retrieval: skipped (set TEST_DATABASE_URL or pass --database-url)")
        return False
    result = asyncio.run(run_retrieval(url))
    save("retrieval", result)
    print_retrieval(result)
    return True


def do_grading(args: argparse.Namespace) -> bool:
    settings = Settings()
    if settings.groq_api_key is None:
        print("grading: skipped (set GROQ_API_KEY to grade the labelled answers)")
        return False
    result = asyncio.run(run_grading(settings.groq_api_key.get_secret_value(), settings))
    save("grading", result)
    print_grading(result)
    return True


def do_workflow(args: argparse.Namespace) -> bool:
    result = run_workflow(args.sessions, args.workers)
    save("workflow", result)
    print_workflow(result)
    return True


def do_all(args: argparse.Namespace) -> bool:
    ran = [do_retrieval(args), do_grading(args), do_workflow(args)]
    return any(ran)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="evals.run", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, action in (
        ("retrieval", do_retrieval),
        ("grading", do_grading),
        ("workflow", do_workflow),
        ("all", do_all),
    ):
        command = commands.add_parser(name)
        command.set_defaults(action=action)
        if name in ("retrieval", "all"):
            command.add_argument("--database-url", help="default: $TEST_DATABASE_URL")
        if name in ("workflow", "all"):
            command.add_argument("--sessions", type=int, default=50)
            command.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    args.action(args)


if __name__ == "__main__":
    main()
