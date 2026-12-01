"""When Vestibule isn't sure, it asks the resident instead of guessing."""
import io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from PIL import Image
from starlette.testclient import TestClient

from vestibule.boundaries import Boundaries
from vestibule.bridge import Bridge
from vestibule.frames import FrameStore
from vestibule.ingest import Pipeline
from vestibule.memory import Memory
from vestibule.policy import Policy
from vestibule.questions import Question, QuestionStore
from vestibule.web import build_app

NOW = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)


def jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (320, 240), (30, 30, 30)).save(out, format="JPEG")
    return out.getvalue()


def setup(tmp_path):
    m = Memory()
    m.add_camera("kitchen", "Kitchen cam", "kitchen")
    fs = FrameStore(m, tmp_path / "frames", key=Fernet.generate_key())
    return m, fs, QuestionStore(m, fs)


def wallet_question(ts=NOW):
    return Question("kitchen", ts, "object", [("computer mouse", 0.57), ("remote control", 0.44), ("wallet", 0.35)],
                    place="island", image=jpeg())


def test_a_question_keeps_its_close_up_encrypted_and_asks_once(tmp_path):
    m, fs, qs = setup(tmp_path)
    qid = qs.ask(wallet_question())
    (f,) = (tmp_path / "frames").glob("*.hbq")
    assert b"JFIF" not in f.read_bytes() and qs.image(qid)[:2] == b"\xff\xd8"
    assert qs.ask(wallet_question(NOW + timedelta(minutes=5))) is None          # same spot, same best guess: not again
    (q,) = qs.open()
    assert q["place"] == "island" and q["candidates"][0] == {"name": "computer mouse", "confidence": 0.57} and q["has_image"]
    qs.close(qid, "wallet")
    assert not qs.open() and not list((tmp_path / "frames").glob("*.hbq")) and qs.image(qid) is None


def test_questions_expire_and_follow_the_saved_pictures_setting(tmp_path):
    m, fs, qs = setup(tmp_path)
    old = qs.ask(wallet_question(NOW - timedelta(days=4)))
    assert qs.expire() == 1 and qs.get(old)["status"] == "expired" and not list((tmp_path / "frames").glob("*.hbq"))
    fs.set_settings(enabled=False)
    qid = qs.ask(wallet_question())
    # Saving off: nothing written to disk, but the close-up is still there to answer the question from
    assert not list((tmp_path / "frames").glob("*.hbq"))
    assert qs.get(qid)["has_image"] and qs.image(qid)[:2] == b"\xff\xd8"
    qs.close(qid, "wallet")
    assert qs.image(qid) is None and not qs.get(qid)["has_image"]
    assert QuestionStore(m, fs).image(qid) is None                      # a restart forgets it


def test_answering_records_the_event_and_teaches_the_camera(tmp_path):
    m, fs, qs = setup(tmp_path)
    b = Boundaries(m, ZoneInfo("America/New_York"))
    pipe = Pipeline(m, boundaries=b, frames=fs, questions=qs)
    c = TestClient(build_app(Bridge(pipe), start_bridge=False, policy=Policy(m), boundaries=b))
    qid = qs.ask(wallet_question())
    o = c.get("/api/overview").json()
    assert o["questions"] == 1
    # It's on the timeline too, where it happened, with its close-up, guesses and time, ready to answer there
    (a,) = o["asks"]
    assert a["id"] == qid and a["has_image"] and a["place"] == "island" and a["time"] and a["ts"]
    assert [x["name"] for x in a["candidates"]] == ["computer mouse", "remote control", "wallet"]
    listed = c.get("/api/questions").json()["questions"]
    assert listed[0]["id"] == qid and listed[0]["when"]
    assert c.get(f"/api/questions/{qid}/image").headers["content-type"] == "image/jpeg"
    assert c.get("/api/questions", headers={"host": "evil.example"}).status_code == 403      # this machine only
    r = c.post(f"/api/questions/{qid}/answer", json={"answer": "Wallet"}).json()
    assert r["recorded"] == "wallet appeared at island"
    o = c.get("/api/overview").json()
    assert not o["asks"] and o["events"][0]["text"] == "wallet appeared at island" and o["events"][0]["ts"] == a["ts"]
    assert [e["text"] for e in m.events()] == ["wallet appeared at island"]
    assert m.db.execute("SELECT wrong, right FROM corrections WHERE camera_id='kitchen'").fetchone()[:] == ("computer mouse", "wallet")
    assert c.post(f"/api/questions/{qid}/answer", json={"answer": "wallet"}).status_code == 404   # answered already
    # "Nothing there": closed, nothing recorded
    q2 = qs.ask(Question("kitchen", NOW, "object", [("tablet", 0.4)], place="dresser"))
    assert c.post(f"/api/questions/{q2}/answer", json={"answer": None}).json()["recorded"] is None
    assert len(m.events()) == 1 and qs.get(q2)["status"] == "dismissed"
    # Something put away in a drawer, item unseen: the answer says what it was
    q3 = qs.ask(Question("kitchen", NOW, "put_away", [], place="top drawer of the dresser"))
    r = c.post(f"/api/questions/{q3}/answer", json={"answer": "keys"}).json()
    assert r["recorded"] == "keys appeared at top drawer of the dresser (put away)"


def test_agents_have_no_way_to_questions():
    import inspect
    from vestibule import agent_api, mcp_server
    for mod in (agent_api, mcp_server):
        src = inspect.getsource(mod)
        assert "QuestionStore" not in src and ".questions" not in src and "/api/questions" not in src


def test_a_question_keeps_its_note(tmp_path):
    m, fs, qs = setup(tmp_path)
    qid = qs.ask(Question("kitchen", NOW, "object", [("laptop", 0.29), ("book", 0.41)], place="dresser",
                          meta={"note": "It may be the laptop that just left the coffee table."}))
    assert qs.get(qid)["note"] == "It may be the laptop that just left the coffee table."
    assert QuestionStore(m, fs).get(qid)["note"]          # the column survives reopening the store
