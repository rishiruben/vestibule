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
from typing import Any, Dict, Iterable, Optional

import httpx
from PIL import Image, ImageOps

from .evaluate import is_night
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
    "Sensitive lists any of children, valuables (jewelry, cash, safes, weapons, alarms; not everyday electronics), health "
    "clearly visible in the frame (or [] if none). "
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


# Server address -> the models it has, for a server that fetches what it doesn't have (models.py keeps it up to date).
# Lemonade answers a question to a missing model by downloading it: gigabytes, without anyone having said yes.
HERE: Dict[str, set] = {}


def unready(base_url: str, model: str) -> str:
    """Why this model can't be asked anything, or ""."""
    if not model:
        return "no model chosen"
    have = HERE.get(base_url.rstrip("/"))
    return "model not downloaded" if have is not None and model not in have else ""


@dataclass
class VLMConfig:
    base_url: str = DEFAULT_BASE_URL
    model: str = ""
    api_key: str = "local"
    timeout: float = 300.0
    max_tokens: int = 700
    temperature: float = 0.1
    max_side: int = 768  # downscale before sending: faster, and it strips EXIF metadata
    escalation_model: str = ""
    escalation_base_url: str = ""
    escalate_on_dim: bool = True
    # Reasoning VLMs (LFM3-VL, Qwen3 thinking) otherwise spend the budget thinking and answer nothing.
    extra_body: Dict[str, Any] = field(
        default_factory=lambda: {"chat_template_kwargs": {"enable_thinking": False}})

    @classmethod
    def from_env(cls) -> "VLMConfig":
        return cls(base_url=os.environ.get("VLM_BASE_URL", DEFAULT_BASE_URL),
                   model=os.environ.get("VLM_MODEL", ""),
                   api_key=os.environ.get("VLM_API_KEY", "local"),
                   escalation_model=os.environ.get("VLM_ESCALATION_MODEL", ""),
                   escalation_base_url=os.environ.get("VLM_ESCALATION_BASE_URL", ""))


@dataclass
class SceneResult:
    ok: bool
    scene: Optional[Scene] = None
    raw_text: str = ""
    seconds: float = 0.0
    model: str = ""
    error: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)
    escalated: bool = False
    escalation_reason: str = ""


class _Turns:
    """The home's model answers one request at a time. Describing the room is what keeps arrivals and
    departures on time, so it goes first: a background close-up check waits while a description is
    pending, up to `max_wait` seconds, so a look started in an empty room still finishes (one short
    check between descriptions) when someone walks back in."""

    def __init__(self):
        self.foreground = 0
        self.asking = 0             # requests that are with the model right now
        self.afresh: Any = None     # an asyncio.Event while the model is being loaded afresh (models.lean)

    def __enter__(self):
        self.foreground += 1
        return self

    def __exit__(self, *exc):
        self.foreground -= 1

    async def background(self, poll: float = 0.05, max_wait: float = 2.0) -> None:
        import asyncio
        waited = 0.0
        while self.foreground > 0 and waited < max_wait:
            await asyncio.sleep(poll)
            waited += poll


TURNS = _Turns()


async def ask_model(http: httpx.AsyncClient, base: str, body: Dict[str, Any], api_key: str) -> Dict[str, Any]:
    """One request to the home's model. Every one goes through here, so that none is under way while the model is
    being loaded afresh."""
    while TURNS.afresh is not None:
        await TURNS.afresh.wait()
    TURNS.asking += 1
    try:
        r = await http.post(f"{base}/chat/completions", json=body, headers={"Authorization": f"Bearer {api_key}"})
        r.raise_for_status()
        return r.json()
    finally:
        TURNS.asking -= 1


def prepare_image(data: bytes, max_side: int = 768) -> bytes:
    """Re-encode as a downscaled JPEG. Drops EXIF (GPS, device) and fixes orientation."""
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=85)
        return out.getvalue()


def _message(prompt: str, jpegs: list, model: str) -> list:
    """One message with pictures and a question. The pictures go first, the way vision models are trained. It matters:
    asked the other way round, Qwen3.5-0.8B says yes to things that aren't there (eval/RESULTS.md). LFM3-VL keeps the
    order its results were measured in."""
    say = [{"type": "text", "text": prompt}]
    see = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(j).decode()}} for j in jpegs]
    return [{"role": "user", "content": say + see if "lfm3" in model.lower() else see + say}]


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
    if why := unready(base, cfg.model):
        return SceneResult(ok=False, error=why)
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
    own = client is None
    http = client or httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=False)
    t0 = time.monotonic()
    try:
        data = await ask_model(http, base, body, cfg.api_key)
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


async def _chat_images(images: list, prompt: str, cfg: VLMConfig, provenance: Provenance, *, max_tokens: int,
                       logprobs: bool = False, client: Optional[httpx.AsyncClient] = None) -> Optional[dict]:
    base = cfg.base_url.rstrip("/")
    check_frame_destination(provenance, base)
    if unready(base, cfg.model):
        return None
    jpegs = []
    for img in images:
        with Image.open(io.BytesIO(img)) as im:
            out = io.BytesIO()
            im.convert("RGB").save(out, format="JPEG", quality=90)
        jpegs.append(out.getvalue())
    body: Dict[str, Any] = {"model": cfg.model, "messages": _message(prompt, jpegs, cfg.model),
                            "temperature": 0, "max_tokens": max_tokens, **cfg.extra_body}
    if logprobs:
        body.update({"logprobs": True, "top_logprobs": 8})
    own = client is None
    http = client or httpx.AsyncClient(timeout=cfg.timeout, follow_redirects=False)
    try:
        return await ask_model(http, base, body, cfg.api_key)
    except PrivacyError:
        raise
    except Exception:  # noqa: BLE001
        return None
    finally:
        if own:
            await http.aclose()


