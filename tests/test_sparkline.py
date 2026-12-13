"""Графики истории: компактные Unicode-спарклайны."""

from stacksentry.ui_render import _sparkline


def test_sparkline_empty() -> None:
    assert _sparkline([]) == ""


def test_sparkline_levels() -> None:
    assert _sparkline([1, 2, 3]) == "▁▄█"


def test_sparkline_flat() -> None:
    assert _sparkline([5, 5, 5]) == "▁▁▁"
