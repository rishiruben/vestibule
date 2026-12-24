"""Choosing the model that looks, getting one, and never asking one that isn't there (vestibule/models.py).

FakeLemonade answers the way Lemonade 2026.47 does: /v1/models leaves out what isn't downloaded, ?show_all=true lists
its whole catalogue, and a question to a model it doesn't have makes it download that model."""
import asyncio
import io
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge, plainly
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.llm import LLMConfig, chat
from vestibule.memory import Memory
from vestibule.models import BEST, WORDS, follow
from vestibule.policy import Policy
from vestibule.privacy import Provenance
from vestibule.vlm import HERE, TURNS, VLMConfig, describe, unready, yes_prob
from vestibule.web import build_app

NOW = datetime(2026, 12, 20, 20, tzinfo=timezone.utc)
SMALL, BIG, BASE = "Qwen3.5-0.8B-GGUF", "Qwen3-VL-4B-Instruct-GGUF", "http://127.0.0.1:13305/v1"


class FakeLemonade:
    def __init__(self, here=(SMALL,)):
        self.here, self.jobs, self.asked, self.unasked_downloads, self.up = set(here), {}, [], [], True
        self.loaded, self.loads, self.admin = {}, [], False              # name -> how it was started
        self.sizes = {BEST: 1.4, SMALL: 0.8, BIG: 3.3, "Gemma-4-E2B-it-GGUF": 3.1, "Llama-text-only-GGUF": 2.0}

    def start(self, name, args, ctx_size=4096, **kw):
        self.loaded[name] = {"launch_command": ["llama-server", "-m", "x.gguf", "--ctx-size", str(ctx_size), *args.split()], "recipe_options": {"ctx_size": ctx_size, "llamacpp_args": args}} | kw

    def job(self, name, **kw):
        total = int(self.sizes.get(name, 0) * 1e9)
        return {"id": f"model:{name}", "type": "model", "model_name": name, "status": "downloading", "running": True, "percent": 0, "file": "", "file_index": 0, "total_files": 2,
                "total_download_size": total, "cumulative_bytes_downloaded": 0, "overall_bytes_downloaded": 0, "complete": False} | kw

    def come(self, name, part):
        """Some of it has arrived; at 1, all of it."""
        self.jobs[name]["cumulative_bytes_downloaded"] = int(self.jobs[name]["total_download_size"] * part)
        if part >= 1:
            self.here.add(name)
            self.jobs[name] |= {"status": "completed", "running": False, "complete": True, "percent": 100}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        path, ok = request.url.path.removeprefix("/api"), lambda x: httpx.Response(200, json=x)
        body = json.loads(request.content) if request.content else {}
        if path == "/v1/models":
            every = request.url.params.get("show_all") == "true"
            return ok({"object": "list", "data": [{"id": n, "owned_by": "lemonade", "recipe": "llamacpp", "size": gb, "downloaded": n in self.here,
                                                   "labels": ["chat"] if "text" in n else ["vision", "chat"]} for n, gb in self.sizes.items() if every or n in self.here]})
        if path == "/v1/downloads":
            return ok(list(self.jobs.values()))
        if path == "/v1/pull":
            assert body["stream"] is True and body["subscribe"] is False             # else it holds the line for as long as the download takes
            self.jobs[body["model_name"]] = self.job(body["model_name"])
            return ok(self.jobs[body["model_name"]])
        if path == "/v1/downloads/control":
            name = body["id"].removeprefix("model:")
            if body["action"] == "remove":
                return ok({"status": "ok", **({} if self.jobs.pop(name, None) else {"missing": True})})
            self.jobs[name] |= {"status": "cancelled", "running": False}
            return ok(self.jobs[name])
        if path == "/v1/health":
            return ok({"status": "ok", "all_models_loaded": [{"model_name": n, "recipe": "llamacpp", "is_busy": False, "pid": 10, **m} for n, m in self.loaded.items()]})
        if path == "/v1/load":
            if self.admin:
                return httpx.Response(403, json={"error": {"code": "admin_required"}})
            self.loads.append(body)
            self.start(body["model_name"], body["llamacpp_args"], ctx_size=body["ctx_size"])
            return ok({"status": "success"})
        if path == "/v1/chat/completions":
            self.asked.append(body["model"])
            if body["model"] not in self.here:
                self.unasked_downloads.append(body["model"])
            return ok({"model": body["model"], "choices": [{"message": {"content": json.dumps({"summary": "A quiet kitchen.", "people": {"count": 0}, "room": "kitchen", "lighting": "bright"})}}]})
        return httpx.Response(404, json={"error": {"message": "not found"}})


