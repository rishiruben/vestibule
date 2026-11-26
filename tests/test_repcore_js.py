"""Runs the rep counter's Node tests (tests/js) as part of the suite, when Node is installed."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node isn't installed")
def test_repcore_js():
    root = Path(__file__).resolve().parent.parent
    r = subprocess.run(["node", "--test", "tests/js/test_repcore.mjs"], cwd=root, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
