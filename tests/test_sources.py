"""Inputs beyond cameras: email, Drive and folders, under send / redact / block per agent and source."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from vestibule.agent_api import AgentAPI
from vestibule.boundaries import Boundaries, Rule
from vestibule.bridge import Bridge
from vestibule.household import Household
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.privacy import PrivacyError
from vestibule.sources import DriveSource, FolderSource, ImapSource, Sources, connector_for, parse_email
from vestibule.text_redact import chunks, local_asker, parse_answer, redact
from vestibule.web import build_app
from vestibule.llm import LLMConfig

TZ = ZoneInfo("America/New_York")
NOW = datetime.now(timezone.utc).replace(microsecond=0)

LETTER = """Hi Sam,

Dana Whitfield from 42 Larkspur Lane, Millbrook called about the fence. Her number is (312) 555-0142
and her email is dana.w@example.com. She mentioned her knee surgery is on Friday, so Dana can't
meet before then. The deposit goes to account number 0012 3456 7890.

Thanks
"""


def fake_model(prompt: str) -> str:
    """Answers like a small local model: right, plus one invented item and some chatter."""
    if prompt.startswith("List every person's name"):
        return "1. Dana Whitfield\n2. Sam\n3. John Smith"  # John Smith isn't in the text: must be ignored
    if prompt.startswith("List every street address"):
        return "- 42 Larkspur Lane, Millbrook"
    if prompt.startswith("List every medical"):
        return "knee surgery\nHere are the medical details I found in the text you gave me"
    return "NONE"


# ---------------------------------------------------------------------------- redaction

def test_redaction_keeps_the_original_word_for_word_except_the_details():
    r = redact(LETTER, ["contacts", "accounts", "names", "addresses", "health"], ask=fake_model)
    assert r.complete
    for gone in ("Dana", "Whitfield", "Larkspur", "555-0142", "dana.w@example.com", "knee surgery", "0012 3456 7890", "Sam"):
        assert gone not in r.text, gone
    assert "John Smith" not in json.dumps(r.found) and "[removed] called about the fence." in r.text
    assert "so [removed] can't\nmeet before then." in r.text  # a bare first name goes too
    assert r.text == (
        "Hi [removed],\n\n[removed] from [removed] called about the fence. Her number is [removed]\n"
        "and her email is [removed]. She mentioned her [removed] is on Friday, so [removed] can't\n"
        "meet before then. The deposit goes to account number [removed].\n\nThanks\n")
    assert r.text.startswith("Hi [removed],\n\n[removed] from [removed] called") and r.text.endswith("\nThanks\n")
    assert r.found["contacts"] == 2 and r.found["accounts"] >= 1 and r.found["health"] == 1


def test_patterns_need_no_model_and_the_rest_fails_closed_without_one():
    r = redact(LETTER, ["contacts", "accounts"])
    assert r.complete and "dana.w@example.com" not in r.text and "Dana Whitfield" in r.text
    r = redact(LETTER, ["names"])  # needs the model, and there isn't one
    assert not r.complete and r.text == "" and "no local model" in r.error

    def broken(prompt):
        raise httpx.ConnectError("down")
    r = redact(LETTER, ["names"], ask=broken)
    assert not r.complete and r.text == "" and "unavailable" in r.error


def test_too_long_to_check_is_held_back():
    r = redact("word " * 40_000, ["names"], ask=fake_model)
    assert not r.complete and "too long" in r.error


def test_model_answers_must_be_verbatim_and_short():
    chunk = "Meet Priya Raman at the clinic."
    assert parse_answer("Priya Raman\npriya raman\nThe person is Priya Raman\nPriya", chunk, 4) == ["Priya Raman", "Priya"]
    assert all(len(c) <= 1500 for c in chunks("x\n" * 2000 + "y" * 4000))


def test_house_words_are_replaced_whole_words_only():
    r = redact("The Cabo trip and Cabot Road; two cabos.", [], words=["Cabo"])
    assert r.text == "The [removed] trip and Cabot Road; two [removed]."


def test_the_checker_refuses_a_remote_model():
    with pytest.raises(PrivacyError):
        local_asker(LLMConfig(base_url="https://api.openai.com/v1", model="gpt", api_key="x"))
    local_asker(LLMConfig(base_url="http://127.0.0.1:13305/api/v1", model="m", api_key="x"))


# ---------------------------------------------------------------------------- connectors

def eml(subject, body, sender="Dana <dana.w@example.com>", html=False, when="Fri, 11 Dec 2026 10:00:00 -0500"):
    m = EmailMessage()
    m["Subject"], m["From"], m["Date"] = subject, sender, when
    if html:
        m.set_content("<p>Hello <b>there</b></p><script>x()</script><p>" + body + "</p>", subtype="html")
    else:
        m.set_content(body)
    return m.as_bytes()


def test_email_parsing_and_html():
    s, f, when, text = parse_email(eml("Fence", "See you at 5.", html=True))
    assert s == "Fence" and "dana.w@example.com" in f and when.year == 2026
    assert "Hello there" in text and "x()" not in text and "See you at 5." in text


def test_folder_source_skips_hidden_binary_and_symlinks(tmp_path):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "fence.md").write_text("Fence quote: 1200 dollars")
    (tmp_path / "mail.eml").write_bytes(eml("Hello", "Body text"))
    (tmp_path / ".secret.txt").write_text("hidden")
    (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8")
    (tmp_path / "link.txt").symlink_to(tmp_path / "notes" / "fence.md")
    docs = {d.ext_id: d for d in FolderSource(str(tmp_path)).fetch(None)}
    assert set(docs) == {"notes/fence.md", "mail.eml"} and docs["mail.eml"].title == "Hello"


class FakeIMAP:
    def __init__(self, host):
        self.calls = []
        FakeIMAP.last = self
        self.msgs = {b"7": eml("Plumber", "Tuesday at 9"), b"8": eml("Bank", "Statement ready")}

    def login(self, u, p): self.calls.append(("login", u))
    def logout(self): self.calls.append(("logout",))

    def select(self, box, readonly=False):
        self.calls.append(("select", box, readonly))
        return "OK", [b"2"]

    def uid(self, cmd, *args):
        self.calls.append((cmd, *args))
        if cmd == "SEARCH":
            return "OK", [b"7 8"]
        return "OK", [(b"7 (BODY[] {10}", self.msgs[args[0]]), b")"]


def test_imap_reads_without_marking_anything_read():
    docs = list(ImapSource("imap.gmail.com", "me@gmail.com", "app-pw", imap_factory=FakeIMAP).fetch(None))
    assert [d.title for d in docs] == ["Plumber", "Bank"]
    calls = FakeIMAP.last.calls
    assert ("select", "INBOX", True) in calls
    assert all(c[2] == "(BODY.PEEK[])" for c in calls if c[0] == "FETCH")
    assert not any(c[0] in ("STORE", "COPY", "EXPUNGE") for c in calls)


def test_drive_exports_google_docs_read_only(tmp_path):
    tf = tmp_path / "token.json"
    tf.write_text(json.dumps({"client_id": "c", "client_secret": "s", "refresh_token": "r"}))
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "AT"})
        assert req.headers["authorization"] == "Bearer AT"
        if req.url.path == "/drive/v3/files":
            assert "trashed = false" in req.url.params["q"]
            return httpx.Response(200, json={"files": [
                {"id": "d1", "name": "Renovation plan", "mimeType": "application/vnd.google-apps.document",
                 "modifiedTime": "2026-12-10T12:00:00.000Z", "owners": [{"displayName": "Rishi"}]},
                {"id": "t1", "name": "todo.txt", "mimeType": "text/plain", "modifiedTime": "2026-12-09T12:00:00.000Z"}]})
        if req.url.path == "/drive/v3/files/d1/export":
            return httpx.Response(200, text="Kitchen first, then the deck.")
        return httpx.Response(200, text="buy paint")

    src = DriveSource(str(tf), days=3650, client=httpx.Client(transport=httpx.MockTransport(handler)))
    docs = list(src.fetch(None))
    assert [(d.title, d.body) for d in docs] == [("Renovation plan", "Kitchen first, then the deck."), ("todo.txt", "buy paint")]
    assert all(m in ("GET", "POST") for m, *_ in seen) and sum(m == "POST" for m, *_ in seen) == 1  # only the token


def test_connector_settings_never_hold_secrets(tmp_path):
    mem = Memory()
    s = Sources(mem)
    with pytest.raises(ValueError):
        s.set_settings("gmail", config={"password": "hunter2"})
    with pytest.raises(ValueError, match="VESTIBULE_IMAP_PASSWORD"):
        connector_for("gmail", {"user": "me@gmail.com"}, env={})
    assert isinstance(connector_for("gmail", {"user": "me@gmail.com"}, env={"VESTIBULE_IMAP_PASSWORD": "x"}), ImapSource)
    assert isinstance(connector_for("drive", {"folder": str(tmp_path)}, env={}), FolderSource)


# ---------------------------------------------------------------------------- what agents get

@pytest.fixture
def home(tmp_path):
    mem = Memory()
    b = Boundaries(mem, TZ)
    b.save(Rule("w1", "words", "share", True, {"words": ["Cabo"]}))
    pol = Policy(mem)
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "fence.txt").write_text(LETTER)
    (folder / "trip.md").write_text("Flights to Cabo booked for the 20th. Fence work after.")
    src = Sources(mem, b, ask=fake_model, clock=lambda: NOW)
    src.set_settings("files", enabled=True, config={"folder": str(folder)})
    assert src.sync()["files"].startswith("2 new")
    api = AgentAPI(mem, pol, clock=lambda: NOW, tz=TZ, boundaries=b, sources=src)
    return mem, b, pol, src, api, folder


def test_every_source_is_blocked_until_the_resident_picks_a_rule(home):
    mem, b, pol, src, api, _ = home
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="summary", now=NOW)
    assert src.rules_for(g.id) == {"gmail": "block", "drive": "block", "files": "block"}
    assert api.search_documents(g, "fence")["documents"] == []


def test_send_gives_the_text_minus_house_words(home):
    mem, b, pol, src, api, _ = home
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="summary", now=NOW)
    src.set_rules(g.id, {"files": "send"})
    hits = api.search_documents(g, "fence")["documents"]
    assert {h["title"] for h in hits} == {"fence.txt", "trip.md"}
    trip = next(h for h in hits if h["title"] == "trip.md")
    doc = api.read_document(g, trip["id"])["document"]
    assert doc["text"] == "Flights to [removed] booked for the 20th. Fence work after."
    assert api.search_documents(g, "cabo")["documents"] == []  # a removed word can't be searched for


def test_redact_sends_word_for_word_with_details_removed(home):
    mem, b, pol, src, api, _ = home
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="summary", now=NOW)
    src.set_rules(g.id, {"files": "redact"})
    src.prepare_redactions()
    hits = api.search_documents(g, "fence")["documents"]
    fence = next(h for h in hits if h["title"] == "fence.txt")
    text = api.read_document(g, fence["id"])["document"]["text"]
    assert "Dana" not in text and "555-0142" not in text and "knee surgery" not in text
    assert "called about the fence." in text
    assert api.search_documents(g, "Whitfield")["documents"] == []


def test_redact_without_the_local_model_holds_documents_back_and_says_so_only_to_the_resident(home):
    mem, b, pol, src, api, _ = home
    src.ask = None
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="summary", now=NOW)
    src.set_rules(g.id, {"files": "redact"})
    src.prepare_redactions()
    out = api.search_documents(g, "fence")
    assert out["documents"] == [] and "held back" not in json.dumps(out)
    row = mem.db.execute("SELECT uid FROM documents LIMIT 1").fetchone()
    blocked = api.read_document(g, row["uid"])
    missing = api.read_document(g, "d_doesnotexist")
    assert blocked["document"] is None and {k: v for k, v in blocked.items() if k != "_note"} == \
        {k: v for k, v in missing.items() if k != "_note"}
    reasons = [e["reason"] for e in pol.audit(g.id, limit=5)]
    assert reasons == ["no such document", "couldn't be fully redacted (no local model configured)", "2 document(s) held back"]


def test_changing_the_redaction_choices_rechecks_documents(home):
    mem, b, pol, src, api, _ = home
    g, _ = pol.add_grant("Hermes", kinds=["presence"], detail="summary", now=NOW)
    src.set_rules(g.id, {"files": "redact"})
    src.set_settings("files", config={"redact": ["contacts"]})
    src.prepare_redactions()
    fence = next(h for h in api.search_documents(g, "fence")["documents"] if h["title"] == "fence.txt")
    text = api.read_document(g, fence["id"])["document"]["text"]
    assert "Dana Whitfield" in text and "dana.w@example.com" not in text


def test_aggregate_agents_and_history_window(home):
    mem, b, pol, src, api, folder = home
    a, _ = pol.add_grant("Counter", kinds=["presence"], detail="aggregate", now=NOW)
    src.set_rules(a.id, {"files": "send"})
    assert "needs 'summary' detail" in api.search_documents(a, "fence")["error"]
    h, _ = pol.add_grant("Short", kinds=["presence"], detail="summary", history_hours=1, now=NOW)
    src.set_rules(h.id, {"files": "send"})
    mem.db.execute("UPDATE documents SET ts=?", ((NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    assert api.search_documents(h, "fence")["documents"] == []


def test_sync_updates_changes_and_drops_expired(home, tmp_path):
    mem, b, pol, src, api, folder = home
    assert src.sync()["files"].startswith("0 new")
    (folder / "trip.md").write_text("Trip moved.")
    import os
    os.utime(folder / "trip.md", None)
    src.clock = lambda: NOW + timedelta(minutes=10)
    assert src.sync()["files"].startswith("1 new")
    src.set_settings("files", config={"keep_days": 0})
    src.clock = lambda: NOW + timedelta(days=1)
    assert "2 expired" in src.sync()["files"]


def test_mcp_and_resident_routes(home):
    from vestibule.mcp_server import build_server
    mem, b, pol, src, api, folder = home
    g, token = pol.add_grant("Hermes", kinds=["presence"], detail="summary", now=NOW)
    pipe = Pipeline(mem, boundaries=b, household=Household(mem))
    c = TestClient(build_app(Bridge(pipe), boundaries=b, policy=pol))
    assert c.put(f"/api/agents/{g.id}", json={"sources": {"files": "send"}}).json()["sources"]["files"] == "send"
    assert c.put(f"/api/agents/{g.id}", json={"sources": {"files": "maybe"}, "name": "Half saved"}).status_code == 400
    assert pol.grant(g.id).name == "Hermes"                 # all of it is saved, or none of it
    assert c.put("/api/sources/gmail", json={"config": {"password": "x"}}).status_code == 400
    st = c.get("/api/sources").json()
    assert st["sources"]["files"]["documents"] == 2 and "names" in st["details"]
    agents = {x["id"]: x for x in c.get("/api/agents").json()["agents"]}
    assert agents[g.id]["sources"]["files"] == "send"
    uid = mem.db.execute("SELECT uid FROM documents WHERE ext_id='trip.md'").fetchone()["uid"]
    assert "[removed]" in c.get(f"/api/documents/{uid}/preview?agent={g.id}").json()["document"]["text"]

    server = build_server(mem, pol, stdio_token=token, api=api)
    out = asyncio.run(server.call_tool("search_documents", {"query": "flights"}))
    blocks = out[0] if isinstance(out, tuple) else out
    assert json.loads(blocks[0].text)["documents"][0]["title"] == "trip.md"
    assert c.post("/api/documents/delete-all", json={}).json()["deleted"] == 2
