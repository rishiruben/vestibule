"""Keep every test away from the real home folder.

Vestibule keeps secrets, saved frames and the default database under ~/.vestibule (or ~/.homebase).
Tests get a throwaway home instead, so nothing they do can read or delete the household's data.
"""
import pytest


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    for prefix in ("VESTIBULE_", "HOMEBASE_"):
        for name in ("SECRETS", "DB"):
            monkeypatch.delenv(prefix + name, raising=False)
