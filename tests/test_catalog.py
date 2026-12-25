import sqlite3

import pytest
from pydantic import ValidationError

from tutor.questions.catalog import Catalog, Question

SQL_SKILLS = ["frames", "gaps", "offsets", "partitions", "ties"]
RAG_SKILLS = ["rag-chunking", "rag-evaluation", "rag-grounding", "rag-retrieval"]


def sql_questions(catalog):
    return [q for q in catalog.all() if q.grader_type == "sql"]


def rubric_questions(catalog):
    return [q for q in catalog.all() if q.grader_type == "rubric"]


def rubric_item(**changes):
    item = {
        "id": "q",
        "version": 1,
        "topic": "t",
        "skill": "s",
        "difficulty": "easy",
        "prompt": "p",
        "grader_type": "rubric",
        "hints": ["h"],
        "rubric": [{"id": "a", "description": "d", "weight": 1}],
        "reference_answer": "ref",
    }
    return item | changes


def test_four_questions_per_sql_skill(catalog):
    assert sorted({q.skill for q in sql_questions(catalog)}) == SQL_SKILLS
    assert all(len(catalog.by_skill(skill)) == 4 for skill in SQL_SKILLS)


def test_each_sql_skill_mixes_difficulties(catalog):
    for skill in SQL_SKILLS:
        levels = {q.difficulty for q in catalog.by_skill(skill)}
        assert levels <= {"easy", "medium", "hard"} and len(levels) >= 2, skill


def test_rag_track_has_one_rubric_question_per_skill(catalog):
    assert sorted(q.skill for q in rubric_questions(catalog)) == RAG_SKILLS
    for question in rubric_questions(catalog):
        assert 3 <= len(question.rubric) <= 5 and len(question.hints) == 2
        assert sum(c.critical for c in question.rubric) == 1


def test_topics_group_skills(catalog):
    assert catalog.topics() == ["sql-window-functions", "rag-system-design"]
    assert catalog.skills_by_topic()["sql-window-functions"] == [
        "ties",
        "partitions",
        "gaps",
        "frames",
        "offsets",
    ]
    assert catalog.skills_by_topic()["rag-system-design"] == [
        "rag-chunking",
        "rag-retrieval",
        "rag-grounding",
        "rag-evaluation",
    ]


def test_public_view_hides_answers(catalog):
    for question in catalog.all():
        public = question.public().model_dump()
        assert (
            not {"reference_sql", "reference_answer", "hints", "datasets", "rubric"} & public.keys()
        )


def test_public_view_lists_criteria_for_rubric_questions_only(catalog):
    for question in catalog.all():
        public = question.public()
        assert public.criteria == [c.description for c in question.rubric]
    assert all(q.public().criteria == [] for q in sql_questions(catalog))


def test_rubric_without_reference_answer_is_rejected():
    with pytest.raises(ValidationError, match="reference_answer"):
        Question.model_validate(rubric_item(reference_answer=None))


@pytest.mark.parametrize(
    "bad",
    [
        {"rubric": []},
        {"ordered": True},
        {"rubric": [{"id": "a", "description": "d", "weight": 0}]},
        {"rubric": [{"id": "a", "description": "d", "weight": 1}] * 2},
    ],
)
def test_malformed_rubric_questions_are_rejected(bad):
    with pytest.raises(ValidationError):
        Question.model_validate(rubric_item(**bad))


def test_sql_question_needs_its_sql_fields():
    item = rubric_item(grader_type="sql", rubric=[], reference_answer=None)
    with pytest.raises(ValidationError, match="reference_sql"):
        Question.model_validate(item)


def test_skill_cannot_span_topics():
    first = Question.model_validate(rubric_item(id="a", topic="one"))
    second = Question.model_validate(rubric_item(id="b", topic="two"))
    with pytest.raises(ValueError, match="more than one topic"):
        Catalog([first, second], {})


@pytest.mark.parametrize("dataset", ["visible", "hidden"])
def test_reference_queries_return_rows(catalog, dataset):
    for question in sql_questions(catalog):
        connection = sqlite3.connect(":memory:")
        connection.executescript(catalog.dataset_sql(dataset))
        assert connection.execute(question.reference_sql).fetchall(), question.id
        connection.close()