def picture():
    b = io.BytesIO()
    Image.new("RGB", (320, 240), (150, 160, 140)).save(b, "JPEG")
    return b.getvalue()


@pytest.fixture
def home(monkeypatch):
    m = Memory(":memory:")
    m.add_camera("kitchen", "Kitchen shelf", "kitchen")
    b, pol, lem = Boundaries(m), Policy(m, lambda: NOW), FakeLemonade()
    pipe = Pipeline(m, VLMConfig(base_url=BASE, model=BEST), boundaries=b, household=Household(m))
    llm = LLMConfig(base_url=BASE, model=BEST)
    app = build_app(Bridge(pipe, clock=lambda: NOW), start_bridge=False, policy=pol, boundaries=b, llm=llm, clock=lambda: NOW)
    house = app.state.house
    house.models.client = httpx.AsyncClient(transport=httpx.MockTransport(lem))
    real = house.check_model
    monkeypatch.setattr(house, "check_model", lambda client=None: real(client or house.models.client))

    class H:
        c, memory, policy, server, cfg = TestClient(app), m, pol, lem, pipe.vlm
        text, check = llm, staticmethod(lambda: asyncio.run(house.check_model()))
        arrived, attention = staticmethod(lambda: asyncio.run(house.models.arrived())), staticmethod(lambda: house.attention(NOW, [{"cameras": [], "not_recorded": False}]))

        def do(self, what, name):
            return self.c.post(f"/api/models/{what}", json={"name": name})

        def row(self, name, d=None):
            return next(x for x in (d or self.c.get("/api/models").json())["models"] if x["id"] == name)
    return H()


def test_a_model_that_isnt_there_is_never_asked(home):
    """Lemonade would answer by downloading it: more than a gigabyte, and nobody said yes."""
    ask = lambda model: asyncio.run(describe(picture(), provenance=Provenance.HOME, config=VLMConfig(base_url=BASE, model=model), client=home.house_client()))  # noqa: E731
    home.house_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(home.server))
    home.check()
    r = ask(BEST)
    assert (r.ok, r.error, plainly(r.error)) == (False, "model not downloaded", "your model isn’t downloaded yet")
    assert asyncio.run(yes_prob([picture()], "Is the stove on?", provenance=Provenance.HOME, config=home.cfg, client=home.house_client())) is None
    assert asyncio.run(chat([{"role": "user", "content": "hi"}], home.text, home.house_client())).error == "model not downloaded"
    assert home.server.asked == [] and home.server.unasked_downloads == []
    assert ask(SMALL).ok and home.server.asked == [SMALL]


def test_a_brand_new_lemonade_has_an_empty_list(home):
    """It said "LFM3-VL-2B-GGUF is running" there, and the first picture set off a download that nothing told you about."""
    home.server.here.clear()
    m = home.check()
    assert (m["up"], m["has_model"], HERE[BASE]) == (True, False, set())
    assert unready(BASE, BEST) == "model not downloaded"
    assert [x["text"] for x in home.attention() if x["id"] == "model"] == [f"The model {BEST} isn’t downloaded yet, so new pictures aren’t being described."]


def test_what_there_is_to_choose_from(home):
    d = home.c.get("/api/models").json()
    assert (d["up"], d["can_download"], d["chosen"], d["best"]) == (True, True, BEST, BEST)
    assert [(x["id"], x["here"], x["gb"]) for x in d["models"]] == [(SMALL, True, .8), (BEST, False, 1.4), (BIG, False, 3.3), ("Gemma-4-E2B-it-GGUF", False, 3.1)]
    assert home.row(BEST, d)["words"] == WORDS[BEST]                                    # and the one that can't see isn't offered
    home.cfg.model = "Llama-text-only-GGUF"
    assert home.row("Llama-text-only-GGUF")["here"] is False                             # unless it's the one that was set
    home.server.up = False
    assert (home.c.get("/api/models").json()["up"], home.c.get("/api/models").json()["models"]) == (False, [])


def test_choosing_one_that_is_here(home):
    home.check()
    d = home.do("choose", SMALL).json()
    assert d["chosen"] == SMALL and (home.cfg.model, home.text.model) == (SMALL, SMALL) and home.c.get("/api/home").status_code == 200
    assert not [x for x in home.attention() if x["id"] == "model"]
    r = home.do("choose", BIG)
    assert (r.status_code, r.json()["error"]) == (400, f"{BIG} isn’t on this computer yet.") and home.cfg.model == SMALL
    # after a restart, and in the agent server, which is another process with its own settings
    again, theirs, own = VLMConfig(base_url=BASE, model=BEST), LLMConfig(base_url=BASE, model=BEST), LLMConfig(base_url=BASE, model="text-model", own=True)
    follow(home.memory, again, theirs, own)
    assert (again.model, theirs.model, own.model) == (SMALL, SMALL, "text-model")


