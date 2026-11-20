"""Secret storage — thin wrapper over keyring with graceful fallback.

Lookup order for ``get_key(provider)``:
1. OS keychain via ``keyring`` (service ``argopinion``, username = provider name)
2. Fallback file ``secrets.env`` (``KEY=VALUE`` lines, key = provider name). It is
   ignored (with a warning) unless its mode is exactly 0600.
3. Environment variables (see ``ENV_VARS``; default ``ANLAI_<P>_API_KEY``) for CI.

Secret values are never logged.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path
from typing import Literal

log = logging.getLogger(__name__)

SERVICE = "argopinion"

ENV_VARS: dict[str, list[str]] = {
    "asksage": ["ANLAI_ASKSAGE_API_KEY", "ASKSAGE_API_KEY"],
    "alcf": ["ANLAI_ALCF_TOKEN", "ALCF_TOKEN", "ALCF_INFERENCE_TOKEN", "ALCF_INFERENCE_API_KEY"],
    "argo": ["ANLAI_ARGO_USER"],
}

_PROVIDER_CLASSES = {
    "asksage": "AskSageProvider",
    "alcf": "AlcfProvider",
    "argo": "ArgoProvider",
}


def env_vars_for(provider: str) -> list[str]:
    return ENV_VARS.get(provider, [f"ANLAI_{provider.upper()}_API_KEY"])


# --------------------------------------------------------------------------- helpers


def _fallback_path() -> Path:
    from ..config import secret_fallback_file

    return Path(secret_fallback_file())


def _argo_username_from_settings() -> str | None:
    try:
        from ..config import load_settings

        return getattr(load_settings(), "argo_username", None) or None
    except Exception:  # noqa: BLE001 - settings are optional here
        return None


def _read_fallback() -> dict[str, str]:
    try:
        path = _fallback_path()
    except Exception:  # noqa: BLE001
        return {}
    if not path.is_file():
        return {}
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != 0o600:
        log.warning("Ignoring %s: insecure permissions %o (expected 600)", path, mode)
        return {}
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _write_fallback(data: dict[str, str]) -> Path:
    path = _fallback_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        for k, v in sorted(data.items()):
            fh.write(f"{k}={v}\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    return path


def _keyring_get(provider: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(SERVICE, provider) or None
    except Exception:  # noqa: BLE001 - any keyring failure → skip
        return None


# --------------------------------------------------------------------------- public API


def get_key(provider: str) -> str | None:
    """keyring → secrets.env (0600 only) → env vars."""
    value = _keyring_get(provider)
    if value:
        return value
    value = _read_fallback().get(provider)
    if value:
        return value
    for var in env_vars_for(provider):
        value = os.getenv(var)
        if value:
            return value
    return None


def set_key(provider: str, api_key: str) -> None:
    """Store in keyring; on failure fall back to a chmod-600 secrets.env with a warning."""
    try:
        import keyring

        keyring.set_password(SERVICE, provider, api_key)
        return
    except Exception as exc:  # noqa: BLE001
        log.warning("Keyring unavailable (%s); storing %s key in fallback file", type(exc).__name__, provider)
    data = _read_fallback()
    data[provider] = api_key
    path = _write_fallback(data)
    log.warning("Secret for %s stored in plaintext fallback file %s (mode 600)", provider, path)


def delete_key(provider: str) -> None:
    """Remove from keyring and fallback file. Idempotent."""
    try:
        import keyring

        keyring.delete_password(SERVICE, provider)
    except Exception:  # noqa: BLE001, S110 - missing entry / no backend
        pass
    try:
        path = _fallback_path()
    except Exception:  # noqa: BLE001
        return
    if path.is_file():
        data = _read_fallback()
        if provider in data:
            del data[provider]
            _write_fallback(data)


def resolve_token(provider: Literal["argo", "asksage", "alcf"]) -> str | None:
    """Resolve the credential used to talk to a backend."""
    if provider == "argo":
        return _argo_username_from_settings() or os.getenv("ANLAI_ARGO_USER") or None
    if provider == "asksage":
        return get_key("asksage")
    if provider == "alcf":
        try:
            from alcf_tokens.auth import get_access_token

            token = get_access_token("inference")
            if token:
                return str(token)
        except Exception:  # noqa: BLE001, S110 - alcf_tokens optional / not authenticated
            pass
        return get_key("alcf")
    return get_key(provider)


def validate_key(provider: str, api_key: str) -> bool:
    """Delegate to the provider's validate_key()."""
    cls_name = _PROVIDER_CLASSES.get(provider)
    if cls_name is None:
        return False
    try:
        from .. import providers

        cls = getattr(providers, cls_name, None)
        if cls is None:
            import importlib

            cls = getattr(importlib.import_module(f"..providers.{provider}", __package__), cls_name)
        return bool(cls(api_key=api_key).validate_key(api_key))
    except (ImportError, AttributeError, NotImplementedError):
        return False
