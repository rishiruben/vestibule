#!/usr/bin/env python3
"""Set up Vestibule in this folder: one command, on macOS, Linux or Windows.

    python3 install.py                 # Python environment + Lemonade vision model + a check
    python3 install.py --model Qwen3-VL-4B-Instruct-GGUF
    python3 install.py --skip-model    # just the Python side (the sample home works without a model)

It needs Python 3.11+ and, for real cameras, Lemonade (https://lemonade-server.ai) running on this
computer. It only uses the standard library, creates .venv here, and changes nothing else.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
BIN = VENV / ("Scripts" if os.name == "nt" else "bin")
DEFAULT_MODEL = "LFM3-VL-2B-GGUF"
_URL = os.environ.get("VLM_BASE_URL", "http://127.0.0.1:13305/v1").rstrip("/")
LEMONADE = _URL[:-3] if _URL.endswith("/v1") else _URL


def step(n: int, text: str) -> None:
    print(f"\n[{n}/4] {text}")


def run(cmd, **kw) -> None:
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def lemonade(path: str, body: dict | None = None, timeout: float = 5.0) -> dict:
    req = urllib.request.Request(LEMONADE + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - a local address the user controls
        return json.loads(r.read() or b"{}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Set up Vestibule in this folder.")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"Lemonade vision model (default {DEFAULT_MODEL})")
    ap.add_argument("--skip-model", action="store_true", help="don't download a model")
    a = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # keep our lines in order with the child processes'

    step(1, "Checking Python")
    if sys.version_info < (3, 11):
        print(f"  Vestibule needs Python 3.11 or newer; this is {sys.version.split()[0]}.\n"
              "  Get one from https://www.python.org/downloads/ and run this again with it.")
        return 1
    print(f"  Python {sys.version.split()[0]}")

    step(2, "Installing Vestibule into .venv")
    if not (BIN / ("python.exe" if os.name == "nt" else "python")).exists():
        run([sys.executable, "-m", "venv", VENV])
    py = BIN / ("python.exe" if os.name == "nt" else "python")
    run([py, "-m", "pip", "install", "--quiet", "--upgrade", "pip"])
    run([py, "-m", "pip", "install", "--quiet", "-e", HERE])
    print("  done")

    step(3, f"Getting the vision model from Lemonade ({LEMONADE})")
    model_ok = False
    if a.skip_model:
        print("  skipped (--skip-model)")
    else:
        try:
            lemonade("/api/v1/health")
        except (urllib.error.URLError, OSError):
            print("  Lemonade isn't running here yet. It's what runs the local models.\n"
                  "  Install it from https://lemonade-server.ai, start it, then run this again.\n"
                  "  (You can still try the sample home now.)")
        else:
            models = lemonade("/api/v1/models?show_all=true").get("data", [])
            m = next((x for x in models if x.get("id") == a.model), None)
            if m is None:
                print(f"  Lemonade doesn't know a model called {a.model}. See `lemonade list`.")
            elif m.get("downloaded"):
                print(f"  {a.model} is already downloaded")
                model_ok = True
            else:
                size = f" (about {m['size']:.1f} GB)" if isinstance(m.get("size"), (int, float)) else ""
                print(f"  Downloading {a.model}{size}. This can take a few minutes...")
                try:
                    r = lemonade("/api/v1/pull", {"model_name": a.model}, timeout=3600)
                    model_ok = r.get("status") == "success"
                    print("  done" if model_ok else f"  Lemonade said: {r}")
                except (urllib.error.URLError, OSError) as exc:
                    print(f"  The download didn't finish ({exc}). Run: lemonade pull {a.model}")

    step(4, "Checking that it all works")
    cli = BIN / ("vestibule.exe" if os.name == "nt" else "vestibule")
    if model_ok:
        r = subprocess.run([str(cli), "doctor", "--model", a.model])
        model_ok = r.returncode == 0
    else:
        print("  skipped until a model is available")

    rel = os.path.relpath(cli, Path.cwd())
    print("\nVestibule is installed.\n")
    print(f"  Try the sample home (no cameras needed): {rel} sample")
    print("                                           then open http://localhost:8090")
    if model_ok:
        extra = "" if a.model == DEFAULT_MODEL else f" --model {a.model}"
        print(f"  Run it for your home:                    {rel} start{extra}")
        print("                                           then open http://localhost:8080 and add a camera")
    else:
        print(f"  When Lemonade is running:                python3 install.py   (again, to get the model)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