def test_the_agent_server_follows_a_choice_made_while_it_runs(home):
    llm = LLMConfig(base_url=BASE, model=BEST)
    api = AgentAPI(home.memory, home.policy, llm=llm, clock=lambda: NOW)
    g, _ = home.policy.add_grant("Hermes", access={"kitchen": ["presence"]}, now=NOW - timedelta(days=1))
    home.do("choose", SMALL)
    HERE.clear()                                                                       # it hasn't asked Lemonade anything itself
    assert api.who_is_home(g)["ok"] and llm.model == SMALL and HERE == {BASE: {SMALL}}


def test_getting_one_from_start_to_finish(home):
    home.check()
    d = home.do("get", BEST).json()
    assert (home.row(BEST, d)["state"], home.row(BEST, d)["percent"], d["next"]) == ("coming", 0, BEST)
    home.server.come(BEST, .34)
    assert home.row(BEST)["percent"] == 34 and not home.arrived() and home.attention()[0]["text"] == f"{BEST} is on its way. Pictures are described as soon as it’s here."
    home.do("choose", SMALL)                                                           # you changed your mind: it still arrives, but isn't used
    home.server.come(BEST, 1)
    assert not home.arrived() and home.cfg.model == SMALL
    home.do("get", BIG)
    home.server.come(BIG, .99)
    assert not home.arrived() and home.cfg.model == SMALL
    home.server.up = False
    assert not home.arrived()                                                          # Lemonade restarting isn't the model arriving
    home.server.up = True
    home.server.come(BIG, 1)
    assert home.arrived() and home.cfg.model == BIG and home.memory.get_meta("model") == BIG and not home.arrived()
    assert home.do("get", BEST).json()["chosen"] == BEST                                # already here, so nothing to fetch
    assert home.server.unasked_downloads == []


def test_when_getting_one_goes_wrong(home):
    home.do("get", BEST)
    home.server.jobs[BEST] |= {"status": "error", "running": False, "error": "Not enough disk space"}
    assert (home.row(BEST)["state"], home.row(BEST)["error"]) == ("failed", "Not enough disk space")
    home.server.jobs[BEST] = home.server.job(BEST, status="paused", running=False)        # someone paused it in Lemonade's own window
    assert (home.row(BEST)["state"], home.row(BEST)["error"]) == ("failed", "The download stopped before it was done.")
    assert home.row(BEST, home.do("get", BEST).json())["state"] == "coming"
    d = home.do("stop", BEST).json()
    assert (home.row(BEST, d)["state"], d["next"], home.server.jobs) == ("", None, {})
    home.do("get", BIG)
    home.do("get", BEST)
    assert home.do("stop", BIG).json()["next"] == BEST                                    # the other one is still to be used
    home.do("stop", BEST)
    assert home.do("get", "Not-a-model").json()["error"] == "Lemonade doesn’t have that model." and home.do("fetch", BEST).status_code == 404
    home.server.up = False
    assert home.do("get", BEST).json()["error"] == "Lemonade isn’t answering."


def test_servers_that_arent_lemonade(home):
    """llama.cpp's own server answers to any name. Others have their list, and nothing we can download from here."""
    def one(owner, *ids):
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": [{"id": i, "owned_by": owner} for i in ids]}) if r.url.path == "/v1/models" else httpx.Response(404)))
    home.c.app.state.house.models.client = one("llamacpp", "/models/qwen.gguf")
    assert (home.check()["has_model"], HERE, unready(BASE, BEST)) == (None, {}, "")
    home.c.app.state.house.models.client = one("library", "qwen3-vl:4b", "llama3.2")
    assert home.check()["has_model"] is False and HERE == {}
    d = home.c.get("/api/models").json()
    assert (d["can_download"], [(x["id"], x["here"]) for x in d["models"]]) == (False, [("qwen3-vl:4b", True), ("llama3.2", True)])
    assert home.do("choose", "qwen3-vl:4b").json()["chosen"] == "qwen3-vl:4b"
    assert home.do("get", BEST).json()["error"] == "Lemonade doesn’t have that model."


def test_only_you_can_change_it(home):
    away = TestClient(home.c.app, base_url="http://192.168.1.3", client=("192.168.1.9", 4000))
    assert away.get("/api/models").status_code == 403 and away.post("/api/models/get", json={"name": BIG}).status_code == 403 and home.server.jobs == {}


