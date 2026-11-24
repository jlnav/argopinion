import os
import stat
import sys
import types
from pathlib import Path

import pytest

from argopinion.utils import secrets


@pytest.fixture
def fallback(tmp_path, monkeypatch):
    path = tmp_path / "cfg" / "secrets.env"
    monkeypatch.setattr(secrets, "_fallback_path", lambda: path)
    monkeypatch.setattr(secrets, "_argo_username_from_settings", lambda: None)
    return path


def _write(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.chmod(path, mode)


def test_keyring_takes_precedence(fallback, mem_keyring, monkeypatch):
    _write(fallback, "asksage=from-file\n")
    monkeypatch.setenv("ANLAI_ASKSAGE_API_KEY", "from-env")
    mem_keyring.set_password("argopinion", "asksage", "from-keyring")
    assert secrets.get_key("asksage") == "from-keyring"


def test_fallback_file_before_env(fallback, monkeypatch):
    _write(fallback, "# comment\nasksage=from-file\n")
    monkeypatch.setenv("ANLAI_ASKSAGE_API_KEY", "from-env")
    assert secrets.get_key("asksage") == "from-file"


def test_env_fallback(fallback, monkeypatch):
    monkeypatch.setenv("ASKSAGE_API_KEY", "env2")
    assert secrets.get_key("asksage") == "env2"
    monkeypatch.setenv("ANLAI_FOO_API_KEY", "foo")
    assert secrets.get_key("foo") == "foo"
    assert secrets.get_key("bar") is None


def test_insecure_fallback_file_ignored(fallback, monkeypatch, caplog):
    _write(fallback, "asksage=from-file\n", mode=0o644)
    with caplog.at_level("WARNING"):
        assert secrets.get_key("asksage") is None
    assert "insecure" in caplog.text
    assert "from-file" not in caplog.text


def test_keyring_error_skipped(fallback, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no backend")

    monkeypatch.setattr(sys.modules["keyring"], "get_password", boom)
    monkeypatch.setenv("ANLAI_ASKSAGE_API_KEY", "env")
    assert secrets.get_key("asksage") == "env"


def test_set_key_uses_keyring(fallback, mem_keyring):
    secrets.set_key("asksage", "s3cret")
    assert mem_keyring.get_password("argopinion", "asksage") == "s3cret"
    assert not fallback.exists()


def test_set_key_falls_back_when_keyring_raises(fallback, monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("no backend")

    kr = sys.modules["keyring"]
    monkeypatch.setattr(kr, "set_password", boom)
    monkeypatch.setattr(kr, "get_password", boom)
    with caplog.at_level("WARNING"):
        secrets.set_key("asksage", "s3cret")
        secrets.set_key("alcf", "tok")
    assert stat.S_IMODE(fallback.stat().st_mode) == 0o600
    assert secrets.get_key("asksage") == "s3cret"
    assert secrets.get_key("alcf") == "tok"
    assert "s3cret" not in caplog.text
    assert "fallback" in caplog.text


def test_delete_key_idempotent(fallback, mem_keyring):
    mem_keyring.set_password("argopinion", "asksage", "k")
    _write(fallback, "asksage=f\nalcf=a\n")
    secrets.delete_key("asksage")
    secrets.delete_key("asksage")
    assert mem_keyring.get_password("argopinion", "asksage") is None
    assert "asksage" not in fallback.read_text()
    assert secrets.get_key("alcf") == "a"
    secrets.delete_key("never-set")


def test_resolve_token_argo(fallback, monkeypatch):
    assert secrets.resolve_token("argo") is None
    monkeypatch.setenv("ANLAI_ARGO_USER", "envuser")
    assert secrets.resolve_token("argo") == "envuser"
    monkeypatch.setattr(secrets, "_argo_username_from_settings", lambda: "cfguser")
    assert secrets.resolve_token("argo") == "cfguser"


def test_resolve_token_asksage(fallback, mem_keyring):
    assert secrets.resolve_token("asksage") is None
    mem_keyring.set_password("argopinion", "asksage", "k")
    assert secrets.resolve_token("asksage") == "k"


def test_resolve_token_alcf_without_alcf_tokens(fallback, monkeypatch):
    monkeypatch.setitem(sys.modules, "alcf_tokens", None)
    monkeypatch.setitem(sys.modules, "alcf_tokens.auth", None)
    assert secrets.resolve_token("alcf") is None
    monkeypatch.setenv("ALCF_TOKEN", "envtok")
    assert secrets.resolve_token("alcf") == "envtok"


def test_resolve_token_alcf_with_alcf_tokens(fallback, monkeypatch):
    pkg = types.ModuleType("alcf_tokens")
    auth = types.ModuleType("alcf_tokens.auth")
    auth.get_access_token = lambda kind: f"globus-{kind}"
    pkg.auth = auth
    monkeypatch.setitem(sys.modules, "alcf_tokens", pkg)
    monkeypatch.setitem(sys.modules, "alcf_tokens.auth", auth)
    monkeypatch.setenv("ALCF_TOKEN", "envtok")
    assert secrets.resolve_token("alcf") == "globus-inference"


def test_resolve_token_alcf_tokens_raises(fallback, monkeypatch, mem_keyring):
    auth = types.ModuleType("alcf_tokens.auth")

    def boom(kind):
        raise RuntimeError("not authenticated")

    auth.get_access_token = boom
    pkg = types.ModuleType("alcf_tokens")
    pkg.auth = auth
    monkeypatch.setitem(sys.modules, "alcf_tokens", pkg)
    monkeypatch.setitem(sys.modules, "alcf_tokens.auth", auth)
    mem_keyring.set_password("argopinion", "alcf", "kr")
    assert secrets.resolve_token("alcf") == "kr"


def test_validate_key_unknown_provider():
    assert secrets.validate_key("nope", "k") is False



def test_set_key_fallback_file_mode_0600_and_dir_0700(fallback, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no backend")

    kr = sys.modules["keyring"]
    monkeypatch.setattr(kr, "set_password", boom)
    monkeypatch.setattr(kr, "get_password", boom)
    secrets.set_key("asksage", "s3cret")
    assert stat.S_IMODE(fallback.stat().st_mode) == 0o600
    assert stat.S_IMODE(fallback.parent.stat().st_mode) == 0o700


def test_writes_leave_no_tmp_debris(fallback, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no backend")

    kr = sys.modules["keyring"]
    monkeypatch.setattr(kr, "set_password", boom)
    monkeypatch.setattr(kr, "get_password", boom)
    secrets.set_key("asksage", "one")
    secrets.set_key("alcf", "two")
    leftovers = [p.name for p in fallback.parent.iterdir() if p.name != "secrets.env"]
    assert leftovers == []
    assert not (fallback.parent / "secrets.env.tmp").exists()
    body = fallback.read_text()
    assert "asksage=one" in body
    assert "alcf=two" in body


def test_delete_key_insecure_fallback_raises(fallback, mem_keyring):
    _write(fallback, "asksage=from-file\n", mode=0o644)
    with pytest.raises(ValueError) as excinfo:
        secrets.delete_key("asksage")
    msg = str(excinfo.value)
    assert str(fallback) in msg
    assert "may still contain" in msg
    # File left untouched: the key may still be in it
    assert "asksage=from-file" in fallback.read_text()


def test_unreadable_fallback_file_warns_not_silent(fallback, monkeypatch, caplog):
    _write(fallback, "asksage=from-file\n", mode=0o600)
    real_read_text = Path.read_text

    def deny(self, *args, **kwargs):
        if self == fallback:
            raise PermissionError("denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    with caplog.at_level("WARNING"):
        assert secrets.get_key("asksage") is None
    assert str(fallback) in caplog.text
    assert "cannot read" in caplog.text
    assert "from-file" not in caplog.text
