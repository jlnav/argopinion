"""LiteLLM translation proxy — managed sidecar for non-Anthropic models.

README spec (Connect tab + Harnesses tab):
- Runs on localhost:4000 (config.PROXY_PORT); toggle from the dashboard
  ("Proxy: Off → On") or via `argopinion proxy start|stop|status`.
- Required for harnesses that speak the Anthropic messages API only (e.g.
  Claude Code) when pointing at non-Anthropic backends (ALCF/Athena models,
  AskSage, Argo) — LiteLLM translates.
- Config is *generated* from the connected backends (providers/alcf.py,
  providers/asksage.py, providers/argo.py) and written to
  config.LITELLM_CONFIG (~/.config/argopinion/litellm.yaml). Never hand-edited;
  regenerated on connect/proxy start/backend swap.
- On `argopinion harnesses swap --backend alcf ...`, the proxy is restarted
  automatically if the active harness needs translation.
- No secrets in the generated config: reference env vars (ANLAI_*_API_KEY)
  or ALCF token resolver (alcf_tokens) — see utils/secrets.py.

Lifecycle (to implement):
- start():  ensure litellm importable (dep missing → instruct: pip install litellm),
            write LITELLM_CONFIG from connected backends, spawn subprocess
            (litellm --config ... --port 4000), persist PID to state dir, poll /health
- stop():   SIGTERM → wait → SIGKILL; clear PID file; warn-not-fail if unmanaged
- status(): process alive? + probe http://127.0.0.1:4000/health; report routed models
- write_config(): map connected providers → litellm model_list entries
            (openai-compatible for AskSage/ALCF/Argo; anthropic pass-through if native)

NOTE: `litellm` is an optional dependency (not yet in pyproject) — the UI must
degrade gracefully with install instructions instead of hard-failing.
"""

from __future__ import annotations

LITELLM_PROXY_PORT = 4000  # keep in sync with config.PROXY_PORT


def start() -> bool:
    """Generate config from connected backends, launch sidecar, wait for healthy. TODO."""
    raise NotImplementedError


def stop() -> bool:
    """Terminate the sidecar; idempotent. TODO."""
    raise NotImplementedError


def status() -> dict:
    """{running: bool, pid: int|None, port: int, models: [str], healthy: bool}. TODO."""
    raise NotImplementedError


def write_config():
    """Render LITELLM_CONFIG from the secrets store + ALCF cluster endpoints. TODO."""
    raise NotImplementedError
