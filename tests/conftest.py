import sys
import types

import pytest


class _MemKeyring:
    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, user):
        return self.store.get((service, user))

    def set_password(self, service, user, pw):
        self.store[(service, user)] = pw

    def delete_password(self, service, user):
        self.store.pop((service, user), None)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ARGOPINION_HOME", str(home / ".argopinion-root"))
    for var in ("ANLAI_ASKSAGE_API_KEY", "ANLAI_ALCF_API_KEY", "ANLAI_ALCF_TOKEN", "ALCF_TOKEN",
                "ALCF_INFERENCE_TOKEN", "ALCF_INFERENCE_API_KEY", "ASKSAGE_API_KEY", "ANLAI_ARGO_USER",
                "ANLAI_AA_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    return home


@pytest.fixture(autouse=True)
def mem_keyring(monkeypatch):
    kr = _MemKeyring()
    mod = types.ModuleType("keyring")
    mod.get_password = kr.get_password
    mod.set_password = kr.set_password
    mod.delete_password = kr.delete_password
    errors = types.ModuleType("keyring.errors")

    class PasswordDeleteError(Exception):
        pass

    errors.PasswordDeleteError = PasswordDeleteError
    mod.errors = errors
    monkeypatch.setitem(sys.modules, "keyring", mod)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)
    return kr
