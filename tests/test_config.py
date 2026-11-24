import importlib
import os
import stat

import pytest

from argopinion import config

ALL_CLUSTERS = ["sophia", "metis", "minerva", "tara"]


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



def test_config_dir_mode_0700(isolated_home):
    d = config.config_dir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_config_dir_tightened_when_preexisting(isolated_home):
    root = os.environ["ARGOPINION_HOME"]
    pre = os.path.join(root, "config")
    os.makedirs(pre, mode=0o755)
    os.chmod(pre, 0o755)
    d = config.config_dir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_corrupt_config_toml_error_names_file():
    path = config.config_file()
    path.write_text("this is = = not toml [[[\n")
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_settings()
    msg = str(excinfo.value)
    assert str(path) in msg
    assert "TOML" in msg or "toml" in msg


def test_unknown_alcf_cluster_rejected_at_load():
    path = config.config_file()
    path.write_text('alcf_clusters = ["sophia", "bogus"]\n')
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_settings()
    msg = str(excinfo.value)
    assert "bogus" in msg
    assert str(path) in msg
    for valid in ALL_CLUSTERS:
        assert valid in msg


def test_unknown_alcf_cluster_rejected_from_dict():
    with pytest.raises(config.ConfigError) as excinfo:
        config.Settings.from_dict({"alcf_clusters": ["sophia", "fakename"]})
    msg = str(excinfo.value)
    assert "fakename" in msg
    for valid in ALL_CLUSTERS:
        assert valid in msg


@pytest.mark.parametrize("cluster", ALL_CLUSTERS)
def test_valid_alcf_cluster_accepted(cluster):
    path = config.config_file()
    path.write_text(f'alcf_clusters = ["{cluster}"]\n')
    s = config.load_settings()
    assert s.alcf_clusters == [cluster]


def test_all_default_clusters_accepted():
    s = config.Settings.from_dict({"alcf_clusters": list(ALL_CLUSTERS)})
    assert s.alcf_clusters == ALL_CLUSTERS
