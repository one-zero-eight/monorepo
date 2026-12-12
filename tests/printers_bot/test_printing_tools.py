"""Standalone printing tests, updated for CUPS number-up-before-page-ranges behavior."""

import pytest

from src.printers_bot.routers.printing.printing_tools import (
    count_of_pages_to_print,
    count_of_papers_to_print,
    sub,
)


@pytest.mark.parametrize(
    ("pages", "page_ranges", "number_up", "sides", "copies", "expected"),
    [
        (10, None, "1", "one-sided", "1", 10),
        (10, "1-4", "1", "one-sided", "1", 4),
        (10, "1-4", "1", "two-sided-long-edge", "1", 2),
        # Ten document pages become three 4-up output pages before the range is applied.
        (10, "1-4", "4", "one-sided", "1", 3),
        (10, "1-8", "4", "one-sided", "1", 3),
        (10, "1-4", "1", "one-sided", "2", 8),
        (10, "1-8", "4", "two-sided-long-edge", "2", 4),
        (20, "2-3", "4", "one-sided", "1", 2),
        (20, "2-3", "4", "two-sided-long-edge", "2", 2),
        (10, "", "1", "one-sided", "1", 0),
        (10, "1", "1", "one-sided", "1", 1),
        (10, "1-4", "1", "one-sided", "0", 0),
        (0, None, "1", "one-sided", "1", 0),
    ],
)
def test_count_of_papers_to_print(pages, page_ranges, number_up, sides, copies, expected):
    assert count_of_papers_to_print(pages, page_ranges, number_up, sides, copies) == expected


@pytest.mark.parametrize(("values", "expected"), [([1, 5], 5), ([1], 1), ([1, 2], 2)])
def test_sub(values, expected):
    assert sub(iter(values)) == expected


@pytest.mark.parametrize(
    ("pages", "page_ranges", "expected"),
    [
        (10, None, 10),
        (10, "1", 1),
        (10, "1-5", 5),
        (20, "1-5,7,9-12", 10),
        (20, "1-3,5-7,9,11-13", 10),
        (10, "", 0),
        (10, "1-15", 10),
        (10, "15", 0),
        (10, "1-5,15", 5),
    ],
)
def test_count_of_pages_to_print(pages, page_ranges, expected):
    assert count_of_pages_to_print(pages, page_ranges) == expected


def test_invalid_inputs():
    with pytest.raises(ValueError, match="number_up must be positive"):
        count_of_papers_to_print(10, "1-4", "0", "one-sided", "1")
    with pytest.raises(ValueError):
        count_of_pages_to_print(10, "1-2-3")
    with pytest.raises(ValueError, match="pages must be non-negative"):
        count_of_papers_to_print(-1, None, "1", "one-sided", "1")
    with pytest.raises(ValueError, match="pages must be non-negative"):
        count_of_pages_to_print(-1, "1-5")
