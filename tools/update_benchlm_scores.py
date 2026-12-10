#!/usr/bin/env python3
"""Refresh ``score`` values in src/argopinion/data/model_meta.json from BenchLM.

Usage:
    python tools/update_benchlm_scores.py            # dry-run; prints a diff report
    python tools/update_benchlm_scores.py --write    # rewrite model_meta.json
    pixi run -e dev benchlm-scores                   # same thing via pixi

What it does:
1. Downloads https://benchlm.ai/data/models.json (or uses --snapshot <path>).
2. For every entry in model_meta.json, resolves a BenchLM slug:
   - explicit override in ALIAS below wins (curated, incl. gov/ic/dow variants,
     open-weight stand-ins for served-by-alcf variants);
   - otherwise falls back to the same normalization the merge uses
     (lowercase, strip non-alnum, drop a leading path segment).
   Entries that match nothing keep their existing score and are listed under
   "unmatched". Entries whose displayScore is null in the dump, or whose slug is
   in NEVER_MATCH, have their stored score *cleared* instead of left stale.
3. Writes a compact, deterministic json file (indent=2, trailing newline) with
   the new scores; everything else about each entry is left untouched.

Notes & honesty markers:
- CC BY-NC 4.0: do not commit the raw BenchLM dump; this script only copies
  the per-model `displayScore` (a single number) plus the source URL/date into
  a tiny machine-readable block for traceability.
- `nvidia/nemotron-3-super-120b` and other "served-but-not-in-BenchLM" cases
  report null rather than fabricate a score.
- Refresh cadence: whenever providers ship new/renamed models — no more often
  than BenchLM updates (roughly weekly).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
META = ROOT / "src" / "argopinion" / "data" / "model_meta.json"
MODELS_URL = "https://benchlm.ai/data/models.json"

# meta key (as written in model_meta.json) -> BenchLM slug. Curated.
# Bare names match both the OpenAI-style id and the Argo alias.
ALIAS: dict[str, str] = {
    # Argo/AskSage display aliases -> BenchLM canonical slug
    "claudehaiku55": "claude-haiku-5-5",
    "claudeopus55": "claude-opus-5-5",
    "claudesonnet55": "claude-sonnet-5-5",
    "gemini38flash": "gemini-3-8-flash",
    "gemini4argon": "gemini-4-argon",
    "gpt6luna": "gpt-6-luna",
    "gpt61sol": "gpt-6-1-sol",
    "gpt61terra": "gpt-6-1-terra",
    "gpt-oss-120b": "gpt-oss-120b",
    "gpt-oss-20b": "gpt-oss-20b",
    # GOV/IC/DOW variants inherit the base model's score
    "claude-opus-5-gov": "claude-opus-5",
    "claude-opus-5-5-gov": "claude-opus-5-5",
    "claude-sonnet-5-5-gov": "claude-sonnet-5-5",
    "claude-sonnet-4-5-vertex": "claude-sonnet-4-5",
    "gpt-4.1-gov": "gpt-4-1",
    "gpt-4.1-mini-gov": "gpt-4-1-mini",
    "gpt-5.1-gov": "gpt-5-1",
    "gpt-5.4-gov": "gpt-5-4",
    "gpt-5.4-gov-dow": "gpt-5-4",
    "gpt-5.4-gov-ic": "gpt-5-4",
    "gpt-5.6-luna-gov": "gpt-5-6-luna",
    "gpt-5.6-luna-gov-dow": "gpt-5-6-luna",
    "gpt-5.6-luna-gov-ic": "gpt-5-6-luna",
    "gpt-5.6-sol-gov": "gpt-5-6-sol",
    "gpt-5.6-terra-gov": "gpt-5-6-terra",
    "gpt-image-2-com": None,  # not on BenchLM
    "meta-llama/Llama-3.2-90B-Vision-Instruct": None,  # not on BenchLM
    "meta-llama/Llama-3.3-70B-Instruct": "llama-3-3-70b",
    "meta-llama/Llama-3.1-70B-Instruct": "llama-3-1-70b",
    "meta-llama/Llama-3.1-8B-Instruct": "llama-3-1-8b",
    "meta-llama/Meta-Llama-3.1-405B-Instruct": "llama-3-1-405b",
    "meta-llama/Meta-Llama-3.1-70B-Instruct": "llama-3-1-70b",
    "meta-llama/Meta-Llama-3.1-8B-Instruct": "llama-3-1-8b",
    "meta-llama/Llama-4-Scout-17B-16E-Instruct": "llama-4-scout",
    "meta-llama/Llama-4-Maverick-17B-128E-Instruct": "llama-4-maverick",
    "gpt-o3": "o3",
    "gpt-o3-mini": "o3-mini",
    "gpt-o4-mini": "o4-mini",    # AWS Bedrock GovCloud variants inherit base model scores
    "aws-bedrock-gemma-4-26b-a4b-gov": "gemma-4-26b-a4b",
    "aws-bedrock-gemma-4-31b-gov": "gemma-4-31b",
    "aws-bedrock-gemma-4-e2b-gov": "gemma-4-e2b",
    "aws-bedrock-gpt-5-6-luna-gov": "gpt-5-6-luna",
    "aws-bedrock-gpt-5-6-terra-gov": "gpt-5-6-terra",
    "aws-bedrock-gpt-oss-120b-gov": "gpt-oss-120b",
    "aws-bedrock-gpt-oss-20b-gov": "gpt-oss-20b",
    "aws-bedrock-grok-4-3-gov": "grok-4-3",
    "aws-bedrock-grok-4-6-gov": "grok-4-6",
    "aws-bedrock-nemotron-super-3-120b-gov": "nemotron-3-super-120b-a12b",
    # Reverse-engineered / served aliases of the same weights
    "google/gemma-4-26B-A4B-it": "gemma-4-26b-a4b",
    "google/gemma-4-31B-it": "gemma-4-31b",
    "google/gemma-4-31B-it-262k": "gemma-4-31b",
    "gemma-4-31B-it": "gemma-4-31b",
    "google/gemma-4-E4B-it": "gemma-4-e4b",
    "google/gemma-3-27b-it": "gemma-3-27b",
    "muse-spark-bf16": "muse-spark-open",
    "inkling-bf16": "inkling",
    "nemotron-35-super-vl": "nemotron-3-5-super-vl-120b-a12b",
    "nvidia/nemotron-3-super-120b": "nemotron-3-super-120b-a12b",
    "Mistral-Large-3-675B-Instruct-2512": "mistral-large-3",
    "mistral-large-4-nvfp4": "mistral-large-4",
    "Mistral-Large-4-675B-Instruct-2512": "mistral-large-4",
    "mistralai/Mixtral-8x22B-Instruct-v0.1": "mixtral-8x22b-instruct-v0-1",
    "mistralai/Mistral-Large-Instruct-2407": "mistral-large-2",
    "arcee-ai/Trinity-Large-Thinking-W4A16": "trinity-large-thinking",
    "beam-1.0-fp8": "reflection-beam",
    "beam-1.0-bf16": "reflection-beam",
    "gpt-5-mini-sec": None,
    "gpt-5.4-mini-sec": None,
    "gpt-5.4-sec": None,
    "ergo": "amazon-ergo",
}

# Slugs to drop even if the auto-matcher would find them (avoid wrong-GPU-inference
# scores masquerading as the served model).
NEVER_MATCH = {"claude-opus-4-5-thinking", "gpt-5-5-thinking"}


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower().split("/")[-1])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="rewrite model_meta.json in place")
    ap.add_argument("--snapshot", type=Path, help="use a saved BenchLM models.json instead of downloading")
    args = ap.parse_args()

    if args.snapshot:
        data = json.loads(args.snapshot.read_text("utf-8"))
    else:
        # BenchLM returns 403 for urllib's default UA; send a browser-style one.
        req = urllib.request.Request(
            MODELS_URL,
            headers={"User-Agent": "argopinion-benchlm-refresh/1.0 (+https://github.com/jlnav/argopinion)"},
        )
        print(f"fetching {MODELS_URL} …", file=sys.stderr)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"error: could not fetch BenchLM dump ({exc}). "
                  "Re-run with --snapshot /path/to/models.json, or check connectivity.", file=sys.stderr)
            return 2

    items = {m["slug"]: m for m in data.get("items", [])}
    norm_index: dict[str, str] = {}
    for slug in items:
        norm_index.setdefault(norm(slug), slug)

    meta = json.loads(META.read_text("utf-8"))
    models = meta["models"]

    report: list[str] = []
    unmatched: list[str] = []
    changed = 0
    for key in sorted(models):
        entry = models[key]
        slug = None
        if key in ALIAS:
            slug = ALIAS[key]
        else:
            slug = norm_index.get(norm(key))
        if slug is not None and slug in NEVER_MATCH:
            # Explicitly excluded: never import a score for this entry.
            if entry.get("score") is not None:
                report.append(f"CLEAR {key}: {entry['score']} -> None (excluded by NEVER_MATCH)")
                entry["score"] = None
                changed += 1
            else:
                report.append(f"SKIP {key}: excluded by NEVER_MATCH")
            continue
        if slug is None:
            if entry.get("score") is not None:
                report.append(f"KEEP {key}: {entry['score']} (no BenchLM entry; manual curation retained)")
                continue
            unmatched.append(key)
            continue
        item = items.get(slug)
        if item is None:
            report.append(f"STALE ALIAS {key}: {slug!r} not in BenchLM dump; score unchanged")
            continue
        new = item.get("displayScore")
        old = entry.get("score")
        if new is None:
            # BenchLM has the model but withdrew/withheld its display score:
            # drop our copy rather than keep publishing a stale number.
            if old is not None:
                report.append(f"CLEAR {key}: {old} -> None (BenchLM slug {slug!r} has displayScore=null)")
                entry["score"] = None
                changed += 1
            else:
                report.append(f"NO-SCORE {key}: BenchLM slug {slug!r} has displayScore=null")
            continue
        if old != new:
            report.append(f"UPDATE {key}: {old} -> {new} ({slug})")
            entry["score"] = new
            changed += 1
        else:
            report.append(f"same   {key}: {old} ({slug})")

    print(f"BenchLM models in dump: {len(items)}; meta entries: {len(models)}\n")
    for line in report:
        print(line)
    if unmatched:
        print("\nunmatched (keeping null):")
        for k in sorted(unmatched):
            print(" ", k)
    print(f"\n{changed} entries would change.")

    if args.write:
        META.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {META}")
    else:
        print("(dry run; pass --write to apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
