"""Text model client for phrasing answers from memory.

Memory text is derived from home cameras, so by default it may only go to a local endpoint, the
same rule as frames. `allow_remote=True` exists only for synthetic or public test data.
By default it uses the same model as the vision client: on a laptop Lemonade keeps one model
loaded, and swapping models costs ~30 s per swap.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from .privacy import PrivacyError, is_local_url
from .vlm import DEFAULT_BASE_URL, unready


@dataclass
class LLMConfig:
    base_url: str = DEFAULT_BASE_URL
    model: str = ""
    api_key: str = "local"
    timeout: float = 120.0
    max_tokens: int = 300
    temperature: float = 0.2
    allow_remote: bool = False
    own: bool = False           # a text model of its own (LLM_MODEL), which stays when another one is chosen to look
    extra_body: Dict[str, Any] = field(
        default_factory=lambda: {"chat_template_kwargs": {"enable_thinking": False}})

    @classmethod
    def from_env(cls) -> "LLMConfig":
        return cls(base_url=os.environ.get("LLM_BASE_URL", os.environ.get("VLM_BASE_URL", DEFAULT_BASE_URL)),
                   model=os.environ.get("LLM_MODEL", os.environ.get("VLM_MODEL", "")),
                   api_key=os.environ.get("LLM_API_KEY", "local"), own=bool(os.environ.get("LLM_MODEL")))


@dataclass
class LLMReply:
    ok: bool
    text: str = ""
    model: str = ""
    seconds: float = 0.0
    error: str = ""


async def chat(messages: List[Dict[str, str]], config: Optional[LLMConfig] = None,
               client: Optional[httpx.AsyncClient] = None) -> LLMReply:
    cfg = config or LLMConfig.from_env()
    base = cfg.base_url.rstrip("/")
    if not cfg.allow_remote and not is_local_url(base):
        raise PrivacyError("Refused: memory text may only go to a local model.")
    if why := unready(base, cfg.model):
        return LLMReply(False, error=why)
    body = {"model": cfg.model, "messages": messages, "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens, **cfg.extra_body}
    own = client is None
    http = client or httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=False)
    t0 = time.monotonic()
    try:
        r = await http.post(f"{base}/chat/completions", json=body,
                            headers={"Authorization": f"Bearer {cfg.api_key}"})
        r.raise_for_status()
        data = r.json()
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if not text.strip():
            return LLMReply(False, error="empty answer", seconds=round(time.monotonic() - t0, 2))
        return LLMReply(True, text.strip(), data.get("model") or cfg.model, round(time.monotonic() - t0, 2))
    except Exception as exc:  # noqa: BLE001
        return LLMReply(False, error=f"model call failed: {exc}", seconds=round(time.monotonic() - t0, 2))
    finally:
        if own:
            await http.aclose()
