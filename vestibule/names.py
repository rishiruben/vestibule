"""Vestibule used to be called Homebase. Installs from before the rename keep working:
VESTIBULE_* settings win, HOMEBASE_* ones are still read, and an existing ~/.homebase folder or
homebase.db is used until a Vestibule one exists."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    for prefix in ("VESTIBULE_", "HOMEBASE_"):
        v = os.environ.get(prefix + name)
        if v is not None:
            return v
    return default


def home_dir() -> Path:
    new, old = Path.home() / ".vestibule", Path.home() / ".homebase"
    return old if old.exists() and not new.exists() else new


def default_db() -> str:
    return "homebase.db" if Path("homebase.db").exists() and not Path("vestibule.db").exists() else "vestibule.db"
