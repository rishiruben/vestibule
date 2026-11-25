#!/usr/bin/env python3
"""Download the freely licensed eval photos listed in eval/images/manifest.json from Wikimedia Commons.

Each file is fetched as a 768 px rendition, its license is re-checked against an allowlist, and
eval/images/ATTRIBUTION.md is regenerated. Only public images: this never touches home footage.

  .venv/bin/python scripts/fetch_eval_images.py
"""
from __future__ import annotations

import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "eval" / "images"
UA = {"User-Agent": "vestibule-eval-builder/0.1 (open-source research script)"}
ALLOWED = ("cc0", "public domain", "pdm", "cc by 2.0", "cc by 3.0", "cc by 4.0")


def get(url: str, tries: int = 5) -> bytes:
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60).read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and i < tries - 1:
                time.sleep(15 * (i + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def strip(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def main() -> int:
    manifest = json.loads((DIR / "manifest.json").read_text())
    lines = ["# Eval photos", "", "Freely licensed images from Wikimedia Commons, downscaled to 768 px.",
             "Used only to measure the vision models. Regenerate with `scripts/fetch_eval_images.py`.", ""]
    for name, entry in manifest.items():
        title = "File:" + entry["commons"]
        q = urllib.parse.urlencode({"action": "query", "titles": title, "prop": "imageinfo",
                                    "iiprop": "extmetadata|url", "iiurlwidth": 768, "format": "json"})
        page = next(iter(json.loads(get("https://commons.wikimedia.org/w/api.php?" + q))["query"]["pages"].values()))
        if "imageinfo" not in page:
            print(f"MISSING {title}")
            return 1
        ii = page["imageinfo"][0]
        md = ii["extmetadata"]
        lic = strip(md.get("LicenseShortName", {}).get("value", ""))
        if not lic.lower().startswith(ALLOWED):
            print(f"LICENSE NOT ALLOWED ({lic}): {title}")
            return 1
        out = DIR / name
        if not out.exists():
            out.write_bytes(get(ii["thumburl"]))
            time.sleep(2)
        author = strip(md.get("Artist", {}).get("value", "")) or "unknown"
        lines += [f"## {name}", f"- Source: {ii['descriptionurl']}", f"- Author: {author[:200]}",
                  f"- License: {lic}", ""]
        print(f"ok  {name:28} {lic}")
    (DIR / "ATTRIBUTION.md").write_text("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
