"""Claude Code adapter — ~/.claude/settings.json (or managed ~/.claude.json).

README spec (Harnesses → Active Harness Switcher / Sync Center):
- Apply = rewrite model + env (ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN or
  env-var indirection) atomically + back up first; if the chosen backend is
  non-Anthropic (ALCF/AskSage/Argo via OpenAI-compat), route through the
  LiteLLM proxy on localhost:4000 instead of pointing Claude Code at a raw
  OpenAI-compatible endpoint — the proxy does the Anthropic↔OpenAI translation.
- Non-destructive: preserve all unrelated keys; deep-merge; backup to
  settings.json.bak.<timestamp>.
- test_call(): send a 1-token prompt via the Anthropic messages API using the
  just-written config — surfaces auth errors, wrong base_url, busy ALCF queue.
- `argopinion harnesses swap --harness claude-code --backend alcf --cluster sophia
   --model gpt-oss-120b` lands here.

TODO: verify exact paths on macOS/Linux/Windows (~/.claude/settings.json vs
~/.claude.json vs managed settings), model-alias mapping (sonnet/opus/haiku →
backend model id), and whether env-var indirection is honored vs inline keys.
"""

from __future__ import annotations

from pathlib import Path
from .base import HarnessStatus, SyncResult, TestResult


class ClaudeCodeHarness:
    name = "claude-code"
    config_paths = [Path.home() / ".claude" / "settings.json", Path.home() / ".claude.json"]

    def detect(self) -> HarnessStatus:
        raise NotImplementedError

    def preview(self) -> str:
        raise NotImplementedError

    def sync(self, dry_run: bool = False) -> SyncResult:
        raise NotImplementedError

    def test_call(self) -> TestResult:
        raise NotImplementedError

    def models_config_entry(self) -> dict:
        raise NotImplementedError
