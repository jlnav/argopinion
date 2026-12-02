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
import tempfile
import time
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


def _read_fallback(*, strict: bool = False) -> dict[str, str]:
    try:
        path = _fallback_path()
    except Exception as exc:
        if strict:
            raise ValueError("Cannot resolve secrets fallback file path") from exc
        log.warning("Cannot resolve secrets fallback file path; ignoring it")
        return {}
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        if strict:
            raise ValueError(f"Cannot stat secrets file {path}; credentials may still be present") from exc
        log.warning("Ignoring %s: cannot stat it (%s); credentials in it are NOT available", path, exc)
        return {}
    if not stat.S_ISREG(st.st_mode):
        if strict:
            raise ValueError(f"Secrets path {path} is not a regular file")
        log.warning("Ignoring %s: not a regular file; credentials in it are NOT available", path)
        return {}
    mode = stat.S_IMODE(st.st_mode)
    if mode != 0o600:
        if strict:
            raise ValueError(f"Secrets file {path} has insecure permissions {mode:04o} (expected 0600)")
        log.warning(
            "Ignoring %s: insecure permissions %04o (expected 0600); credentials in it are NOT available - fix with 'chmod 600 %s' or delete it",
            path, mode, path,
        )
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as exc:
        if strict:
            raise ValueError(f"Cannot read secrets file {path}; credentials may still be present") from exc
        log.warning("Ignoring %s: cannot read it (%s: %s); credentials in it are NOT available", path, type(exc).__name__, exc)
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _write_fallback(data: dict[str, str]) -> Path:
    path = _fallback_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass  # best effort; only tightens permissions of the dir holding secrets
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")  # unique name, O_EXCL
    tmp: str | None = tmp_path
    fd_open = True
    try:
        os.fchmod(fd, 0o600)  # tighten BEFORE writing any secret bytes
        fh = os.fdopen(fd, "w", encoding="utf-8")
        fd_open = False
        with fh:
            for k, v in sorted(data.items()):
                fh.write(f"{k}={v}\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        tmp = None  # consumed by os.replace; nothing to clean up
        try:
            dirfd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        except OSError:
            pass  # best-effort directory fsync (not supported on every filesystem)
    except BaseException:
        if fd_open:
            os.close(fd)
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)
        raise
    return path


def _check_fallback_secure(path: Path) -> None:
    """Raise ValueError if the fallback file exists but is not a 0600 regular file.

    Used before any operation that would otherwise silently drop or rewrite
    credentials held in an unreadable/insecure file.
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ValueError(
            f"Cannot verify secrets file {path} ({exc}); it may still contain credentials. "
            f"Fix its permissions (chmod 600 {path}) or delete it manually."
        ) from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(
            f"Secrets path {path} exists but is not a regular file; it may still contain "
            "credentials. Inspect and remove it manually."
        )
    mode = stat.S_IMODE(st.st_mode)
    if mode != 0o600:
        raise ValueError(
            f"Secrets file {path} has insecure permissions {mode:04o} (expected 0600); "
            f"it may still contain credentials. Run 'chmod 600 {path}' or delete it manually."
        )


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
    """Store in keyring; on failure fall back to a chmod-600 secrets.env with a warning.

    Raises ValueError if the fallback file exists but is not a 0600 regular
    file (it may still hold credentials) — fix it (chmod 600) or delete it manually.
    """
    try:
        import keyring

        keyring.set_password(SERVICE, provider, api_key)
        return
    except Exception as exc:  # noqa: BLE001
        log.warning("Keyring unavailable (%s); storing %s key in fallback file", type(exc).__name__, provider)
    try:
        fb_path = _fallback_path()
    except Exception as exc:
        raise ValueError(f"Cannot resolve fallback secrets path to store {provider!r}: {exc}") from exc
    _check_fallback_secure(fb_path)  # raises before we could drop existing keys
    data = _read_fallback(strict=True)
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
    except Exception as exc:
        raise ValueError(f"Cannot resolve fallback secrets path to delete {provider!r}: {exc}") from exc
    # File exists: refuse to touch it unless it is a 0600 regular file. It may
    # still hold the key, so silently doing nothing is not acceptable.
    _check_fallback_secure(path)
    data = _read_fallback(strict=True)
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
            from alcf_tokens.auth import ServiceName, get_access_token

            token = get_access_token(ServiceName.inference)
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


_INFERENCE_RESOURCE_SERVER = "681c10cc-f684-4540-bcd7-0b4df3bc26ef"


def alcf_token_stored() -> bool | None:
    """Best-effort, offline check: is an ALCF credential likely to work?

    Returns True when an explicit credential is configured (keyring/fallback/env var,
    same chain as :func:`resolve_token`) or when alcf-tokens holds an inference token
    (a refresh token, or an access token that has not expired). Returns False when we
    can positively tell there is none; None only when even the check itself fails.
    Performs no network I/O.
    """
    try:
        if get_key("alcf"):
            return True
    except Exception as exc:  # noqa: BLE001 - unreadable keyring: fall through to storage check
        log.debug("get_key(alcf) failed, trying alcf-tokens storage: %s", exc)
    try:
        import alcf_tokens.auth as _auth

        app = _auth.build_user_app(_auth.ServiceName.inference)
        storage = app.token_storage.token_storage
        data = storage.get_token_data_by_resource_server()
    except Exception:  # noqa: BLE001 - any failure means "unknown", not "logged out"
        return None
    if not isinstance(data, dict):
        return None
    token = data.get(_INFERENCE_RESOURCE_SERVER)
    if token is None:
        return False
    if getattr(token, "refresh_token", None):
        return True  # globus refreshes the access token on next use
    expires = getattr(token, "expires_at_seconds", None)
    if isinstance(expires, (int, float)):
        return expires > time.time()
    return True
