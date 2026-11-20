"""Harnesses page — "stop editing settings.json by hand" (README §3).

Two sections:

A) Active Harness Switcher (top):
   [Harness ▾ Claude Code | opencode | pi] [Backend ▾ Argo|AskSage|ALCF]
   [Model ▾ filtered by backend (+ALCF cluster)] [Apply ✓]
   - Non-Anthropic model on an Anthropic-speaking harness (Claude Code) ⇒
     route through LiteLLM proxy (localhost:4000); offer [Start Proxy] inline if down
   - Apply = harness.sync(): atomic write + .bak backup + optional proxy restart;
     then [Test] runs harness.test_call() → ✓/✗ with latency + first tokens

B) Sync Center (bottom):
   - "Known configurations" list from ~/.argopinion/harnesses.toml
     (harness, path, backend, model, last sync, enabled checkbox)
   - [Scan for Harnesses]     → harnesses.detect_all(); add newly-found ones
   - [Check for Updates]      → harnesses check → per-harness unified diff preview
   - [Sync All]               → preview modal (all diffs) → confirm → apply with
                                progress per harness; toasts ✓/✗
   - [Test After Sync]        → test_call() per synced harness
   - [Undo Last Sync]         → propagate.undo_last_sync() (restores .bak snapshots)

Safety rails (must hold): preview ≡ apply; atomic writes; timestamped backups;
no write without explicit confirm; per-harness opt-out respected.

TODO: @ui.page("/harnesses"), wire harnesses/ registry + services/propagate.py.
"""
