"""Vision client: one frame in, one Scene out.

Speaks the OpenAI-compatible chat-completions API with an image part, so the same code runs
against Lemonade (local), llama.cpp, or a cloud host of the same open-weights model. Whether a
given frame may go to a given endpoint is decided by `privacy.check_frame_destination` before
any bytes are sent.
"""
from __future__ import annotations

import base64
import io
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

import httpx
from PIL import Image, ImageOps

from .privacy import PrivacyError, Provenance, check_frame_destination
from .scene import Scene, extract_json, normalize

DEFAULT_BASE_URL = "http://127.0.0.1:13305/v1"  # Lemonade

SCENE_PROMPT = (
    "You are the vision core of a private home camera system. Describe this camera frame as "
    "structured data. Report only what is clearly visible; never guess or invent. "
    "Count every person you can see, even partly visible or in the background. "
    "Pets means animals kept at home (dogs, cats, other). Objects means portable things a "
    "resident might later look for (keys, phone, bag, laptop, remote, mug, book, package...), each "
    "with where it is; list at most 10, skip furniture and fixtures. Food means food or drink items. "
    "Sensitive lists any of children, valuables, health clearly visible in the frame (or [] if none). "
    "Respond with ONLY strict JSON, no markdown, matching this schema: "
    '{"summary": "<one sentence>", '
    '"people": {"count": <int>, "activities": ["<short phrase per person>"]}, '
    '"pets": [{"kind": "dog|cat|other", "activity": "<phrase>", "location": "<phrase>"}], '
    '"objects": [{"name": "<object>", "location": "<surface or place>"}], '
    '"food": [{"name": "<food item>", "kcal": <int or null>}], '
    '"room": "<kitchen|living room|bedroom|office|bathroom|dining room|hallway|garage|porch|yard|gym|other|unknown>", '
    '"lighting": "<bright|dim|dark|infrared>", '
    '"sensitive": ["children|valuables|health"]}'
)


@dataclass
class VLMConfig:
    base_url: str = DEFAULT_BASE_URL
    model: str = ""
    api_key: str = "local"
    timeout: float = 300.0
    max_tokens: int = 700
    temperature: float = 0.1
    max_side: int = 768  # downscale before sending: faster, and it strips EXIF metadata
    # Reasoning VLMs (LFM3-VL, Qwen3 thinking) otherwise spend the budget thinking and answer nothing.
    extra_body: Dict[str, Any] = field(
        default_factory=lambda: {"chat_template_kwargs": {"enable_thinking": False}})

    @classmethod
    def from_env(cls) -> "VLMConfig":
        return cls(base_url=os.environ.get("VLM_BASE_URL", DEFAULT_BASE_URL),
                   model=os.environ.get("VLM_MODEL", ""),
                   api_key=os.environ.get("VLM_API_KEY", "local"))


@dataclass
class SceneResult:
    ok: bool
    scene: Optional[Scene] = None
    raw_text: str = ""
    seconds: float = 0.0
    model: str = ""
    error: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)


def prepare_image(data: bytes, max_side: int = 768) -> bytes:
    """Re-encode as a downscaled JPEG. Drops EXIF (GPS, device) and fixes orientation."""
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=85)
        return out.getvalue()


async def describe(image: bytes, *, provenance: Provenance, config: Optional[VLMConfig] = None,
                   client: Optional[httpx.AsyncClient] = None,
                   prompt: str = SCENE_PROMPT) -> SceneResult:
    """Send one frame to the configured model and return a normalized Scene.

    Raises PrivacyError (before any network I/O) if a HOME frame would leave the house.
    Model and network failures come back as SceneResult(ok=False).
    """
    cfg = config or VLMConfig.from_env()
    base = cfg.base_url.rstrip("/")
    check_frame_destination(provenance, base)
    try:
        jpeg = prepare_image(image, cfg.max_side)
    except Exception as exc:  # noqa: BLE001
        return SceneResult(ok=False, error=f"unreadable image: {exc}")
    body: Dict[str, Any] = {
        "model": cfg.model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
        ]}],
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
        **cfg.extra_body,
    }
    headers = {"Authorization": f"Bearer {cfg.api_key}"}
    own = client is None
    http = client or httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=False)
    t0 = time.monotonic()
    try:
        r = await http.post(f"{base}/chat/completions", json=body, headers=headers)
        r.raise_for_status()
        data = r.json()
    except PrivacyError:
        raise
    except Exception as exc:  # noqa: BLE001
        return SceneResult(ok=False, error=f"model call failed: {exc}", model=cfg.model,
                           seconds=round(time.monotonic() - t0, 2))
    finally:
        if own:
            await http.aclose()
    seconds = round(time.monotonic() - t0, 2)
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    text = (msg.get("content") or "").strip()
    model = data.get("model") or cfg.model
    usage = data.get("usage") or {}
    if not text:
        hint = " (the model only produced reasoning; disable thinking)" if msg.get("reasoning_content") else ""
        return SceneResult(ok=False, error="empty answer" + hint, seconds=seconds, model=model, usage=usage)
    raw = extract_json(text)
    if raw is None:
        return SceneResult(ok=False, error="answer was not JSON", raw_text=text, seconds=seconds,
                           model=model, usage=usage)
    return SceneResult(ok=True, scene=normalize(raw), raw_text=text, seconds=seconds, model=model,
                       usage=usage)
