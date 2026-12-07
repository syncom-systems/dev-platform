"""The abi3 wheel installs into the pinned CPython (a wheel is a zip laid out as site-packages)."""

import importlib
import sys
import tempfile
import zipfile
from pathlib import Path


def test_wheel_installs_and_imports() -> None:
    """Exactly one wheel, tagged abi3 for CPython 3.9 and later, holding the extension."""
    wheels = sorted(Path(__file__).parent.rglob("*.whl"))
    assert len(wheels) == 1, wheels
    assert "-cp39-abi3-" in wheels[0].name, wheels[0].name
    site = Path(tempfile.mkdtemp())
    with zipfile.ZipFile(wheels[0]) as z:
        names = z.namelist()
        assert any(n.endswith(".dist-info/WHEEL") for n in names), names
        z.extractall(site)
    sys.path.insert(0, str(site))
    fastmath = importlib.import_module("fastmath")
    assert Path(fastmath.__file__).is_relative_to(site), fastmath.__file__
    assert fastmath.sum_squares(4) == 14
