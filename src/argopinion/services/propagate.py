"""Credential + endpoint propagation.

Takes validated API keys (from the secrets store) and pushes them into:
- environment export snippet (~/.config/argopinion/env.sh)
- each opted-in harness via Harness.sync() (see harnesses/)
- optional: direnv .envrc, shell rc files (opt-in only)

README spec (Harnesses tab — Sync Center):
- Preview first: `build_plan(dry_run=True)` returns a PropagationPlan whose
  per-harness `preview()` output is rendered as a unified diff —
  "Check for Updates" never writes.
- Atomic writes + timestamped backups (<name>.bak.<YYYYMMDD-HHMMSS>).
- After sync: optional per-harness test call (`--test` / "Test After Sync")
  showing ✓ pass / ✗ fail with logs (see harnesses/base.py::test_call).
- Backup registry is kept in the harness registry (~/.argopinion/harnesses.toml)
  so "Undo Last Sync" can restore the previous file for every harness touched.

Security:
- Keys live in the OS keychain (utils.secrets). Never written into harness
  configs when the harness supports env-var indirection — prefer
  ANLAI_ALCF_API_KEY style references.
- If a harness requires an inline key, warn + require explicit user consent.
- All writes atomic (tmp + rename) with backups.

TODO:
- PropagationPlan dataclass (harnesses, provider choice, model choice, dry_run)
- Rollback: restore latest backup per harness from the registry
"""

from __future__ import annotations


def build_plan(selected_harnesses: list[str] | None = None, dry_run: bool = False):
    """Compose a PropagationPlan: which harnesses, which providers/models, diff preview. TODO."""
    raise NotImplementedError


def apply(plan, dry_run: bool = False):
    """Execute the plan. dry_run=True prints diffs and touches nothing. TODO."""
    raise NotImplementedError


def undo_last_sync():
    """Restore the most recent .bak snapshot for every harness in the registry. TODO."""
    raise NotImplementedError
