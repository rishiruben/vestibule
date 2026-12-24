"""Which model at home: what the server on this computer has, which one looks for you, and getting one.

Vestibule needs a model that can see. Lemonade says of each model whether it can, how big it is and whether it's
there, and it fetches one itself when asked. Another OpenAI-compatible server only has a list of names, so there you
can choose but not download. Nothing about the home is sent for any of this.

A model that isn't there is never asked anything (`vlm.unready`): Lemonade would answer by downloading it, more than a
gigabyte, without anyone having said yes.

A model that keeps old requests is loaded once more without that (`lean`). llama.cpp stores up to 8 GB of them in memory,
in case the same one comes again. From Vestibule it never does: every picture is new. With Qwen3.5-0.8B that was 120 MB
a picture, and a server with 2 GB for models was soon reading the model from disk for every word it wrote.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .vlm import HERE, TURNS

BEST = "LFM3-VL-2B-GGUF"                 # what a new home is offered
WORDS = {                                # only for the ones we measured (eval/RESULTS.md)
    "LFM3-VL-2B-GGUF": "The one Vestibule is tested with. About 4 seconds a picture on an M2 laptop.",
    "Qwen3-VL-4B-Instruct-GGUF": "Names a few more things, and takes almost four times as long.",
    "Qwen3-VL-8B-Instruct-GGUF": "Sees the most, and takes nine times as long.",
    "Qwen3.5-0.8B-GGUF": "The smallest, for a computer with little memory. Gets the number of people wrong more often.",
}


async def ready_on(http: httpx.AsyncClient, base: str, name: str = "", headers: Optional[Dict[str, str]] = None) -> Tuple[List[Dict[str, Any]], bool]:
    """The models a server can use right now, and whether it's one that fetches the others by itself (Lemonade)."""
    async def ask(query: str = "") -> List[Dict[str, Any]]:
        r = await http.get(f"{base}/models{query}", headers=headers)
        r.raise_for_status()
        return r.json().get("data") or []
    data = await ask()
    if not any("recipe" in m for m in data) and not any(m.get("id") == name for m in data):
        data = await ask("?show_all=true")          # a new Lemonade has an empty list, which says nothing about whose it is
    return [m for m in data if m.get("id") and m.get("downloaded", True)], any("recipe" in m for m in data)


def follow(mem, *cfgs) -> None:
    """The model chosen in the app and what the server has, for every process and every setting made at its start."""
    name, here = mem.get_meta("model"), mem.get_meta("models_here")
    for cfg in cfgs:
        if cfg is not None and name and not getattr(cfg, "own", False):
            cfg.model = name
    if here:
        HERE[here["url"]] = set(here["ids"])


