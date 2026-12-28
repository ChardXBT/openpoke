"""Labelled importance-set scoring for the offline keyword baseline."""

from evals.importance.baseline import keyword_important
from evals.importance.run import load_cases, score


def test_labelled_set_has_both_classes():
    cases = load_cases()
    labels = {bool(case["important"]) for case in cases}
    assert labels == {True, False}
    assert len(cases) >= 10
    assert len({case["id"] for case in cases}) == len(cases)


def test_keyword_baseline_published_numbers():
    result = score()
    assert result["cases"] == 12
    assert result["true_positive"] == 5
    assert result["false_positive"] == 0
    assert result["true_negative"] == 6
    assert result["false_negative"] == 1
    assert result["precision"] == 1.0
    assert result["recall"] == 0.8333
    assert result["mistakes"] == ["lunch-reply"]


def test_keyword_baseline_handles_empty_text():
    assert keyword_important("", "") is False
    assert keyword_important("OTP login code", "") is True
