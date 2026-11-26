"""Model ladder: discover local Lemonade models and benchmark them on the home's own checked frames."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from .evaluate import score_check
from .frames import FrameStore
from .privacy import PrivacyError, Provenance, is_local_url
from .vlm import DEFAULT_BASE_URL, SCENE_PROMPT, VLMConfig, describe


async def discover_local_models(base_url: str = DEFAULT_BASE_URL, *,
                                client: Optional[httpx.AsyncClient] = None) -> List[Dict[str, Any]]:
    """Query a local Lemonade or OpenAI-compatible server for available vision/text models."""
    base = base_url.rstrip("/")
    if not is_local_url(base):
        raise PrivacyError(f"Refused: model server must be loopback or LAN ({base_url})")
    origin = base[:-3] if base.endswith("/v1") else base
    own = client is None
    http = client or httpx.AsyncClient(timeout=5.0, follow_redirects=False)
    try:
        for url in (f"{origin}/api/v1/models?show_all=true", f"{base}/models"):
            try:
                r = await http.get(url)
                if r.status_code != 200:
                    continue
                data = r.json().get("data") or []
                out = []
                for m in data:
                    mid = m.get("id")
                    if mid:
                        out.append({"id": str(mid), "downloaded": bool(m.get("downloaded", True))})
                if out:
                    return out
            except Exception:  # noqa: BLE001
                continue
        return []
    finally:
        if own:
            await http.aclose()


async def benchmark_models(frames: FrameStore, models: List[str], *,
                           base_url: str = DEFAULT_BASE_URL, household=None,
                           client: Optional[httpx.AsyncClient] = None,
                           max_frames: int = 20) -> Dict[str, Any]:
    """Benchmark candidate local models on the resident's own checked frames (pixels stay local)."""
    base = base_url.rstrip("/")
    if not is_local_url(base):
        raise PrivacyError(f"Refused: benchmark endpoint must be loopback or LAN ({base_url})")
    items = []
    for row in frames.labels()[:max(1, int(max_frames))]:
        img = frames.load(row["observation_id"])
        if img is not None:
            items.append((row, img))

    results: List[Dict[str, Any]] = []
    for model_id in models:
        cfg = VLMConfig(base_url=base, model=model_id)
        correct = 0
        json_ok = 0
        latencies: List[float] = []
        for row, img in items:
            prompt = SCENE_PROMPT + (household.prompt_context(row["camera_id"]) if household is not None else "")
            res = await describe(img, provenance=Provenance.HOME, config=cfg, client=client, prompt=prompt)
            latencies.append(res.seconds)
            scene = res.scene
            if res.ok and scene is not None:
                json_ok += 1
                if household is not None:
                    scene = household.apply(row["camera_id"], scene)
                if score_check(scene, row["category"], row["said"], row["truth"]):
                    correct += 1
        n = len(items)
        s_sorted = sorted(latencies)
        pct = lambda p: round(s_sorted[min(len(s_sorted) - 1, int(p * len(s_sorted)))], 2) if s_sorted else None  # noqa: E731
        results.append({
            "model": model_id,
            "checked": n,
            "correct": correct,
            "accuracy": round(correct / n, 3) if n else 0.0,
            "json_ok": json_ok,
            "p50_s": pct(0.5),
            "p95_s": pct(0.95),
        })

    results.sort(key=lambda r: (-r["accuracy"], r["p50_s"] if r["p50_s"] is not None else 999.0))
    return {"frames": len(items), "results": results}
