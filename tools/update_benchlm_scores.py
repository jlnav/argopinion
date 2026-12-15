#!/usr/bin/env python3
"""Refresh BenchLM scores and reference prices in model_meta.json.

Usage:
    python tools/update_benchlm_scores.py            # dry-run; prints a diff report
    python tools/update_benchlm_scores.py --write    # rewrite model_meta.json
    pixi run -e dev benchlm-scores                   # same thing via pixi

What it does:
1. Downloads BenchLM models and pricing datasets (or uses --snapshot and
   --pricing-snapshot for offline input). Both must load before any write.
2. For every entry in model_meta.json, resolves a BenchLM slug:
   - explicit override in ALIAS below wins (curated, incl. Argo o3/o4 aliases,
     gov/ic/dow variants, open-weight stand-ins for served-by-alcf variants);
   - otherwise falls back to the same normalization the merge uses
     (lowercase, strip non-alnum, drop a leading path segment).
   Entries that match nothing keep their existing score and are listed under
   "unmatched". Entries whose displayScore is null in the dump, or whose slug is
   in NEVER_MATCH, have their stored score *cleared* instead of left stale.
3. Matches prices independently by the same aliases and normalization. Present
   rows replace each price with a valid non-negative number or null and record
   its source; missing rows retain existing values. Excluded slugs clear prices
   as well as scores. Other or invalid explicit sources are left alone.
4. Records BenchLM in the root price_sources registry and migrates exact legacy
   URL markers, including unmatched entries. Explicit price_source takes precedence.
   A conflicting registry entry aborts without writing.
5. Writes a deterministic json file (indent=2, trailing newline) with scores
   and reference prices; unrelated metadata is left untouched.

Prices are BenchLM reference prices in USD per million tokens, not provider
charges. Zero may describe self-hosting before infrastructure costs.

Notes & honesty markers:
- CC BY-NC 4.0: do not commit the raw BenchLM dumps; this script copies only
  per-model scores and reference prices.
- `nvidia/nemotron-3-super-120b` and other "served-but-not-in-BenchLM" cases
  report null rather than fabricate a score.
- Refresh cadence: whenever providers ship new/renamed models — no more often
  than BenchLM updates (roughly weekly).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
META = ROOT / "src" / "argopinion" / "data" / "model_meta.json"
MODELS_URL = "https://benchlm.ai/data/models.json"
PRICING_URL = "https://benchlm.ai/data/pricing.json"

# meta key (as written in model_meta.json) -> BenchLM slug. Curated.
# Bare names match both the OpenAI-style id and the Argo alias.
ALIAS: dict[str, str | None] = {
    # Argo/AskSage display aliases -> BenchLM canonical slug
    "claudehaiku55": "claude-haiku-5-5",
    "claudeopus55": "claude-opus-5-5",
    "claudesonnet55": "claude-sonnet-5-5",
    "gemini38flash": "gemini-3-8-flash",
    "gemini4argon": "gemini-4-argon",
    "gpt6luna": "gpt-6-luna",
    "gpt61sol": "gpt-6-1-sol",
    "gpt61terra": "gpt-6-1-terra",
    "gpto3": "o3",
    "gpto3mini": "o3-mini",
    "gpto4mini": "o4-mini",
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


def load_items(url: str, snapshot: Path | None) -> dict[str, dict]:
    if snapshot is not None:
        data = json.loads(snapshot.read_text("utf-8"))
    else:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "argopinion-benchlm-refresh/1.0 (+https://github.com/jlnav/argopinion)"},
        )
        print(f"fetching {url} …", file=sys.stderr)
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    rows = data.get("items") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise TypeError("expected a list of items")
    items: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("slug"), str) or not row["slug"].strip():
            raise ValueError("each item must have a nonempty slug")
        if row["slug"] in items:
            raise ValueError(f"duplicate slug: {row['slug']!r}")
        items[row["slug"]] = row
    return items


def price_value(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="rewrite model_meta.json in place")
    ap.add_argument("--snapshot", type=Path, help="use a saved BenchLM models.json instead of downloading")
    ap.add_argument("--pricing-snapshot", type=Path, help="use a saved BenchLM pricing.json")
    args = ap.parse_args()

    try:
        items = load_items(MODELS_URL, args.snapshot)
        prices = load_items(PRICING_URL, args.pricing_snapshot)
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeError, TypeError, ValueError) as exc:
        print(f"error: could not load BenchLM datasets ({exc}); no metadata written", file=sys.stderr)
        return 2
    norm_index: dict[str, str] = {}
    for slug in items:
        norm_index.setdefault(norm(slug), slug)

    price_index: dict[str, str] = {}
    for slug in prices:
        price_index.setdefault(norm(slug), slug)

    meta = json.loads(META.read_text("utf-8"))
    models = meta["models"]
    sources = meta.get("price_sources", {})
    if not isinstance(sources, dict) or ("benchlm" in sources and sources["benchlm"] != PRICING_URL):
        print("error: conflicting or invalid price_sources registry; no metadata written", file=sys.stderr)
        return 2
    registry_changed = "benchlm" not in sources
    sources["benchlm"] = PRICING_URL
    meta["price_sources"] = sources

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
        if norm(key) in {norm(s) for s in NEVER_MATCH} or (slug is not None and slug in NEVER_MATCH):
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

    price_changes = int(registry_changed)
    if registry_changed:
        report.append(f"PRICE REGISTRY benchlm: {PRICING_URL}")
    excluded = {norm(slug) for slug in NEVER_MATCH}
    for key in sorted(models):
        entry = models[key]
        legacy = entry.get("price_reference_source")
        if "price_source" in entry:
            if entry["price_source"] != "benchlm":
                report.append(f"PRICE KEEP {key}: explicit source is not BenchLM")
                continue
        elif "price_reference_source" in entry and legacy != PRICING_URL:
            report.append(f"PRICE KEEP {key}: legacy source is not BenchLM")
            continue
        if legacy == PRICING_URL:
            del entry["price_reference_source"]
            entry["price_source"] = "benchlm"
            report.append(f"PRICE SOURCE {key}: migrated BenchLM reference")
            price_changes += 1
        slug = ALIAS[key] if key in ALIAS else price_index.get(norm(key))
        is_excluded = norm(key) in excluded or (slug is not None and norm(slug) in excluded)
        if is_excluded:
            row = {}
        elif slug is None or slug not in prices:
            report.append(f"PRICE KEEP {key}: no BenchLM pricing row")
            continue
        else:
            row = prices[slug]
        if not is_excluded and entry.get("price_source") != "benchlm":
            entry["price_source"] = "benchlm"
            report.append(f"PRICE SOURCE {key}: BenchLM reference")
            price_changes += 1
        for field, source in (("price_in", "inputPrice"), ("price_out", "outputPrice")):
            new = price_value(row.get(source))
            old = entry.get(field)
            if old != new:
                report.append(f"PRICE {key} {field}: {old} -> {new} (BenchLM reference, {slug})")
                entry[field] = new
                price_changes += 1

    print(f"BenchLM models: {len(items)}; pricing rows: {len(prices)}; meta entries: {len(models)}")
    print("Prices are BenchLM reference USD/1M tokens, not provider charges.\n")
    for line in report:
        print(line)
    if unmatched:
        print("\nunmatched (keeping null):")
        for k in sorted(unmatched):
            print(" ", k)
    print(f"\n{changed} scores and {price_changes} reference price fields or source labels would change.")

    if args.write:
        META.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {META}")
    else:
        print("(dry run; pass --write to apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
