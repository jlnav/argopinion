"""Connect page — "one place for all backends" (README §1).

Layout: one card per provider (Argo / AskSage / ALCF), each with:
- Auth method blurb:  Argo → user account (TBD, see providers/argo.py)
                      AskSage → single API key, shared by OpenAI + Anthropic protocols
                      ALCF → token via `alcf-tokens` (alcf-ai package); ALCF Cluster Picker
- Password input (utils.secrets / keyring — never echoed, •••••• after save)
- [Validate] → provider.validate_key() → toast ✓/✗
- For ALCF: cluster dropdown (sophia/minerva/tara/metis) + per-cluster reachability + [Test endpoint]
- [Connect All] button: walk all three in order, stop on first failure with a clear message
- Proxy toggle (LiteLLM on :4000) with status dot + logs link → services/proxy.py
- Footer note: keys go to the OS keychain; harness configs reference them, never inline.

Status icons: ● connected / ○ not connected / ⚠ token expiring (alcf token TTL).

TODO: @ui.page("/connect"), wire ui.components.key_form, call providers + secrets.
"""
