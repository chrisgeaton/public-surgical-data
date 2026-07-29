"""Unit tests for the hospital_compare normalization helpers.

These exercise a pure function with no network or database access.
Run with: pip install -e . && pytest
"""
from surgical_data.collectors.hospital_compare import _normalize_comparison


def test_missing_and_unavailable_values_become_none():
    assert _normalize_comparison(None) is None
    assert _normalize_comparison("") is None
    assert _normalize_comparison("Not Available") is None
    assert _normalize_comparison("N/A") is None
    assert _normalize_comparison("nan") is None


def test_better_and_below_map_to_better():
    assert _normalize_comparison("Better Than the National Rate") == "BETTER"
    assert _normalize_comparison("Below the National Average") == "BETTER"


def test_worse_and_above_map_to_worse():
    assert _normalize_comparison("Worse Than the National Rate") == "WORSE"
    assert _normalize_comparison("Above the National Average") == "WORSE"


def test_no_different_and_same_map_to_same():
    assert _normalize_comparison("No Different Than the National Rate") == "SAME"
    assert _normalize_comparison("Same as National") == "SAME"


def test_unknown_value_is_lowercased_and_truncated():
    assert _normalize_comparison("Number Of Cases Too Small") == "number of cases too small"
    assert len(_normalize_comparison("x" * 200)) == 50
