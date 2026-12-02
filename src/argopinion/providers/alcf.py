"""ALCF Inference — multi-cluster gateway.

Docs: https://docs.alcf.anl.gov/services/inference-endpoints/api/#interactive-api-reference
      https://docs.alcf.anl.gov/services/inference-endpoints/models/
      OpenAPI: https://inference-api.alcf.anl.gov/resource_server/openapi.json

Architecture
------------
ALCF exposes *one* auth gateway at ``https://inference-api.alcf.anl.gov``
that multiplexes to per-cluster serving stacks:

  /resource_server/{cluster}/{framework}/v1/chat/completions
  /resource_server/{cluster}/{framework}/v1/completions
  /resource_server/{cluster}/{framework}/v1/embeddings
  /resource_server/{cluster}/{framework}/v1/responses
  /resource_server/{cluster}/{framework}/v1/messages   (Anthropic compat)
  /resource_server/{cluster}/models?model_id=...        (capabilities)
  /resource_server/{cluster}/jobs                       (live/queued status)
  /resource_server/list-endpoints                       (all clusters→frameworks→models)
  /resource_server/status  +  /health  (public, no auth)
  /resource_server/whoami                              (auth check)

``{cluster}`` in the docs is currently one of:

  - ``sophia``  — 41 models, ``framework=vllm``  → ``/sophia/vllm/v1``
  - ``metis``   —  3 models, ``framework=api``    → ``/metis/api/v1``   (SambaNova stack, see metis.alcf.anl.gov/status)
  - ``minerva`` —  4 models, ``framework=api``    → ``/minerva/api/v1`` (reasoning-native; 3 protocols)
  - ``tara``    —  7 models, ``framework=api``    → ``/tara/api/v1``

Auth is **not** a static API key. Tokens come from the ``alcf-ai``/``alcf-tokens``
flow: ``alcf-tokens get-token inference`` or ``alcf_tokens.auth.get_access_token("inference")``.
This module treats an ALCF token as the ``api_key`` for interface symmetry with
AskSage/others, but prefers the ``alcf_tokens`` library when installed.

Sub-providers
-------------
``AlcfClusterProvider`` is one cluster+framework slice (the unit that has a
``base_url`` and a ``/models`` + ``/jobs`` endpoint). ``AlcfProvider`` is the
top-level aggregator that fans out to all clusters — this is what
``services/discovery`` and the UI should consume.

We keep both exported so harnesses that need a single base_url (e.g. OpenAI
client pointing at Sophia only) can target one cluster directly.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from ..utils.secrets import resolve_token
from ._http import ProviderError, get_json
from .base import ModelInfo, ProviderStatus

TIMEOUT = 5

ALCF_API_BASE = "https://inference-api.alcf.anl.gov"
RESOURCE_SERVER = f"{ALCF_API_BASE}/resource_server"

# cluster → {framework, base_url suffix, notes}
# Suffix is what an OpenAI client uses as ``base_url``.
# Keep in sync with docs table — update when ALCF adds clusters.
ALCF_CLUSTERS: dict[str, dict[str, str]] = {
    "sophia": {
        "framework": "vllm",
        "suffix": "sophia/vllm/v1",
        "base_url": f"{RESOURCE_SERVER}/sophia/vllm/v1",
        "models_endpoint": f"{RESOURCE_SERVER}/sophia/models",
        "jobs_endpoint": f"{RESOURCE_SERVER}/sophia/jobs",
        "notes": "41 models incl. vLLM extras (max_model_len, tool_call_parser); also Triton/DINOv3/SAM3 non-OpenAI routes",
    },
    "minerva": {
        "framework": "api",
        "suffix": "minerva/api/v1",
        "base_url": f"{RESOURCE_SERVER}/minerva/api/v1",
        "models_endpoint": f"{RESOURCE_SERVER}/minerva/models",
        "jobs_endpoint": f"{RESOURCE_SERVER}/minerva/jobs",
        "notes": "4 reasoning-native models; 3 protocols (chat_completions/responses/messages) with separate_output",
    },
    "tara": {
        "framework": "api",
        "suffix": "tara/api/v1",
        "base_url": f"{RESOURCE_SERVER}/tara/api/v1",
        "models_endpoint": f"{RESOURCE_SERVER}/tara/models",
        "jobs_endpoint": f"{RESOURCE_SERVER}/tara/jobs",
        "notes": "7 models; similar reasoning setup to Minerva",
    },
    "metis": {
        "framework": "api",
        "suffix": "metis/api/v1",
        "base_url": f"{RESOURCE_SERVER}/metis/api/v1",
        "models_endpoint": f"{RESOURCE_SERVER}/metis/models",
        "jobs_endpoint": f"{RESOURCE_SERVER}/metis/jobs",
        "notes": "3 models on SambaNova; tool-calling has known sanitization issue; check metis.alcf.anl.gov/status",
    },
}

# Public discovery endpoints (no cluster prefix)
LIST_ENDPOINTS_URL = f"{RESOURCE_SERVER}/list-endpoints"
STATUS_URL = f"{RESOURCE_SERVER}/status"
HEALTH_URL = f"{RESOURCE_SERVER}/health"
WHOAMI_URL = f"{RESOURCE_SERVER}/whoami"

# ---------------------------------------------------------------------------
# Token helper
# ---------------------------------------------------------------------------


def _get_alcf_token(explicit: str | None = None) -> str | None:
    """Resolve an ALCF inference token.

    Priority: explicit arg → ``secrets.resolve_token("alcf")`` (alcf_tokens, then
    keyring/secrets.env/env). Returns ``None`` if unavailable so callers can
    surface an auth-needed status instead of crashing.
    """
    if explicit:
        return explicit
    return resolve_token("alcf")


# ---------------------------------------------------------------------------
# Parsing helpers (defensive: the /models payload shape is not in the OpenAPI schema)
# ---------------------------------------------------------------------------

_VLLM_EXTRAS = ("max_model_len", "max_num_seqs", "tool_call_parser", "enable_auto_tool_choice")


def _extract_models(data: Any) -> list[dict]:
    """Accept ``[...]``, ``{"data": [...]}``, ``{"models": [...]}``, a single model
    object, or a ``{model_id: {...}}`` mapping."""
    if isinstance(data, list):
        return [m for m in data if isinstance(m, dict)]
    if not isinstance(data, dict):
        raise ProviderError("parse", f"Unexpected ALCF models payload type: {type(data).__name__}")
    for key in ("data", "models"):
        inner = data.get(key)
        if isinstance(inner, list):
            return [m for m in inner if isinstance(m, dict)]
        if isinstance(inner, dict):
            return _extract_models(inner)
    if any(k in data for k in ("id", "model_id", "capabilities")):
        return [data]
    if data and all(isinstance(v, dict) for v in data.values()):
        return [{"id": k, **v} if "id" not in v else v for k, v in data.items()]
    return []


def _supported(value: Any) -> bool:
    if isinstance(value, dict):
        return _supported(value.get("supported", False))
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("false", "no", "0", ""):
            return False
        if v in ("true", "yes", "1"):
            return True
        return bool(v)
    return bool(value)


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_model(obj: dict, cluster: str, framework: str, base_url: str) -> ModelInfo | None:
    model_id = obj.get("id") or obj.get("model_id") or obj.get("model") or obj.get("name")
    if not model_id:
        return None
    model_id = str(model_id)
    caps = obj.get("capabilities")
    if not isinstance(caps, dict):
        caps = {}
    protocols = caps.get("api_protocols")
    if isinstance(protocols, str):
        protocols = [protocols]
    elif not isinstance(protocols, list):
        protocols = []
    protocols = [str(p) for p in protocols]
    modalities = caps.get("input_modalities")
    if isinstance(modalities, str):
        modalities = [modalities]
    elif not isinstance(modalities, list):
        modalities = ["text"]
    context = _as_int(caps.get("context_window_tokens")) or _as_int(obj.get("max_model_len"))
    if "tool_calling" in caps:
        tools = _supported(caps.get("tool_calling"))
    else:
        tools = _supported(obj.get("enable_auto_tool_choice", False))

    metadata: dict[str, Any] = dict(caps)
    for key in _VLLM_EXTRAS:
        if key in obj:
            metadata[key] = obj[key]
    metadata.update(
        api_protocols=protocols,
        anthropic_ok="messages" in protocols,
        framework=framework,
        base_url=base_url,
    )
    return ModelInfo(
        id=model_id,
        display_name=str(obj.get("display_name") or obj.get("name") or model_id),
        provider="alcf",
        cluster=cluster,
        variant=cluster,
        owned_by=obj.get("owned_by"),
        context_length=context,
        supports_tools=tools,
        supports_vision="image" in modalities,
        supports_streaming=_supported(caps.get("streaming", True)),
        is_free=True,
        metadata=metadata,
    )


def _cluster_up_map() -> dict[str, bool]:
    """Public ``/status`` → ``{cluster: bool}`` (no auth). Raises ProviderError."""
    data = get_json(STATUS_URL, timeout=TIMEOUT)
    if not isinstance(data, dict):
        raise ProviderError("parse", "Unexpected ALCF /status payload")
    return {str(k): bool(v) for k, v in data.items()}


# ---------------------------------------------------------------------------
# Per-cluster sub-provider
# ---------------------------------------------------------------------------


@dataclass
class AlcfClusterProvider:
    """One ALCF cluster+framework slice.

    This is the unit an OpenAI client points at and the unit that exposes
    ``/models`` (capabilities) and ``/jobs``. Use directly when a harness
    should pin to Sophia only, etc.

    Example::

        sophia = AlcfClusterProvider(cluster="sophia")
        sophia.base_url  # → https://inference-api.alcf.anl.gov/resource_server/sophia/vllm/v1
    """

    cluster: str
    token: str | None = field(default=None, repr=False)
    framework: str = field(init=False)
    base_url: str = field(init=False)
    models_endpoint: str = field(init=False)
    jobs_endpoint: str = field(init=False)
    name: str = field(init=False)

    def __post_init__(self) -> None:
        if self.cluster not in ALCF_CLUSTERS:
            raise ValueError(f"Unknown ALCF cluster {self.cluster!r}; expected one of {sorted(ALCF_CLUSTERS)}")
        cfg = ALCF_CLUSTERS[self.cluster]
        self.framework = cfg["framework"]
        self.base_url = cfg["base_url"]
        self.models_endpoint = cfg["models_endpoint"]
        self.jobs_endpoint = cfg["jobs_endpoint"]
        self.name = f"alcf-{self.cluster}"

    def _token(self) -> str | None:
        if not self.token:
            self.token = _get_alcf_token(None)
        return self.token

    # ---- Provider-protocol surface (per-cluster) ----

    def list_models(self) -> list[ModelInfo]:
        """GET ``/resource_server/{cluster}/models`` → normalized ModelInfo. Raises ProviderError."""
        data = get_json(self.models_endpoint, token=self._token(), timeout=TIMEOUT)
        models = []
        for obj in _extract_models(data):
            info = _parse_model(obj, self.cluster, self.framework, self.base_url)
            if info is not None:
                models.append(info)
        return models

    def list_jobs(self) -> dict:
        """GET ``/resource_server/{cluster}/jobs`` → ``{running, queued, stopped, others, ...}``."""
        data = get_json(self.jobs_endpoint, token=self._token(), timeout=TIMEOUT)
        if not isinstance(data, dict):
            raise ProviderError("parse", f"Unexpected ALCF jobs payload for {self.cluster}")
        return data

    def validate_key(self, api_key: str | None = None) -> bool:
        """Auth check via ``/whoami``. 401/403 → False; other errors re-raise ProviderError."""
        token = api_key or self._token()
        if not token:
            return False
        try:
            get_json(WHOAMI_URL, token=token, timeout=TIMEOUT)
        except ProviderError as e:
            if e.kind == "auth":
                return False
            raise
        return True

    def status(self) -> ProviderStatus:
        """Reachability via public ``/status``; auth + count via ``/models``. Never raises."""
        st = ProviderStatus(provider=self.name, reachable=False, authenticated=False)
        try:
            up = _cluster_up_map()
        except ProviderError as e:
            st.error = str(e)
            return st
        except Exception as e:  # noqa: BLE001
            st.error = f"{e.__class__.__name__}: {e}"
            return st
        if self.cluster in up and not up[self.cluster]:
            st.error = f"cluster {self.cluster} reported down"
            return st
        st.reachable = True
        try:
            if not self._token():
                st.error = "no ALCF token (run `alcf-tokens login inference`)"
                return st
            st.models_count = len(self.list_models())
            st.authenticated = True
        except ProviderError as e:
            st.error = str(e)
            if e.kind == "unreachable":
                st.reachable = False
        except Exception as e:  # noqa: BLE001
            st.error = f"{e.__class__.__name__}: {e}"
        return st


# ---------------------------------------------------------------------------
# Top-level aggregator (what discovery + UI should use for "ALCF")
# ---------------------------------------------------------------------------


class AlcfProvider:
    """Top-level ALCF provider — aggregates all clusters.

    ``base_url`` is the *gateway* root; use ``clusters[cluster].base_url`` when you
    need a single OpenAI-compatible URL. ``api_key`` is an ALCF inference token;
    resolved via ``_get_alcf_token()`` if not passed. Per-cluster failures from the
    last fan-out are kept in ``last_errors`` (``{cluster: message}``).
    """

    name = "alcf"
    base_url = RESOURCE_SERVER  # gateway root, not a completions URL

    def __init__(self, api_key: str | None = None, clusters: list[str] | None = None):
        self.api_key = _get_alcf_token(api_key)
        wanted = clusters or sorted(ALCF_CLUSTERS)
        self.clusters: dict[str, AlcfClusterProvider] = {
            c: AlcfClusterProvider(c, token=self.api_key) for c in wanted
        }
        self.last_errors: dict[str, str] = {}

    # ---- Aggregated operations ----

    def list_models(self) -> list[ModelInfo]:
        """Fan out to each cluster's ``/models`` and concatenate (failed clusters skipped)."""
        return [m for models in self.list_models_by_cluster().values() for m in models]

    def list_models_by_cluster(self) -> dict[str, list[ModelInfo]]:
        """``{cluster: [ModelInfo, ...]}`` for clusters that succeeded; failures → ``last_errors``."""
        self.last_errors = {}
        result: dict[str, list[ModelInfo]] = {}
        if not self.clusters:
            return result
        with ThreadPoolExecutor(max_workers=len(self.clusters)) as pool:
            futures = {c: pool.submit(p.list_models) for c, p in self.clusters.items()}
            for cluster, fut in futures.items():
                try:
                    result[cluster] = fut.result()
                except Exception as e:  # noqa: BLE001 - per-cluster tolerance
                    self.last_errors[cluster] = str(e) or e.__class__.__name__
        return result

    def list_endpoints(self) -> dict:
        """GET ``/list-endpoints`` → ``{clusters: {cluster: {base_url, frameworks: {fw: {models, endpoints}}}}}``."""
        data = get_json(LIST_ENDPOINTS_URL, token=self.api_key, timeout=TIMEOUT)
        if not isinstance(data, dict):
            raise ProviderError("parse", "Unexpected ALCF /list-endpoints payload")
        return data

    def validate_key(self, api_key: str | None = None) -> bool:
        """``/whoami`` check. 401/403 → False; other errors re-raise ProviderError."""
        token = api_key or self.api_key
        if not token:
            return False
        try:
            get_json(WHOAMI_URL, token=token, timeout=TIMEOUT)
        except ProviderError as e:
            if e.kind == "auth":
                return False
            raise
        return True

    def status(self) -> ProviderStatus:
        """Gateway-level status: reachable (``/status``), authenticated (``/whoami``),
        models_count summed across clusters. Never raises."""
        st = ProviderStatus(provider=self.name, reachable=False, authenticated=False)
        try:
            _cluster_up_map()
            st.reachable = True
            if not self.api_key:
                st.error = "no ALCF token (run `alcf-tokens login inference`)"
                return st
            st.authenticated = self.validate_key()
            if not st.authenticated:
                st.error = "ALCF token rejected by /whoami"
                return st
            st.models_count = len(self.list_models())
            if self.last_errors:
                st.error = "; ".join(f"{c}: {msg}" for c, msg in sorted(self.last_errors.items()))
        except ProviderError as e:
            st.error = str(e)
            if e.kind == "unreachable":
                st.reachable = False
        except Exception as e:  # noqa: BLE001
            st.error = f"{e.__class__.__name__}: {e}"
        return st

    def status_by_cluster(self) -> dict[str, ProviderStatus]:
        """``{cluster: ProviderStatus}`` in parallel. Never raises."""
        if not self.clusters:
            return {}
        with ThreadPoolExecutor(max_workers=len(self.clusters)) as pool:
            futures = {c: pool.submit(p.status) for c, p in self.clusters.items()}
            return {c: f.result() for c, f in futures.items()}
