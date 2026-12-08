"""UniFFI Python bindings, generated without Cargo, load the Rust library."""

import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent


def _load():
    """Copy the generated module next to the library and import it."""
    tmp = Path(tempfile.mkdtemp())
    shutil.copy(HERE / "arith_python" / "arith.py", tmp / "arith.py")
    lib = next(p for p in HERE.iterdir() if p.name.startswith("libarith"))
    shutil.copy(lib, tmp / ("libarith.dylib" if sys.platform == "darwin" else "libarith.so"))
    spec = importlib.util.spec_from_file_location("arith", tmp / "arith.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_calls() -> None:
    """Functions and records cross the FFI."""
    arith = _load()
    assert arith.add(2, 40) == 42
    assert arith.greet(arith.Greeting(name="bazel", times=2)) == "hello bazelhello bazel"
    assert os.environ.get("CARGO") is None
