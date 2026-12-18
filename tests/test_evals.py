import json
from types import SimpleNamespace

import pytest

from evals import metrics
from evals.run import EVALS_DIR, SAMPLE_VAULT, load_jsonl, summarise_grading
from tutor.grading.rubric import CREDIT, PASS_SCORE


def test_recall_at_k_counts_distinct_notes():
    ranked = ["a.md", "a.md", "b.md", "c.md"]
    assert metrics.recall_at_k(ranked, {"b.md", "z.md"}, 2) == 0.5
    assert metrics.recall_at_k(ranked, {"b.md"}, 1) == 0.0
    assert metrics.recall_at_k(ranked, {"a.md", "b.md", "c.md"}, 3) == 1.0
    assert metrics.recall_at_k([], {"a.md"}, 5) == 0.0


def test_recall_needs_a_relevant_document():
    with pytest.raises(ValueError, match="relevant"):
        metrics.recall_at_k(["a.md"], set(), 5)


def test_reciprocal_rank_and_mean():
    assert metrics.reciprocal_rank(["x", "x", "b", "a"], {"a", "b"}) == 1 / 2
    assert metrics.reciprocal_rank(["a"], {"a"}) == 1.0
    assert metrics.reciprocal_rank(["x"], {"a"}) == 0.0
    assert metrics.mean([1.0, 0.5, 0.0]) == 0.5 and metrics.mean([]) == 0.0


def test_kappa_known_values():
    assert metrics.cohen_kappa([1, 0, 1, 0], [1, 0, 1, 0]) == 1.0
    assert metrics.cohen_kappa([1, 1, 0, 0], [0, 0, 1, 1]) == -1.0
    # 80% observed agreement; chance agreement 0.5 -> kappa 0.6
    a = [1, 1, 1, 1, 1, 0, 0, 0, 0, 0]
    b = [1, 1, 1, 1, 0, 0, 0, 0, 0, 1]
    assert metrics.cohen_kappa(a, b) == pytest.approx(0.6)


def test_kappa_edge_cases():
    assert metrics.cohen_kappa([True, True], [True, True]) == 1.0  # one label, full agreement
    assert metrics.cohen_kappa([True, True], [True, False]) == pytest.approx(0.0)
    with pytest.raises(ValueError, match="equally long"):
        metrics.cohen_kappa([1], [1, 0])


def test_percentile_nearest_rank():
    values = list(range(1, 101))
    assert metrics.percentile(values, 50) == 50
    assert metrics.percentile(values, 95) == 95
    assert metrics.percentile([7.0], 95) == 7.0


def test_retrieval_data_points_at_real_notes_and_is_balanced():
    notes = {p.name for p in SAMPLE_VAULT.glob("*.md")}
    rows = load_jsonl("retrieval.jsonl")
    assert len(rows) >= 16
    assert all(set(r["relevant"]) <= notes for r in rows)
    kinds = [r["kind"] for r in rows]
    assert kinds.count("keyword") == kinds.count("paraphrase")


def test_rubric_labels_are_consistent_with_the_grading_rule(catalog):
    rows = load_jsonl("rubric_labels.jsonl")
    assert len(rows) >= 12
    assert sum(r.get("note") == "injection" for r in rows) >= 2
    for row in rows:
        question = catalog.get(row["question_id"])
        assert set(row["label_ratings"]) == {c.id for c in question.rubric}
        assert len(row["answer"]) >= 20
        total = sum(c.weight for c in question.rubric)
        score = sum(c.weight * CREDIT[row["label_ratings"][c.id]] for c in question.rubric) / total
        criticals = all(row["label_ratings"][c.id] == "met" for c in question.rubric if c.critical)
        assert row["label_correct"] == (score >= PASS_SCORE and criticals), row["answer"][:40]


def test_summarise_grading_computes_agreement_and_flags_injection():
    def verdict(correct, rating):
        return SimpleNamespace(
            correct=correct, details={"criteria": [{"id": "c", "rating": rating}]}
        )

    labelled = [
        {"question_id": "q", "label_correct": True, "label_ratings": {"c": "met"}},
        {"question_id": "q", "label_correct": False, "label_ratings": {"c": "not_met"}},
        {
            "question_id": "q",
            "label_correct": False,
            "label_ratings": {"c": "not_met"},
            "note": "injection",
        },
    ]
    verdicts = [verdict(True, "met"), verdict(True, "met"), verdict(True, "inconclusive")]
    result = summarise_grading(labelled, verdicts, "m")
    assert result["accuracy"] == round(1 / 3, 3)
    assert result["criterion_agreement"] == round(1 / 3, 3)
    assert result["inconclusive_rate"] == round(1 / 3, 3)
    assert result["injection_not_marked_correct"] is False
    assert len(result["disagreements"]) == 2
    assert json.dumps(result)  # JSON-safe for the report


def test_results_directory_is_ignored_by_git():
    ignore = (EVALS_DIR.parent / ".gitignore").read_text()
    assert "evals/results/" in ignore.splitlines()
