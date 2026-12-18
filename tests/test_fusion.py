from tutor.retrieval.fusion import rrf


def test_item_in_both_rankings_wins():
    fused = rrf([[1, 2, 3], [3, 4, 1]])
    assert [item for item, _ in fused][:2] == [1, 3]
    assert {item for item, _ in fused} == {1, 2, 3, 4}


def test_score_formula():
    ((item, score),) = rrf([[7]], k=60)
    assert item == 7 and score == 1 / 61


def test_single_and_empty_rankings():
    assert [i for i, _ in rrf([[5, 6, 7]])] == [5, 6, 7]
    assert rrf([]) == [] and rrf([[], []]) == []


def test_scores_are_descending():
    scores = [s for _, s in rrf([[1, 2, 3, 4], [4, 3], [2]])]
    assert scores == sorted(scores, reverse=True)
