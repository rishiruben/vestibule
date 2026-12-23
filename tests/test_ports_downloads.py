"""Ports that are already taken, and the two downloads the app can fetch."""
import hashlib
import io
import socket
import tarfile
import time

import pytest

from vestibule import downloads, ports
from vestibule.memory import Memory


def test_a_taken_port_is_skipped_and_the_choice_is_remembered():
    m = Memory()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); s.listen()
        busy = s.getsockname()[1]
        assert not ports.free(busy, "127.0.0.1")
        with pytest.raises(SystemExit):
            ports.pick(m, "agents", 8765, asked=busy)
        got = ports.pick(m, "agents", busy, host="127.0.0.1")
        assert got != busy and m.get_meta("ports") == {"agents": got}
    assert ports.pick(m, "agents", busy, host="127.0.0.1") == got          # the same one next time, though the usual one is free again


def test_two_parts_never_get_the_same_port():
    m = Memory()
    a = ports.pick(m, "app", 18480, host="127.0.0.1")
    assert ports.pick(m, "agents", 18480, host="127.0.0.1", avoid=(a,)) != a


def fake_npm(good=True):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in downloads.NPM_FILES:
            data = f"// {name}".encode()
            info = tarfile.TarInfo(name); info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def net(tmp_path, monkeypatch):
    import base64
    tgz, model = fake_npm(), b"model"
    monkeypatch.setattr(downloads, "VENDOR", tmp_path / "vendor")
    monkeypatch.setattr(downloads, "NPM_SHA512", base64.b64encode(hashlib.sha512(tgz).digest()).decode())
    monkeypatch.setattr(downloads, "MODEL_SHA256", hashlib.sha256(model).hexdigest())
    served = {downloads.NPM_URL: tgz, downloads.MODEL_URL: model}

    def fetch(url, report=None, timeout=0):
        report and report(len(served[url]))
        return served[url]
    monkeypatch.setattr(downloads, "fetch", fetch)
    return served


def wait(d, what):
    for _ in range(200):
        st = d.state()[what]
        if not st["busy"]:
            return st
        time.sleep(0.01)
    raise AssertionError("still busy")


def test_the_pose_model_is_fetched_once_and_checked(net):
    d = downloads.Downloads()
    assert d.state()["pose"]["ready"] is False
    d.start("pose")
    st = wait(d, "pose")
    assert st["ready"] and not st["error"] and (downloads.VENDOR / "wasm/vision_wasm_internal.wasm").exists()
    with pytest.raises(ValueError):
        d.start("anything else")


def test_a_file_that_is_not_the_expected_one_is_never_used(net):
    net[downloads.MODEL_URL] = b"something else"
    d = downloads.Downloads()
    d.start("pose")
    st = wait(d, "pose")
    assert "isn't the one" in st["error"] and not st["ready"] and not downloads.pose_ready()
