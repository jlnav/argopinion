# Third-Party Notices

## BenchLM

The benchmark scores bundled in `src/argopinion/data/model_meta.json` are drawn from
[BenchLM](https://benchlm.ai), specifically the `scores` published in their downloadable
leaderboard export (`https://benchlm.ai/data/leaderboard.json` / `models.json`).

BenchLM data is licensed **CC BY-NC 4.0** (non-commercial use only, attribution required):

> Data from BenchLM.ai — https://benchlm.ai — licensed under CC BY-NC 4.0
> (https://creativecommons.org/licenses/by-nc/4.0/)

Attribution is also shown in the app's Models table legend and in `README.md`.

argopinion is intended for internal ANL/DOE research use and carries no commercial
redistribution rights to BenchLM data. If you are redistributing argopinion, keep this
notice and confirm your use satisfies the CC BY-NC 4.0 terms.

## Refreshing BenchLM scores

Run the bundled refresh tool (no other BenchLM tooling required):

    python tools/update_benchlm_scores.py            # dry-run diff
    python tools/update_benchlm_scores.py --write    # rewrite src/argopinion/data/model_meta.json

The tool downloads BenchLM's public `data/models.json`
(<https://benchlm.ai/data/models.json>), maps our model ids to BenchLM slugs
(same normalization `meta.py` uses, plus a curated `ALIAS` table for ALCF/Argo
aliases, gov variants, and open-weight equivalents), and only rewrites the
`score` fields. Everything else in the file — `priority`, `recommended`,
`context_length`, display names — is preserved byte-for-byte.

The tool reports three outcomes per entry: `same` (no change),
`UPDATE` (newer score), `NO-SCORE`/`unmatched` (kept as-is). Re-run it when
anthropic/argo/asksage/alcf ship new models, or before cutting a release.

Scores are `displayScore` — BenchLM's published headline number, not their
also-present `rawOverallScore` or legacy `overallScore` compatibility fields.
Entries that map to a BenchLM slug whose `displayScore` is null are left as-is
rather than populated with a misleading value.