async def ask_images(images: list, prompt: str, *, provenance: Provenance, config: Optional[VLMConfig] = None,
                     client: Optional[httpx.AsyncClient] = None, max_tokens: int = 300) -> Optional[dict]:
    """One question about one or more pictures (close-ups); the answer's JSON object, or None.

    The same privacy check as describe(): a HOME picture never goes to a non-local address.
    Pictures are sent as given (callers crop and size them), re-encoded so no metadata survives.
    """
    data = await _chat_images(images, prompt, config or VLMConfig.from_env(), provenance,
                              max_tokens=max_tokens, client=client)
    if data is None:
        return None
    text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return extract_json(text.strip(), keys=None)


async def say_images(images: list, prompt: str, *, provenance: Provenance, config: Optional[VLMConfig] = None,
                     client: Optional[httpx.AsyncClient] = None, max_tokens: int = 60) -> str:
    """A short answer in words about one or more pictures, or "". The same privacy check as describe()."""
    data = await _chat_images(images, prompt, config or VLMConfig.from_env(), provenance, max_tokens=max_tokens, client=client)
    return ((((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()


async def yes_prob(images: list, question: str, *, provenance: Provenance, config: Optional[VLMConfig] = None,
                   client: Optional[httpx.AsyncClient] = None) -> Optional[float]:
    """How sure the model is that the answer to a yes/no question about the pictures is yes (0..1).

    Read from the probabilities of its first answer token rather than from the word it writes, so
    "yes, 55%" and "yes, 99%" can be told apart. None if the server gives no probabilities.
    """
    data = await _chat_images(images, question.rstrip() + " Answer yes or no.", config or VLMConfig.from_env(),
                              provenance, max_tokens=1, logprobs=True, client=client)
    try:
        first = data["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
    except (TypeError, KeyError, IndexError):
        return None
    import math
    yes = sum(math.exp(t["logprob"]) for t in first if t["token"].strip().lower() == "yes")
    no = sum(math.exp(t["logprob"]) for t in first if t["token"].strip().lower() == "no")
    return yes / (yes + no) if yes + no > 0 else None


async def count_prob(images: list, what: str, *, provenance: Provenance, config: Optional[VLMConfig] = None,
                     client: Optional[httpx.AsyncClient] = None) -> Optional[tuple]:
    """(count, confidence) for "how many <what> are in this picture?", read from the model's probabilities
    for a one-digit answer. Less leading than a yes/no question about a particular number."""
    import math
    data = await _chat_images(images, f"How many {what} are in this picture? Answer with a single digit.",
                              config or VLMConfig.from_env(), provenance, max_tokens=1, logprobs=True, client=client)
    try:
        top = data["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
    except (TypeError, KeyError, IndexError):
        return None
    digits: Dict[int, float] = {}
    for t in top:
        tok = t["token"].strip()
        if tok.isdigit() and len(tok) == 1:
            digits[int(tok)] = digits.get(int(tok), 0.0) + math.exp(t["logprob"])
    if not digits:
        return None
    n = max(digits, key=digits.get)
    return n, digits[n] / sum(digits.values())


def should_escalate(res: SceneResult, *, image: Optional[bytes] = None,
                    watch_items: Iterable[str] = (), escalate_on_dim: bool = True) -> Optional[str]:
    if not res.ok or res.scene is None:
        return "parse_failed"
    if escalate_on_dim:
        if res.scene.lighting in ("dim", "dark", "infrared"):
            return "low_light"
        if image is not None:
            try:
                if is_night(image):
                    return "low_light"
            except Exception:  # noqa: BLE001
                pass
    hay = " ".join([res.scene.summary, *res.scene.object_names()]).lower()
    for w in watch_items:
        ws = str(w).strip().lower()
        if ws and ws in hay:
            return "watch_match"
    return None


async def describe_tiered(image: bytes, *, provenance: Provenance, config: Optional[VLMConfig] = None,
                          client: Optional[httpx.AsyncClient] = None, prompt: str = SCENE_PROMPT,
                          watch_items: Iterable[str] = ()) -> SceneResult:
    """Describe a frame with the default model, escalating only on parse failure, dim/IR, or watch hits."""
    cfg = config or VLMConfig.from_env()
    res = await describe(image, provenance=provenance, config=cfg, client=client, prompt=prompt)
    if not cfg.escalation_model:
        return res
    reason = should_escalate(res, image=image, watch_items=watch_items, escalate_on_dim=cfg.escalate_on_dim)
    if not reason:
        return res
    esc_cfg = VLMConfig(
        base_url=cfg.escalation_base_url or cfg.base_url,
        model=cfg.escalation_model,
        api_key=cfg.api_key,
        timeout=cfg.timeout,
        max_tokens=cfg.max_tokens,
        temperature=cfg.temperature,
        max_side=cfg.max_side,
        extra_body=cfg.extra_body,
    )
    esc = await describe(image, provenance=provenance, config=esc_cfg, client=client, prompt=prompt)
    if esc.ok and esc.scene is not None:
        esc.escalated = True
        esc.escalation_reason = reason
        esc.seconds = round(res.seconds + esc.seconds, 2)
        return esc
    return res if res.ok else esc
