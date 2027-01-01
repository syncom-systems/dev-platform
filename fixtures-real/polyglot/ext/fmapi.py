"""A Python source beside the extension module: what a wheel with both carries."""

import fastmath


def squares_below(n: int) -> int:
    """The sum of the squares of the integers below `n`, computed by the extension."""
    return fastmath.sum_squares(n)
