"""Homebase became Vestibule: an install from before the rename keeps its data, secrets and saved frames."""
import json

from vestibule import names, secrets
from vestibule.frames import _load_or_make_key


def test_old_settings_folder_and_database_still_work(tmp_path, monkeypatch):
    for k in ("VESTIBULE_SECRETS", "HOMEBASE_SECRETS", "VESTIBULE_DB", "HOMEBASE_DB"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(names.Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    assert names.home_dir() == tmp_path / ".vestibule" and names.default_db() == str(tmp_path / ".vestibule" / "vestibule.db")
    (tmp_path / ".homebase").mkdir()
    (tmp_path / "homebase.db").write_text("")
    assert names.home_dir() == tmp_path / ".homebase" and names.default_db() == "homebase.db"
    assert secrets.path() == tmp_path / ".homebase" / "secrets.json"
    (tmp_path / ".vestibule").mkdir()
    (tmp_path / "vestibule.db").write_text("")
    assert names.home_dir() == tmp_path / ".vestibule" and names.default_db() == "vestibule.db"
    monkeypatch.setenv("HOMEBASE_DB", "/x/old.db")
    assert names.env("DB") == "/x/old.db"
    monkeypatch.setenv("VESTIBULE_DB", "/x/new.db")
    assert names.env("DB") == "/x/new.db"  # the new name wins


def test_frame_key_saved_before_the_rename_is_reused(tmp_path, monkeypatch):
    f = tmp_path / "secrets.json"
    f.write_text(json.dumps({"HOMEBASE_FRAME_KEY": {"user": "", "password": "old-key"}}))
    monkeypatch.setenv("VESTIBULE_SECRETS", str(f))
    assert _load_or_make_key() == b"old-key"  # frames saved under Homebase stay readable
