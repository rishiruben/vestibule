"""Redaction for documents: the original goes out word for word, with chosen details replaced by [removed].

Two kinds of finder:
- patterns for details with a fixed shape (email addresses, phone numbers, card and account numbers),
  which are reliable and instant;
- the local model for details without one (names, addresses, health). It is asked to copy each detail
  exactly, and only answers that appear verbatim in the text are used, so the model can remove words
  but can never add or reword anything.

If the model can't cover the whole text (it is down, too slow, or the text is too long), nothing is
returned: `complete` is False and the caller withholds the document.

This is the same approach as the Vestibule for Hermes plugin (vestibule-hermes/vestibule/redact.py).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

import httpx

from .llm import LLMConfig
from .vlm import unready
from .privacy import PrivacyError, is_local_url

MARK = "[removed]"
DETAILS = ("contacts", "accounts", "names", "addresses", "health")
DETAIL_LABEL = {"contacts": "Email addresses and phone numbers", "accounts": "Card, bank and ID numbers",
                "names": "People's names", "addresses": "Street addresses", "health": "Health details"}

EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
PHONE_RE = re.compile(r"(?<![\w+])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?!\d)")
CARD_RE = re.compile(r"(?<![\d-])\d(?:[ -]?\d){11,18}(?![\d-])")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")
SSN_RE = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
ACCOUNT_RE = re.compile(r"(?i)\b(?:account|acct|routing|iban|card)(?:\s+(?:number|no\.?|#))?[:\s#]*((?:\d[ -]?){5,17}\d)\b")

PATTERNS: Dict[str, tuple] = {"contacts": (EMAIL_RE, PHONE_RE), "accounts": (CARD_RE, IBAN_RE, SSN_RE)}

QUESTIONS: Dict[str, str] = {
    "names": "List every person's name in the text: first names, last names, full names, and names with "
             "titles such as Dr. or Mrs.",
    "addresses": "List every street address or postal address in the text.",
    "health": "List every medical detail in the text: illnesses, injuries, surgeries, treatments, medicines "
              "and medical appointments.",
}
ASK_SUFFIX = ("Copy each one exactly as written in the text. Put one per line. If there are none, reply NONE."
              "\n\nText:\n<<<\n{text}\n>>>")
MAX_WORDS = {"names": 4, "addresses": 12, "health": 5}  # a longer "detail" is a sentence, not a detail
CHUNK_CHARS = 1500
MAX_CHUNKS = 12  # about 18 000 characters; longer text is withheld rather than half-checked
_NOT_NAMES = {"the", "and", "you", "your", "thanks", "hi", "hello", "dear", "regards", "best", "none"}

AskFn = Callable[[str], str]


@dataclass
class Redaction:
    text: str
    found: Dict[str, int] = field(default_factory=dict)
    complete: bool = True
    error: str = ""
    model_calls: int = 0
    seconds: float = 0.0

    @property
    def removed(self) -> int:
        return sum(self.found.values())


def local_asker(config: Optional[LLMConfig] = None, timeout: float = 60.0) -> AskFn:
    """A blocking ask() against the local model. Refuses any address off this machine or home network."""
    cfg = config or LLMConfig.from_env()
    base = cfg.base_url.rstrip("/")
    if not is_local_url(base):  # the original must never reach a remote model; no override here
        raise PrivacyError("Refused: documents may only be checked by a local model.")

    def ask(prompt: str) -> str:
        if why := unready(base, cfg.model):
            raise RuntimeError(why)
        body = {"model": cfg.model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 300,
                "temperature": 0, **cfg.extra_body}
        r = httpx.post(f"{base}/chat/completions", json=body, timeout=timeout, follow_redirects=False,
                       headers={"Authorization": f"Bearer {cfg.api_key}"})
        r.raise_for_status()
        return str(((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    return ask


def chunks(text: str, size: int = CHUNK_CHARS) -> List[str]:
    """Split on line boundaries so a detail is rarely cut in half."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > size:
            out.append(line[:size])
            line = line[size:]
        if len(cur) + len(line) > size and cur:
            out.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        out.append(cur)
    return out


