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
    """A database in the current folder wins (development, and installs from before the rename);
    otherwise it lives next to the secrets, so `vestibule start` finds it from any folder."""
    for name in ("vestibule.db", "homebase.db"):
        if Path(name).exists():
            return name
    return str(home_dir() / "vestibule.db")
