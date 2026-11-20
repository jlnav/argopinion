"""opencode adapter — ~/.config/opencode/opencode.json (OpenAI-compatible providers).

opencode speaks the OpenAI chat-completions protocol natively, so backends
can be wired directly to an OpenAI-compatible base_url — including ALCF
(cluster inference URLs) and AskSage (…/server/openai/v1) — without the
LiteLLM proxy. Anthropic-protocol routes (AskSage …/anthropic/v1) still need
the proxy or the OpenAI slice of the same key.

README spec: same contract as ClaudeCodeHarness — detect / preview / sync
(atomic + backup, deep-merge, preserves unrelated keys) / test_call.

TODO: verify opencode.json schema (provider name keys, npm package names,
accepted env-var indirection) against installed version.
"""

from __future__ import annotations

from pathlib import Path
from .base import HarnessStatus, SyncResult, TestResult


class OpenCodeHarness:
    name = "opencode"
    config_paths = [Path.home() / ".config" / "opencode" / "opencode.json"]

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