def parse_answer(answer: str, chunk: str, max_words: int = 12) -> List[str]:
    """Keep only short answers copied verbatim from the chunk."""
    keep: List[str] = []
    for line in answer.splitlines():
        s = line.strip().strip("-*•\"'`").strip()
        s = re.sub(r"^\d+[.)]\s*", "", s)
        if len(s) < 3 or s.upper() == "NONE" or s.lower() in _NOT_NAMES:
            continue
        if s in chunk and s not in keep and len(s.split()) <= max_words:
            keep.append(s)
    return keep


def name_parts(found: Iterable[str]) -> List[str]:
    """'Dana Whitfield' also removes a later bare 'Dana' or 'Whitfield'."""
    parts = []
    for name in found:
        for tok in re.findall(r"[A-Z][a-z][A-Za-z'-]+", name):
            if tok.lower() not in _NOT_NAMES and tok not in {"Dr", "Mrs", "Mr", "Ms"}:
                parts.append(tok)
    return parts


def redact(text: str, details: Iterable[str], words: Iterable[str] = (), ask: Optional[AskFn] = None,
           max_chunks: int = MAX_CHUNKS) -> Redaction:
    t0 = time.monotonic()
    details = [d for d in details if d in DETAILS]
    spans: Dict[str, List[str]] = {}
    for cat in details:
        for rx in PATTERNS.get(cat, ()):
            spans.setdefault(cat, []).extend(m.group(0) for m in rx.finditer(text))
        if cat == "accounts":
            spans.setdefault(cat, []).extend(m.group(1) for m in ACCOUNT_RE.finditer(text))
    words = [w for w in words if w.strip()]
    if words:
        spans["words"] = [w for w in words if re.search(r"(?<!\w)" + re.escape(w) + r"(?:s|es)?(?!\w)", text, re.I)]

    res = Redaction(text=text)
    model_cats = [c for c in details if c in QUESTIONS]
    if model_cats and text.strip():
        parts = chunks(text)
        if ask is None or len(parts) > max_chunks:
            res.complete = False
            res.error = "no local model configured" if ask is None else (
                f"too long to check ({len(text)} characters, the limit is about {max_chunks * CHUNK_CHARS})")
        else:
            try:
                for cat in model_cats:
                    for part in parts:
                        res.model_calls += 1
                        spans.setdefault(cat, []).extend(
                            parse_answer(ask(QUESTIONS[cat] + " " + ASK_SUFFIX.format(text=part)), part,
                                         MAX_WORDS.get(cat, 12)))
                if "names" in spans:
                    spans["names"].extend(name_parts(spans["names"]))
            except Exception as exc:  # noqa: BLE001 - any failure means the text wasn't fully checked
                res.complete = False
                res.error = f"local model unavailable ({type(exc).__name__})"
    if not res.complete:
        res.text = ""
        res.seconds = time.monotonic() - t0
        return res

    # Longest first, so "42 Larkspur Lane, Millbrook" wins over "Millbrook".
    out = text
    pairs = {(cat, s) for cat, items in spans.items() for s in items if s.strip()}
    for cat, s in sorted(pairs, key=lambda p: (-len(p[1]), p[0], p[1])):
        if cat == "words":
            pat = re.compile(r"(?<!\w)" + re.escape(s) + r"(?:s|es)?(?!\w)", re.I)
        else:
            pat = re.compile((r"\b" if s[0].isalnum() else "") + re.escape(s) + (r"\b" if s[-1].isalnum() else ""))
        out, n = pat.subn(MARK, out)
        if n:
            res.found[cat] = res.found.get(cat, 0) + n
    res.text = out
    res.seconds = time.monotonic() - t0
    return res
