"""Central config + paths + settings for argopinion.

Spec (see README):
- ``argopinion`` opens a NiceGUI dashboard on http://127.0.0.1:7777
- The app keeps a registry of every harness/config it manages at
  ``~/.argopinion/harnesses.toml`` ("Scan for Harnesses" / "Sync All" log).
- Model catalog cache: ``~/.cache/argopinion/catalog.json`` (15-min TTL —
  "new models" checks are cached and never overwrite without preview + backup).
- Artificial Analysis chart data cached daily alongside the catalog.
- LiteLLM translation proxy runs on localhost:4000, started/stopped via
  ``argopinion proxy start|stop`` or the UI toggle; its config is generated from
  the currently-connected backends (see services/proxy.py).

Directory layout (XDG):
    ~/.config/argopinion/   non-secret settings (config.toml) + LiteLLM proxy config
    ~/.cache/argopinion/    catalog.json + artificialanalysis.json caches
    ~/.local/state/argopinion/  logs / sync journal
    ~/.argopinion/harnesses.toml   managed-harness registry (per README)

If ``ARGOPINION_HOME`` is set, everything lives under it instead:
    $ARGOPINION_HOME/{config,cache,state}/ and $ARGOPINION_HOME/harnesses.toml

All paths are resolved lazily at call time; nothing is created at import.

Secrets are NOT stored here — see utils/secrets.py (OS keychain via keyring).
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w

APP_NAME = "argopinion"


class ConfigError(Exception):
    """Configuration is invalid (unparseable file, unknown values, ...).

    The message names the offending file (when known) and the reason.
    """


def _known_alcf_clusters() -> tuple[str, ...]:
    """Canonical ALCF cluster names.

    Prefers providers/alcf.py (single source of truth) via a lazy import so
    importing config never hard-depends on the providers package (import-cycle
    and missing ``requests`` risks). Falls back to the built-in default tuple.
    """
    try:
        from .providers.alcf import ALCF_CLUSTERS

        names = tuple(ALCF_CLUSTERS)
        if names:
            return names
    except Exception:  # noqa: BLE001, S110 - providers unavailable/broken; use built-in default
        pass
    return tuple(DEFAULT_ALCF_CLUSTERS)

# --- Networking (README: dashboard on 7777, LiteLLM proxy on 4000) ---------
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7777
PROXY_HOST = "127.0.0.1"
PROXY_PORT = 4000

# --- Cache TTLs -------------------------------------------------------------
CATALOG_TTL_SECONDS = 60 * 15          # README: new-model checks cached 15 min
ARTIFICIAL_ANALYSIS_TTL_SECONDS = 60 * 60 * 24  # README: Artificial Analysis charts daily


DEFAULT_ALCF_CLUSTERS = ("sophia", "metis", "minerva", "tara")
DEFAULT_ENABLED_PROVIDERS = ("argo", "asksage", "alcf")


# --- Paths (lazy; honor ARGOPINION_HOME) -------------------------------------
def _override_root() -> Path | None:
    root = os.environ.get("ARGOPINION_HOME")
    return Path(root).expanduser() if root else None


def _ensure(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def config_dir() -> Path:
    root = _override_root()
    path = root / "config" if root else Path.home() / ".config" / APP_NAME
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        # Best effort: it may live on a filesystem without chmod. It can hold
        # secrets.env, so tighten when we can, but never fail config loads.
        pass
    return path


def cache_dir() -> Path:
    root = _override_root()
    return _ensure(root / "cache" if root else Path.home() / ".cache" / APP_NAME)


def state_dir() -> Path:
    root = _override_root()
    return _ensure(root / "state" if root else Path.home() / ".local" / "state" / APP_NAME)


def app_home() -> Path:
    """README-specified ~/.argopinion root (harness registry lives here)."""
    root = _override_root()
    return _ensure(root if root else Path.home() / ".argopinion")


def config_file() -> Path:
    return config_dir() / "config.toml"


def catalog_cache() -> Path:
    """Normalized models + status."""
    return cache_dir() / "catalog.json"


def artificial_analysis_cache() -> Path:
    """Daily benchmark/pricing pull."""
    return cache_dir() / "artificialanalysis.json"


def harness_registry() -> Path:
    """README: log of managed harnesses."""
    return app_home() / "harnesses.toml"


def litellm_config() -> Path:
    """Generated from connected backends."""
    return config_dir() / "litellm.yaml"


def secret_fallback_file() -> Path:
    """0600, only used if keyring is unavailable."""
    return config_dir() / "secrets.env"


# --- Settings ----------------------------------------------------------------
@dataclass
class Settings:
    """Non-secret user settings. Never store API keys here."""

    argo_username: str | None = None
    alcf_clusters: list[str] = field(default_factory=lambda: list(DEFAULT_ALCF_CLUSTERS))
    enabled_providers: list[str] = field(default_factory=lambda: list(DEFAULT_ENABLED_PROVIDERS))
    extra: dict[str, Any] = field(default_factory=dict)

    _KNOWN = ("argo_username", "alcf_clusters", "enabled_providers")

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, source: str | None = None) -> Settings:
        s = cls()
        where = source or "settings"
        if isinstance(data.get("argo_username"), str):
            s.argo_username = data["argo_username"]
        for key in ("alcf_clusters", "enabled_providers"):
            val = data.get(key)
            if isinstance(val, list):
                setattr(s, key, [str(v) for v in val])
        known = _known_alcf_clusters()
        unknown = sorted({c for c in s.alcf_clusters if c not in known})
        if unknown:
            raise ConfigError(
                f"Unknown ALCF cluster(s) {', '.join(unknown)} in {where}; "
                f"valid clusters: {', '.join(sorted(known))}"
            )
        s.extra = {k: v for k, v in data.items() if k not in cls._KNOWN}
        return s

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {k: v for k, v in self.extra.items() if v is not None}
        if self.argo_username is not None:
            out["argo_username"] = self.argo_username
        out["alcf_clusters"] = list(self.alcf_clusters)
        out["enabled_providers"] = list(self.enabled_providers)
        return out


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_settings() -> Settings:
    """Load settings from config_file(); defaults if missing.

    Raises ConfigError (naming the file) if the file exists but cannot be
    parsed, or contains unknown values.
    """
    path = config_file()
    if not path.exists():
        return Settings()
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in config file {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"Config file {path} is not valid UTF-8: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read config file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Config file {path} must contain a TOML table at the top level")
    return Settings.from_dict(data, source=str(path))


def save_settings(settings: Settings) -> Path:
    """Atomically write settings to config_file() (unknown keys preserved)."""
    path = config_file()
    _atomic_write_bytes(path, tomli_w.dumps(settings.to_dict()).encode("utf-8"))
    return path
