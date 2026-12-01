"""The one-command Hermes connector: codes are single-use, and the installer edits Hermes's config safely."""
import os
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from vestibule.connect import ConnectCodes, hermes_script
from vestibule.memory import Memory

URL = "http://192.168.1.20:8765/mcp"
TOKEN = "vst_test-token-123"


def test_codes_are_single_use_and_expire():
    m = Memory()
    c = ConnectCodes(m)
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    code = c.issue("Hermes", TOKEN, URL, now=now)
    assert len(code) == 10 and code.isalnum()
    assert TOKEN in str(m.db.execute("SELECT token FROM connect_codes").fetchall()[0][0])
    assert c.redeem(code.lower(), now=now) == {"agent": "Hermes", "token": TOKEN, "mcp_url": URL}
    assert c.redeem(code, now=now) is None                      # used up
    assert m.db.execute("SELECT COUNT(*) FROM connect_codes").fetchone()[0] == 0  # token gone from the DB
    late = c.issue("Hermes", TOKEN, URL, now=now)
    assert c.redeem(late, now=now + timedelta(minutes=11)) is None  # expired
    assert c.redeem("NOTACODE00", now=now) is None


def run_script(tmp_path, config_text=None, with_hermes=False, hermes_ok=True):
    home = tmp_path / "home"
    (home / ".hermes").mkdir(parents=True)
    cfg = home / ".hermes" / "config.yaml"
    if config_text is not None:
        cfg.write_text(config_text)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    env = {"HOME": str(home), "PATH": f"{bindir}:/usr/bin:/bin"}
    if with_hermes:
        # A Python with PyYAML on PATH (a wrapper: this repo's path has a space, which shebangs can't hold),
        # and a fake Hermes CLI. The installer should find the YAML-capable Python and merge properly.
        py = bindir / "python3"
        py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        py.chmod(0o755)
        h = bindir / "hermes"
        h.write_text(f"#!/bin/sh\necho hermes \"$@\"\nexit {0 if hermes_ok else 1}\n")
        h.chmod(0o755)
    script = tmp_path / "connect.sh"
    script.write_text(hermes_script(URL, TOKEN))
    r = subprocess.run(["/bin/sh", str(script)], env=env, capture_output=True, text=True, timeout=30)
    return r, cfg


def entry(cfg):
    data = yaml.safe_load(cfg.read_text())
    return data, data["mcp_servers"]["vestibule"]


@pytest.mark.parametrize("with_hermes", [False, True], ids=["line-edit", "yaml-merge"])
def test_installer_adds_entry_to_new_or_existing_config(tmp_path, with_hermes):
    existing = "model: nous/qwen\nmcp_servers:\n  github:\n    command: npx\n    args: [\"gh-mcp\"]\ntoolsets:\n  - web\n"
    r, cfg = run_script(tmp_path, existing, with_hermes=with_hermes)
    assert r.returncode == 0, r.stderr
    data, hb = entry(cfg)
    assert hb == {"url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}
    assert data["mcp_servers"]["github"]["command"] == "npx" and data["model"] == "nous/qwen" and data["toolsets"] == ["web"]
    assert stat.S_IMODE(os.stat(cfg).st_mode) == 0o600
    backups = list(cfg.parent.glob("config.yaml.bak-vestibule-*"))
    assert len(backups) == 1 and backups[0].read_text() == existing
    if with_hermes:
        assert "(merged with python" in r.stdout
        assert "hermes mcp test vestibule" in r.stdout and "Connected" in r.stdout


@pytest.mark.parametrize("with_hermes", [False, True], ids=["line-edit", "yaml-merge"])
def test_installer_replaces_an_old_vestibule_entry_and_handles_empty_config(tmp_path, with_hermes):
    old = 'mcp_servers:\n  vestibule:\n    url: "http://old:8765/mcp"\n    headers:\n      Authorization: "Bearer vst_old"\n  other:\n    url: "http://x/mcp"\n'
    r, cfg = run_script(tmp_path, old, with_hermes=with_hermes)
    assert r.returncode == 0, r.stderr
    data, hb = entry(cfg)
    assert hb["url"] == URL and "vst_old" not in cfg.read_text() and data["mcp_servers"]["other"]["url"] == "http://x/mcp"
    r2, cfg2 = run_script(tmp_path / "fresh", None, with_hermes=with_hermes)
    assert r2.returncode == 0, r2.stderr and entry(cfg2)[1]["url"] == URL


def test_installer_reports_a_failed_connection(tmp_path):
    r, cfg = run_script(tmp_path, "", with_hermes=True, hermes_ok=False)
    assert r.returncode == 1 and "couldn't connect" in r.stdout
    assert entry(cfg)[1]["url"] == URL  # the entry is still written; only the test failed


def test_installer_finds_hermes_outside_the_ssh_path(tmp_path):
    """A non-interactive ssh session lacks ~/.local/bin; the installer must still find Hermes there."""
    home = tmp_path / "home"
    (home / ".hermes").mkdir(parents=True)
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    h = local_bin / "hermes"
    h.write_text("#!/bin/sh\necho hermes \"$@\"\nexit 0\n")
    h.chmod(0o755)
    script = tmp_path / "connect.sh"
    script.write_text(hermes_script(URL, TOKEN))
    r = subprocess.run(["/bin/sh", str(script)], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "hermes mcp test vestibule" in r.stdout and "Connected" in r.stdout
