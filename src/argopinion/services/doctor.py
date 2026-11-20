"""`argopinion doctor` — one-shot diagnostics for common setup failures.

Checks (README: closes the gap between Connect and a working harness):
1. Provider auth    — for each of Argo/AskSage/ALCF: token resolvable? endpoint reachable?
2. Proxy            — is LiteLLM up on localhost:4000? stale PID? config parses?
3. Harnesses        — each detected harness: config file exists / parses / model id
                      still present in the catalog (warn on retired model)
4. Cache            — catalog age vs TTL; artificialanalysis.json freshness
5. Secrets          — keyring available? fallback file perms 0600? leftover ANLAI_* env vars

Output: ✓/✗/⚠ per check with one-line fix hint. Never prints secret material.
Exit code 0 if no ✗ (warnings OK), 1 otherwise.
"""

from __future__ import annotations


def run_checks() -> list[dict]:
    """Run all checks; return [{check, status: 'ok'|'warn'|'fail', detail, hint}]. TODO."""
    raise NotImplementedError
