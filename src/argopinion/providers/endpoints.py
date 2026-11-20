"""Single source of truth for backend endpoints used by providers and harness adapters.

Conventions:
- ``openai_base``: OpenAI-compatible base (client appends ``/chat/completions``, ``/models``).
- ``anthropic_base``: Anthropic root as Claude Code expects in ``ANTHROPIC_BASE_URL``
  (client appends ``/v1/messages``). ``None`` ⇒ no Anthropic protocol available.
- ``opencode_*``: how the opencode provider block for this backend should look.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .alcf import ALCF_CLUSTERS, RESOURCE_SERVER
from .asksage import ASKSAGE_SERVER

ARGO_API_ROOT = "https://apps.inside.anl.gov/argoapi"
ARGO_OPENAI_BASE = f"{ARGO_API_ROOT}/v1"

BACKENDS = ("argo", "asksage", "alcf")


@dataclass(frozen=True)
class Endpoint:
    backend: str                      # "argo" | "asksage" | "alcf"
    cluster: str | None               # ALCF cluster, else None
    openai_base: str | None
    anthropic_base: str | None
    auth_style: Literal["bearer", "x-api-key", "username"]
    env_var: str | None               # env var harness configs reference for the secret
    opencode_id: str                  # provider id in opencode.json
    opencode_package: str
    opencode_base: str                # baseURL written into opencode settings
    protocol: Literal["openai", "anthropic"] = "openai"


ENDPOINTS: dict[str, Endpoint] = {
    "argo": Endpoint(
        backend="argo", cluster=None,
        openai_base=ARGO_OPENAI_BASE, anthropic_base=ARGO_API_ROOT,
        auth_style="username", env_var=None,
        opencode_id="argo", opencode_package="@ai-sdk/openai-compatible", opencode_base=ARGO_OPENAI_BASE,
    ),
    "asksage-openai": Endpoint(
        backend="asksage", cluster=None,
        openai_base=f"{ASKSAGE_SERVER}/openai/v1", anthropic_base=f"{ASKSAGE_SERVER}/anthropic",
        auth_style="bearer", env_var="ASKSAGE_API_KEY",
        opencode_id="asksage-openai", opencode_package="@ai-sdk/openai",
        opencode_base=f"{ASKSAGE_SERVER}/openai/v1",
    ),
    "asksage-anthropic": Endpoint(
        backend="asksage", cluster=None,
        openai_base=None, anthropic_base=f"{ASKSAGE_SERVER}/anthropic",
        auth_style="x-api-key", env_var="ASKSAGE_API_KEY",
        opencode_id="asksage-anthropic", opencode_package="@ai-sdk/anthropic",
        opencode_base=f"{ASKSAGE_SERVER}/anthropic/v1", protocol="anthropic",
    ),
}

for _c, _cfg in ALCF_CLUSTERS.items():
    ENDPOINTS[f"alcf-{_c}"] = Endpoint(
        backend="alcf", cluster=_c,
        openai_base=_cfg["base_url"],
        anthropic_base=f"{RESOURCE_SERVER}/{_c}/{_cfg['framework']}",
        auth_style="bearer", env_var="ALCF_INFERENCE_API_KEY",
        opencode_id=f"alcf-inference-{_c}", opencode_package="@ai-sdk/openai-compatible",
        opencode_base=_cfg["base_url"],
    )


def endpoint_for(backend: str, cluster: str | None = None, protocol: str = "openai") -> Endpoint:
    """Resolve the endpoint for a backend (+ALCF cluster). AskSage picks variant by protocol."""
    if backend == "alcf":
        if not cluster:
            raise ValueError("ALCF requires a cluster (sophia|metis|minerva|tara)")
        key = f"alcf-{cluster}"
    elif backend == "asksage":
        key = "asksage-anthropic" if protocol == "anthropic" else "asksage-openai"
    else:
        key = backend
    try:
        return ENDPOINTS[key]
    except KeyError as e:
        raise ValueError(f"Unknown backend {backend!r}/{cluster!r}") from e


def endpoint_by_opencode_id(opencode_id: str) -> Endpoint | None:
    return next((e for e in ENDPOINTS.values() if e.opencode_id == opencode_id), None)


def endpoint_by_anthropic_base(url: str) -> Endpoint | None:
    """Reverse-lookup (for Claude Code's ANTHROPIC_BASE_URL). Prefers exact match."""
    url = (url or "").rstrip("/")
    for e in ENDPOINTS.values():
        if e.anthropic_base and e.anthropic_base.rstrip("/") == url:
            return e
    return None
