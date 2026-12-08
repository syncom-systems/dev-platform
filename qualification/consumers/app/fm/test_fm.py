"""The Rust extension loads into the platform's CPython."""

import os

import fastmath


def test_sum_squares() -> None:
    """Rust computes it."""
    assert fastmath.sum_squares(4) == 14
    assert os.environ.get("CARGO") is None
