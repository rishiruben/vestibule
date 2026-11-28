#!/usr/bin/env python3
"""Rep counter benchmark: run clips through the real workout page in headless Chrome and compare
with hand counts. Same code path as a live workout (MediaPipe pose + static/repcore.mjs).

Clips are never committed. Put them, with a truth.json like
    {"squat_side.mp4": {"exercise": "squat", "reps": 10},
     "trimmed.mp4": {"exercise": "curl", "reps": 5, "accept": [4, 5]},     # first rep starts on frame 1
     "not_an_exercise.mp4": {"exercise": null, "reps": 0}, ...}           # must count nothing
in a folder, then:

    pip install playwright           # drives your installed Chrome; no browser download
    .venv/bin/python scripts/fetch_pose.py
    vestibule sample &               # any Vestibule app on :8090
    python scripts/bench_reps.py <clips-folder> [http://localhost:8090] [auto|given]

The clips are copied to vestibule/static/vendor/bench/ (gitignored) so the page can load them.
"""
import asyncio, json, shutil, sys
from pathlib import Path
from playwright.async_api import async_playwright
CLIPS = Path(sys.argv[1])
HERE = CLIPS
truth = json.loads((CLIPS / "truth.json").read_text())
BASE = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8090"
MODE = sys.argv[3] if len(sys.argv) > 3 else "auto"     # auto | given
SERVE = Path(__file__).resolve().parent.parent / "vestibule" / "static" / "vendor" / "bench"
SERVE.mkdir(parents=True, exist_ok=True)
for name in truth:
    shutil.copy2(CLIPS / name, SERVE / name)

async def one(b, clip, ex):
    page = await b.new_page(viewport={"width": 1000, "height": 900})
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:120]))
    await page.goto(f"{BASE}/workout?video=/static/vendor/bench/{clip}&autostart&exercise={ex}")
    try:
        await page.wait_for_function("document.title === 'done'", timeout=240000)
        r = await page.evaluate("window.benchResult")
    except Exception as e:
        r = {"error": str(e)[:100]}
    await page.close()
    return r, errs

async def main():
    rows = []
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome", headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        for clip, t in truth.items():
            ex = t["exercise"] if MODE == "given" and t["exercise"] else "auto"
            r, errs = await one(b, clip, ex)
            rows.append({"clip": clip, "truth": t["reps"], "exercise_truth": t["exercise"], "mode": ex,
                         "detected": r.get("exercise"), "counted": r.get("count"), "form": r.get("form"),
                         "coverage": r.get("pose_coverage"), "issues": [(i["id"], i["reps"]) for i in r.get("issues", [])],
                         "rep_times": [round(x["t"] / 1000, 1) for x in r.get("reps", [])], "errors": errs or r.get("error")})
        await b.close()
    for x in rows:
        accept = truth[x["clip"]].get("accept") or [x["truth"]]
        right_ex = x["detected"] == x["exercise_truth"] or (x["exercise_truth"] is None and not x["counted"])
        ok = "" if x["truth"] is None else ("OK " if x["counted"] in accept and right_ex else "MISS")
        print(f"{ok:4} {x['clip']:22} truth {x['truth']} counted {x['counted']} detected {x['detected']} cov {x['coverage']} form {x['form']} "
              f"times {x['rep_times']} issues {x['issues']} {x['errors'] or ''}")
    (HERE / f"results_{MODE}.json").write_text(json.dumps(rows, indent=1))

asyncio.run(main())
