"""Where Vestibule keeps its settings and data: VESTIBULE_* environment variables and ~/.vestibule."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


def env(name: str, default: Optional[str] = None) -> Optional[str]:
    v = os.environ.get("VESTIBULE_" + name)
    return default if v is None else v


def home_dir() -> Path:
    return Path.home() / ".vestibule"


def default_db() -> str:
    """A database in the current folder wins (development); otherwise it lives next to the secrets,
    so `vestibule start` finds it from any folder."""
    if Path("vestibule.db").exists():
        return "vestibule.db"
    return str(home_dir() / "vestibule.db")
