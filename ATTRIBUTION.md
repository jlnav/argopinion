# Third-Party Notices

## BenchLM

The benchmark scores and reference prices imported into `src/argopinion/data/model_meta.json`
are drawn from [BenchLM](https://benchlm.ai), specifically its downloadable `models.json`
and `pricing.json` datasets.

BenchLM data is licensed **CC BY-NC 4.0** (non-commercial use only, attribution required):

> Data from BenchLM.ai — https://benchlm.ai — licensed under CC BY-NC 4.0
> (https://creativecommons.org/licenses/by-nc/4.0/)

Attribution is also shown in the app's Models table legend and in `README.md`.

argopinion is intended for internal ANL/DOE research use and carries no commercial
redistribution rights to BenchLM data. If you are redistributing argopinion, keep this
notice and confirm your use satisfies the CC BY-NC 4.0 terms.

## Refreshing BenchLM scores and reference prices

Run the bundled refresh tool through pixi (no other BenchLM tooling required):

    pixi run -e dev benchlm-scores                    # dry-run report
    pixi run -e dev benchlm-scores --write            # apply scores and prices to model_meta.json
    pixi run -e dev benchlm-scores --snapshot <models.json> --pricing-snapshot <pricing.json>  # offline

By default the tool downloads BenchLM's `data/models.json` and `data/pricing.json`.
Supply both snapshot options to run fully offline; either option replaces the download
for its dataset. Both datasets must load successfully before any write. Do not commit
raw BenchLM dumps.

The tool maps model ids to BenchLM slugs using normalization and a curated `ALIAS`
table (including government variants and open-weight equivalents). Scores use
`displayScore`, not `rawOverallScore` or legacy `overallScore`. A missing model or
stale alias keeps its existing score; a null `displayScore` or explicitly excluded
model clears it. Prices are matched independently: a missing pricing row keeps
existing values, while a present row replaces each input/output price with a valid
non-negative number or null and records its source. In the source-registry format,
`model_meta.json` registers price sources in root-level `price_sources`; each model
entry identifies its source with `price_source`, using `benchlm` for BenchLM reference
prices rather than repeating the source URL. Excluded models have their prices
cleared. The report describes changes and retained values. Other metadata such as
`priority`, `recommended`, `context_length`, and display names is retained, though
`--write` serializes the whole JSON file.

For non-ALCF models, the Models dashboard and CLI use verified BenchLM reference
prices in USD per million input or output tokens for the model, sometimes a base-model
alias; these are not necessarily provider charges. A BenchLM zero may represent
self-hosting before infrastructure costs, not free provider service. ALCF-hosted
models are the on-prem exception: the dashboard and CLI show free input and output
pricing and use zero for price sorting, regardless of BenchLM reference prices.
Re-run the tool when providers ship new or renamed models, or before a release.
