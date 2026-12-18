import sqlite3

import pytest


def test_two_questions_per_skill(catalog):
    assert sorted(catalog.skills()) == ["gaps", "partitions", "ties"]
    assert all(len(catalog.by_skill(skill)) == 2 for skill in catalog.skills())


def test_public_view_hides_answers(catalog):
    for question in catalog.all():
        public = question.public().model_dump()
        assert not {"reference_sql", "hints", "datasets"} & public.keys()


@pytest.mark.parametrize("dataset", ["visible", "hidden"])
def test_reference_queries_return_rows(catalog, dataset):
    for question in catalog.all():
        connection = sqlite3.connect(":memory:")
        connection.executescript(catalog.dataset_sql(dataset))
        assert connection.execute(question.reference_sql).fetchall(), question.id
        connection.close()
