"""Camera credentials, kept out of the database, the code folder and every log.

Lookup order for a camera whose `secret_env` is NAME:
1. environment variables NAME_USER / NAME_PASSWORD
2. the private secrets file (VESTIBULE_SECRETS, default ~/.vestibule/secrets.json, mode 600;
   an existing ~/.homebase/secrets.json from before the rename is still used)

The resident writes the file with `python -m vestibule camera secret <camera>`, which prompts
with hidden input, so nobody else (including a coding agent) ever sees the password.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Tuple

from .names import env, home_dir


def path() -> Path:
    override = env("SECRETS")
    return Path(override) if override else home_dir() / "secrets.json"


def _load() -> Dict[str, Dict[str, str]]:
    p = path()
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def get(name: str) -> Tuple[str, str]:
    if not name:
        return "", ""
    user = os.environ.get(f"{name}_USER")
    pwd = os.environ.get(f"{name}_PASSWORD")
    if user is not None or pwd is not None:
        return user or "", pwd or ""
    entry = _load().get(name, {})
    return entry.get("user", ""), entry.get("password", "")


def put(name: str, user: str, password: str) -> Path:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    data = _load()
    data[name] = {"user": user, "password": password}
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, p)
    os.chmod(p, 0o600)
    return p


def has(name: str) -> bool:
    user, pwd = get(name)
    return bool(user or pwd)