def test_the_model_is_loaded_without_a_store_of_old_requests(home):
    """llama.cpp keeps up to 8 GB of them, and ours never come again. A small server was full after a dozen pictures."""
    models, lem = home.c.app.state.house.models, home.server
    lean = lambda: asyncio.run(models.lean())  # noqa: E731
    home.do("choose", SMALL)
    assert not lean() and lem.loads == []                                                # not loaded: the first picture does that
    lem.start(SMALL, "--image-max-tokens 256 --parallel 1", ctx_size=8192, is_busy=True)
    assert not lean() and lem.loads == []                                                # another program is talking to it
    lem.loaded[SMALL]["is_busy"] = False
    TURNS.asking = 1
    assert not lean() and lem.loads == []                                                # or we are
    TURNS.asking = 0
    assert lean() and TURNS.afresh is None                                               # with everything it had, and one thing more
    assert lem.loads == [{"model_name": SMALL, "ctx_size": 8192, "llamacpp_args": "--image-max-tokens 256 --parallel 1 --cache-ram 0"}]
    models._again = 0
    assert not lean() and len(lem.loads) == 1                                            # that's that
    lem.start(SMALL, "--parallel 1")                                                     # unloaded meanwhile, and back the way Lemonade does it
    assert lean() and len(lem.loads) == 2
    lem.start(SMALL, "--parallel 1")
    assert not lean() and len(lem.loads) == 2                                            # but never over and over


def test_a_store_someone_chose_is_left_alone(home):
    home.do("choose", SMALL)
    for args in ("--cache-ram 2048", "-cram 512 --parallel 1", "--cache-ram=0"):
        home.server.start(SMALL, args)
        assert not asyncio.run(home.c.app.state.house.models.lean()) and home.server.loads == []
    home.server.loaded = {SMALL: {}}                                                      # an older Lemonade doesn't say how it was started
    assert not asyncio.run(home.c.app.state.house.models.lean()) and home.server.loads == []


def test_when_only_an_administrator_may_do_that(home):
    """The page then says what to do. Pictures go on being described."""
    home.do("choose", SMALL)
    home.server.start(SMALL, "")
    home.server.admin = True
    assert not home.c.get("/api/models").json()["hoards"]
    assert not asyncio.run(home.c.app.state.house.models.lean()) and home.c.get("/api/models").json()["hoards"] and TURNS.afresh is None


def test_nothing_is_asked_while_its_being_loaded(home):
    """A question that comes in at that moment waits, instead of being cut off."""
    async def go():
        order, client = [], httpx.AsyncClient(transport=httpx.MockTransport(home.server))
        TURNS.afresh = asyncio.Event()

        async def question():
            r = await describe(picture(), provenance=Provenance.HOME, config=VLMConfig(base_url=BASE, model=SMALL), client=client)
            order.append(("answered", r.ok))
        t = asyncio.create_task(question())
        await asyncio.sleep(.05)
        order.append(("asked by then", len(home.server.asked)))
        done, TURNS.afresh = TURNS.afresh, None
        done.set()
        await t
        return order
    assert asyncio.run(go()) == [("asked by then", 0), ("answered", True)] and TURNS.asking == 0


def test_it_happens_between_two_pictures(home):
    assert home.c.app.state.house.bridge.between == home.c.app.state.house.models.lean


def test_start_uses_the_last_model_you_chose(tmp_path, monkeypatch, capsys):
    """In the app, or with --model: the last choice counts. Without one it's ours, which isn't remembered as your choice."""
    import subprocess

    from vestibule import __main__ as cli
    ran = []

    class Process:
        returncode = 0

        def __init__(self, cmd, env):
            ran.append((cmd[3:], env["VLM_MODEL"]))

        poll = lambda self: 0  # noqa: E731
        wait = lambda self, timeout=None: 0  # noqa: E731
    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(cli, "_lemonade", lambda base, model: {"up": True, "downloaded": model == SMALL})
    monkeypatch.setenv("VESTIBULE_DB", str(tmp_path / "home.db"))
    monkeypatch.delenv("VLM_MODEL", raising=False)

    def start(*args):
        ran.clear()
        cli.main(["start", *args])
        (run, model), (serve, theirs) = ran
        assert run[0] == "run" and serve[0] == "serve" and model == theirs and "--vlm-model" not in run
        return model, Memory(tmp_path / "home.db").get_meta("model")
    assert start() == (BEST, None) and f"The model {BEST} isn't downloaded yet. The app offers to get it" in capsys.readouterr().err
    assert start("--model", SMALL) == (SMALL, SMALL) and "isn't downloaded" not in capsys.readouterr().err
    assert start() == (SMALL, SMALL)
    Memory(tmp_path / "home.db").set_meta("model", BIG)                                    # chosen in the app
    monkeypatch.setenv("VLM_MODEL", SMALL)
    assert start() == (BIG, BIG)
