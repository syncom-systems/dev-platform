"""The Rust extension loads into the CPython line the project selected, with a distribution from the lock."""

import sys

import fastmath
import fmapi
import idna


def test_selected_python() -> None:
    """`[platforms] python = "3.14"` selects the release's pinned 3.14."""
    assert sys.version_info[:2] == (3, 14)


def test_sum_squares() -> None:
    """Rust computes it."""
    assert fastmath.sum_squares(4) == 14


def test_python_source_beside_the_extension() -> None:
    """A module of the same library calls the extension."""
    assert fmapi.squares_below(3) == 5


def test_locked_distribution() -> None:
    """A distribution resolved for this CPython."""
    assert idna.encode("bücher.example") == b"xn--bcher-kva.example"