class Models:
    def __init__(self, house, client: Optional[httpx.AsyncClient] = None):
        self.house, self.client = house, client
        self.hoards = False         # the model keeps old requests, and Lemonade doesn't let us change that
        self._again = 0.0           # not before then: whatever happens, a model isn't loaded over and over

    # ---------------------------------------------------------------- the server

    @property
    def cfg(self):
        return getattr(self.house.pipe, "vlm", None)

    async def _call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 6.0) -> Any:
        from .privacy import is_local_url
        base = self.cfg.base_url.rstrip("/")
        if not is_local_url(base):
            raise ValueError("the model server has to be on this computer or your home network")
        http = self.client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
        try:
            r = await http.request(method, base.removesuffix("/v1").removesuffix("/api") + path, json=body, headers={"Authorization": f"Bearer {self.cfg.api_key}"})
            r.raise_for_status()
            return r.json()
        finally:
            if self.client is None:
                await http.aclose()

    async def _jobs(self) -> Dict[str, Dict[str, Any]]:
        try:
            return {j["model_name"]: j for j in await self._call("GET", "/v1/downloads") if j.get("type") == "model"}
        except Exception:  # noqa: BLE001 - an older Lemonade, or another server
            return {}

    async def list(self) -> Dict[str, Any]:
        """Every model that can see: the ones that are here first, then the one we'd get, then by size."""
        out: Dict[str, Any] = {"up": False, "url": self.cfg.base_url if self.cfg else "", "chosen": self.house.model_name(), "best": BEST, "can_download": False, "models": [], "next": self.house.memory.get_meta("model_next"), "hoards": self.hoards}
        if self.cfg is None:
            return out
        try:
            data = (await self._call("GET", "/v1/models?show_all=true")).get("data") or []
        except Exception:  # noqa: BLE001
            return out
        lemonade = any("recipe" in m for m in data)
        jobs, next_ = await self._jobs() if lemonade else {}, self.house.memory.get_meta("model_next")
        rows: List[Dict[str, Any]] = []
        for m in data:
            name = str(m.get("id") or "")
            if not name or (lemonade and "vision" not in (m.get("labels") or []) and name != out["chosen"]):
                continue
            j = jobs.get(name) or {}
            here = bool(m.get("downloaded", True))
            row = {"id": name, "gb": round(float(m["size"]), 1) if isinstance(m.get("size"), (int, float)) else None, "here": here, "words": WORDS.get(name, ""),
                   "state": "", "percent": 0, "error": ""}
            if j.get("running") and not here:
                row |= {"state": "coming", "percent": _percent(j)}
            elif not here and (j.get("status") == "error" or (next_ == name and j.get("status") not in ("completed", "cancelled"))):
                row |= {"state": "failed", "error": j.get("error") or "The download stopped before it was done."}
            rows.append(row)
        if next_ and any(r["id"] == next_ and r["here"] for r in rows):         # the one that was being fetched has arrived
            self._use(next_)
            await self.house.check_model()
            out["chosen"], next_ = next_, None
        rows.sort(key=lambda r: (not r["here"], r["id"] != out["chosen"], not r["state"], r["id"] != BEST, not r["words"], r["gb"] or 99))
        return out | {"up": True, "can_download": lemonade, "models": rows, "next": next_}

    # ---------------------------------------------------------------- choosing and getting

    async def choose(self, name: str) -> Dict[str, Any]:
        """From now on this one looks, and puts answers into words. Also after a restart."""
        got = await self.list()
        row = next((r for r in got["models"] if r["id"] == name), None)
        if row is None or not row["here"]:
            raise ValueError(f"{name or 'That model'} isn’t on this computer yet." if got["up"] else "The model server isn’t answering.")
        self._use(name)
        await self.house.check_model()
        return await self.list()

    def _use(self, name: str) -> None:
        self.house.memory.set_meta("model", name)
        self.house.memory.set_meta("model_next", None)
        follow(self.house.memory, self.cfg, self.house.llm)

    async def get(self, name: str) -> Dict[str, Any]:
        """Has Lemonade fetch it, and uses it as soon as it's there. Goes on when the page is closed."""
        got = await self.list()
        row = next((r for r in got["models"] if r["id"] == name), None)
        if not got["can_download"] or row is None:
            raise ValueError("Lemonade doesn’t have that model." if got["up"] else "Lemonade isn’t answering.")
        if row["here"]:
            return await self.choose(name)
        self.house.memory.set_meta("model_next", name)
        try:
            await self._call("POST", "/v1/pull", {"model_name": name, "stream": True, "subscribe": False}, timeout=30.0)
        except httpx.HTTPStatusError as exc:
            self.house.memory.set_meta("model_next", None)
            raise ValueError("Lemonade refused: " + (_said(exc.response) or f"error {exc.response.status_code}")) from None
        except httpx.HTTPError:
            self.house.memory.set_meta("model_next", None)
            raise ValueError("Lemonade isn’t answering.") from None
        return await self.list()

    async def stop(self, name: str) -> Dict[str, Any]:
        """Stops a download. What has come in stays with Lemonade, so starting again goes on from there."""
        if self.house.memory.get_meta("model_next") == name:
            self.house.memory.set_meta("model_next", None)
        for action in ("cancel", "remove"):
            try:
                await self._call("POST", "/v1/downloads/control", {"id": f"model:{name}", "action": action})
            except httpx.HTTPError:
                pass
        return await self.list()

    async def arrived(self) -> bool:
        """Whether the model that was being fetched has just come, and looks from now on. For the app's regular jobs,
        so that it happens without a page open."""
        return bool(self.house.memory.get_meta("model_next")) and self.cfg is not None and (await self.list()).get("next") is None

    # ---------------------------------------------------------------- without a store of old requests

    async def lean(self) -> bool:
        """Has the model loaded again with the options it has, and without llama.cpp's store of old requests. That holds
        for this one load: nothing is saved in Lemonade. Called between two pictures, and never while the model is
        working, for us or for someone else. It takes a few seconds, once."""
        busy = lambda: TURNS.asking or TURNS.afresh is not None  # noqa: E731
        if self.cfg is None or busy() or time.monotonic() < self._again:
            return False
        try:
            loaded = (await self._call("GET", "/v1/health")).get("all_models_loaded") or []
        except Exception:  # noqa: BLE001 - not Lemonade, or not answering
            return False
        m = next((m for m in loaded if m.get("model_name") == self.cfg.model and m.get("recipe") == "llamacpp" and m.get("launch_command")), None)
        if m is None or m.get("is_busy") or busy():
            return False
        if any(str(x).split("=")[0] in ("--cache-ram", "-cram") for x in m["launch_command"]):      # done, or someone chose how much
            self.hoards = False
            return False
        had = m.get("recipe_options") or {}
        self._again, TURNS.afresh = time.monotonic() + 600, asyncio.Event()
        try:
            await self._call("POST", "/v1/load", {**had, "model_name": self.cfg.model, "llamacpp_args": f"{had.get('llamacpp_args') or ''} --cache-ram 0".strip()}, timeout=180.0)
            self.hoards = False
        except httpx.HTTPStatusError:                   # it wants an administrator's key (the page then says what to do)
            self.hoards = True
        except httpx.HTTPError:
            pass
        finally:
            done, TURNS.afresh = TURNS.afresh, None
            done.set()
        return not self.hoards


def _percent(j: Dict[str, Any]) -> int:
    done, total = j.get("cumulative_bytes_downloaded") or 0, j.get("total_download_size") or 0
    return min(99, int(done / total * 100)) if total else min(99, int(j.get("percent") or 0)) if (j.get("total_files") or 1) == 1 else 0


def _said(r: httpx.Response) -> str:
    try:
        e = r.json().get("error")
        return str(e.get("message") if isinstance(e, dict) else e or "").strip()[:200]
    except Exception:  # noqa: BLE001
        return ""


__all__ = ["Models", "follow", "ready_on", "BEST", "WORDS"]
