"""Declarative module manifests: built-in modules plus user manifests in ~/.vestibule/modules."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .policy import KINDS

BUILTIN_MODULES: List[Dict[str, Any]] = [
    {"id": "presence-pets", "name": "Presence & pets", "status": "built in",
     "does": "Who's in each room and what the pets are doing, live and over the day.",
     "reads": ["presence", "activities", "pets"], "model": "the home's scene model", "route": "#home"},
    {"id": "item-finder", "name": "Item finder", "status": "built in",
     "does": "Remembers where portable things were last seen. Ask “where are my keys?”",
     "reads": ["objects"], "model": "the home's scene model", "route": "#items"},
    {"id": "recap", "name": "Daily recap & ask", "status": "built in",
     "does": "A cited summary of the day, and answers to questions about it.",
     "reads": ["presence", "activities", "pets", "objects", "food"],
     "model": "the home's text model", "route": "#home"},
    {"id": "rep-coach", "name": "Rep coach", "status": "built in",
     "does": "Counts squats, push-ups, curls and lunges and checks form on the device, with coaching after each set.",
     "reads": ["workouts"], "model": "on-device pose + the home's scene and text models",
     "route": "#workouts"},
    {"id": "watchers", "name": "Watchers & alerts", "status": "built in",
     "does": "Local alerts when watched items arrive or unusual activity happens.",
     "reads": ["presence", "activities", "pets", "objects"], "model": "the home's scene model",
     "route": "#watchers"},
    {"id": "plants", "name": "Plant watcher", "status": "built in",
     "does": "Checks the plants you name every few hours when the room is empty and lit, flags one that looks worse than its usual or has dry soil, and can remind you on a watering schedule.",
     "reads": ["plants"], "model": "the home's scene model", "route": "#plants"},
    {"id": "food", "name": "Food & calories", "status": "available later",
     "does": "Recognises meals and estimates calories with a specialised local food model.",
     "reads": ["food"], "model": "a downloadable food-recognition model", "route": ""},
]


@dataclass
class ModuleManifest:
    id: str
    name: str
    does: str
    reads: List[str] = field(default_factory=list)
    model: str = "the home's scene model"
    status: str = "installed"
    route: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _parse_manifest_file(path: Path) -> Optional[ModuleManifest]:
    try:
        raw_text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            data = json.loads(raw_text)
        else:
            try:
                import yaml
                data = yaml.safe_load(raw_text)
            except ImportError:
                data = json.loads(raw_text)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    mid = str(data.get("id") or "").strip()
    name = str(data.get("name") or "").strip()
    does = str(data.get("does") or "").strip()
    reads = [str(x).strip() for x in (data.get("reads") or []) if str(x).strip()]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", mid) or not name or not does:
        return None
    if not reads or not set(reads) <= set(KINDS):
        return None
    return ModuleManifest(
        id=mid,
        name=name[:80],
        does=does[:240],
        reads=reads,
        model=str(data.get("model") or "local model")[:120],
        status=str(data.get("status") or "installed")[:32],
        route=str(data.get("route") or "")[:64],
    )


def load_modules(extra_dirs: Optional[Iterable[Path]] = None) -> List[Dict[str, Any]]:
    """Return built-in module manifests plus any valid external module.{yaml,yml,json} manifests."""
    by_id: Dict[str, Dict[str, Any]] = {m["id"]: dict(m) for m in BUILTIN_MODULES}
    dirs = list(extra_dirs) if extra_dirs is not None else [Path.home() / ".vestibule" / "modules"]
    for root in dirs:
        if not root.exists() or not root.is_dir():
            continue
        for sub in sorted(root.iterdir()):
            if not sub.is_dir():
                continue
            for fname in ("module.yaml", "module.yml", "module.json"):
                p = sub / fname
                if p.is_file():
                    m = _parse_manifest_file(p)
                    if m is not None:
                        by_id[m.id] = m.to_dict()
                    break
    return list(by_id.values())
