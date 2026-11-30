"""Non-interactive provider connection operations shared by the CLI and UI.

These functions never prompt or print. They report structured results and leave
secrets in the usual places (config.toml for the non-secret Argo username,
OS keychain / fallback file for AskSage, alcf-tokens for ALCF).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .. import config
from ..providers import ProviderError
from ..providers import alcf as alcf_provider
from ..providers import argo as argo_provider
from ..providers import asksage as asksage_provider
from ..utils import secrets


@dataclass(frozen=True)
class ConnectResult:
    provider: str
    ok: bool
    message: str
    reachable: bool | None = None


def enable_provider(settings: config.Settings, name: str) -> None:
    if name not in settings.enabled_providers:
        settings.enabled_providers.append(name)


def connect_argo(username: str | None = None) -> ConnectResult:
    username = (username or os.environ.get("USER") or "").strip()
    if not username:
        return ConnectResult("argo", False, "ANL username is required.")
    provider = argo_provider.ArgoProvider(username=username)
    try:
        ok: bool | None = provider.validate_key()
    except ProviderError as e:
        ok = None
        warning = str(e)
    else:
        warning = None
        if ok is False:
            status = provider.status()
            if not status.reachable:
                ok = None
                warning = status.error or "Argo unreachable"
            elif status.authenticated:
                # Some gateways return an empty /models body but are usable.
                ok = True
    if ok is False:
        return ConnectResult("argo", False, "Argo rejected that username.", reachable=True)
    settings = config.load_settings()
    settings.argo_username = username
    enable_provider(settings, "argo")
    config.save_settings(settings)
    if ok is None:
        return ConnectResult("argo", True, f"Argo was unreachable; saved username {username} anyway.", reachable=False)
    if warning:
        return ConnectResult("argo", True, f"Saved username {username} ({warning}).", reachable=True)
    return ConnectResult("argo", True, f"Connected to Argo as {username}.", reachable=True)


def connect_asksage(api_key: str) -> ConnectResult:
    key = (api_key or "").strip()
    if not key:
        return ConnectResult("asksage", False, "AskSage API key is required.")
    try:
        ok = asksage_provider.AskSageProvider(api_key=key).validate_key(key)
    except ProviderError as e:
        return ConnectResult("asksage", False, f"Could not validate key: {e}")
    if not ok:
        return ConnectResult("asksage", False, "AskSage rejected that API key.", reachable=True)
    secrets.set_key("asksage", key)
    settings = config.load_settings()
    enable_provider(settings, "asksage")
    config.save_settings(settings)
    return ConnectResult("asksage", True, "AskSage key validated and stored securely.", reachable=True)


def connect_alcf(cluster: str | None = None) -> ConnectResult:
    token = secrets.resolve_token("alcf")
    if not token:
        return ConnectResult(
            "alcf",
            False,
            "No ALCF inference token found. Run `alcf-tokens login` in a terminal, then try again. "
            "Verify with `alcf-tokens test-token inference`.",
        )
    clusters = [cluster] if cluster else list(config.DEFAULT_ALCF_CLUSTERS)
    unknown = sorted(set(clusters) - set(alcf_provider.ALCF_CLUSTERS))
    if unknown:
        return ConnectResult("alcf", False, f"Unknown ALCF cluster(s): {', '.join(unknown)}.")
    try:
        ok = alcf_provider.AlcfProvider(api_key=token, clusters=clusters).validate_key(token)
    except ProviderError as e:
        ok = None
        warning = str(e)
    else:
        warning = None
    if ok is False:
        return ConnectResult("alcf", False, "ALCF rejected the token; run `alcf-tokens login` to re-authenticate.", reachable=True)
    settings = config.load_settings()
    settings.alcf_clusters = clusters
    enable_provider(settings, "alcf")
    config.save_settings(settings)
    if ok is None:
        return ConnectResult("alcf", True, f"ALCF was unreachable; saved clusters anyway ({', '.join(clusters)}). {warning or ''}".strip(), reachable=False)
    return ConnectResult("alcf", True, f"Connected to ALCF ({', '.join(clusters)}).", reachable=True)


def connect_all(cluster: str | None = None, *, argo_username: str | None = None, asksage_key: str | None = None) -> dict[str, ConnectResult]:
    """Best-effort connect-all for UI; callers decide whether missing inputs are errors."""
    key = (asksage_key or "").strip() or secrets.get_key("asksage") or ""
    return {
        "argo": connect_argo(argo_username),
        "asksage": connect_asksage(key),
        "alcf": connect_alcf(cluster),
    }
