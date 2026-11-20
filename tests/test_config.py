import importlib
import os

from argopinion import config


def test_import_creates_no_files(isolated_home):
    root = os.environ["ARGOPINION_HOME"]
    importlib.reload(config)
    assert not os.path.exists(root)
    assert list(isolated_home.iterdir()) == []


def test_argopinion_home_honored(isolated_home):
    root = config._override_root()
    assert config.config_file().parent == root / "config"
    assert config.catalog_cache().parent == root / "cache"
    assert config.harness_registry() == root / "harnesses.toml"


def test_xdg_default(isolated_home, monkeypatch):
    monkeypatch.delenv("ARGOPINION_HOME")
    assert config.harness_registry() == isolated_home / ".argopinion" / "harnesses.toml"
    assert config.config_file() == isolated_home / ".config" / "argopinion" / "config.toml"


def test_settings_defaults_when_missing():
    s = config.load_settings()
    assert s.argo_username is None
    assert s.alcf_clusters == ["sophia", "metis", "minerva", "tara"]


def test_settings_round_trip_preserves_unknown():
    path = config.config_file()
    path.write_text('argo_username = "alice"\nfuture_key = 3\n[nested]\na = "b"\n')
    s = config.load_settings()
    assert s.argo_username == "alice"
    assert s.extra == {"future_key": 3, "nested": {"a": "b"}}
    s.alcf_clusters = ["sophia"]
    config.save_settings(s)
    s2 = config.load_settings()
    assert s2.alcf_clusters == ["sophia"]
    assert s2.extra == s.extra
    assert s2.argo_username == "alice"
