"""pi.dev adapter (future; not registered in HARNESS_ADAPTERS) — ~/.config/pi/config.toml (TODO: confirm path vs ~/.pi/).

TODO: confirm pi's config schema and provider stanza format; decide between
direct OpenAI-compatible wiring vs routing through the LiteLLM proxy.

README contract identical to other harnesses: detect / preview / sync (atomic
+ backup) / test_call / models_config_entry.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from .base import HarnessStatus, SyncResult, TestResult


class PiHarness:
    name = "pi"
    config_paths: ClassVar[list[Path]] = [Path.home() / ".config" / "pi" / "config.toml"]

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
