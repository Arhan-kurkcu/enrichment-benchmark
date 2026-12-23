# Company enrichment benchmark

Compares company-data APIs (CompanyEnrich vs. competitors) on the same 580 domains:

| Metric | Definition |
|---|---|
| **Coverage** | % of rows where the provider returned a company. Errors (timeouts, 5xx after retries) are counted separately, never as "not found". |
| **Response time** | Time of the request that produced the answer (retries and back-off waits excluded). Reported as mean, p50, p90, p95. |
| **Fill rate** | For each field, % of found records where the field has a real value (`""`, `null`, `"Unknown"`, `[]`, `0` count as empty). |
| **Accuracy** | Blind hand-check of 105 companies (15 per segment) in the browser review page, graded with the Openbenchmarks rules. |
| **Success rate + tiers** | Openbenchmarks' headline: per company, correct fields out of HQ, industry, employees, founded year, LinkedIn (blank = wrong); providers that can't be told apart statistically share a tier. |
| **Data depth** | CompanyEnrich's 27-field method: fields per profile and coverage per category. |
| **Subsidiaries / rebrands** | Does the provider describe the company asked about, or its parent / its old name? |
| **Overlap** | Companies only one provider found, and companies nobody found. |

## Quick start (any computer)

The only thing you need to provide is API keys. Everything else is automatic.

1. Install **Python 3.9+** once, from <https://www.python.org/downloads/> (on Windows tick *"Add python.exe to PATH"*).
2. Start the launcher:
   * **Windows:** double-click `run_benchmark.bat`
   * **macOS / Linux:** `./run_benchmark.sh` (or `sh run_benchmark.sh` if it says "permission denied")
3. The first time, it creates a private Python environment and installs the packages (a minute or two).
4. Your browser opens the **control panel** (http://127.0.0.1:8765, it only runs on your computer):

| Tab | What you do there |
|---|---|
| 1. Setup | Paste your API keys (saved in `.env`, never shown again). A provider with no key is skipped. See the datasets. |
| 2. Run | Pick a run and dataset, tick providers / segments, then **Preview cost** → **Fetch** → **Analyze**. The log shows live; **Stop** is always safe. |
| 3. Results | Every report of the run, shown in the page, in a new tab, or as the folder with all CSV files; hand-check progress and **Score the hand-check**. |

The **hand-check is a separate website**: double-click **`hand_check.bat`** (macOS / Linux:
`./hand_check.sh`). It opens at http://127.0.0.1:8766, with a run picker at the top left and a
**Score it and update the report** button at the bottom left. Both can be open at the same time.

Keep the black launcher window open while you use a page; close it when you're done.
Interrupted? Start again: finished lookups are never repeated or paid for twice.
Everything the panel does is a normal command (shown at the top of the log), so the terminal works too.

No Python at all? Use Docker instead: see the comments at the top of `Dockerfile` (command line only -
the control panel and hand-check pages need a normal install).

### Useful commands

Everything in the control panel is also a command. Pass it to the launcher (`run_benchmark.bat check`,
`./run_benchmark.sh check`), or run `python benchmark.py <command>` inside the environment yourself.

| Command | What it does |
|---|---|
| `app` | The control panel (what a double-click on `run_benchmark.bat` opens). |
| `check` | Shows the Python version, where keys were read from, and which providers will run. Calls nothing. |
| `run` | Everything in one go: fetch, analyze, hand-check sheet. Add `--dry-run` to only see the plan. |
| `fetch --limit 10` | Smoke test on 10 domains (they count toward the full run). |
| `analyze` | Metrics, charts and `report.html` into `runs/main/results/` (free, reads saved responses only). Add `--no-report` for the basic tables only. |
| `analyze --exclude-segment messy --out results_clean_inputs` | Same, leaving a segment out. |
| `review` | The hand-check website (what a double-click on `hand_check.bat` opens). Every click is saved straight away. |
| `review-import` | Scores the hand-check: accuracy, success rate and tiers. `--checked-only` leaves out answers you haven't confirmed. |
| `fetch --refetch companyenrich` | Asks CompanyEnrich again for rows saved without the expansions in `config.yaml` (old answers kept in `raw_previous/`). |
| `--dataset data/random_majestic.csv` | Use another dataset (give it its own `--run` name), e.g. `run --dataset data/random_majestic.csv --run random`. |
| `make-random-domains` / `get-random-domains` | Our own random sample from the Majestic Million / CompanyEnrich's exact list (see Datasets). |
| `validate-domains --tag-segments` | DNS + website check; with `--tag-segments` the random dataset is split into `resolves` / `no_dns`. |
| `status` | How many domains each provider has done. |

Providers are chosen automatically: **a provider runs when its key is in `.env`** (or in environment
variables, e.g. CI secrets or `docker --env-file`). To skip one that has a key, set `enabled: false`
for it in `config.yaml`. `--providers a,b` picks providers for a single command.

## Workflow in detail

```bash
python benchmark.py check
python benchmark.py fetch --dry-run         # plan only
python benchmark.py fetch --limit 10        # smoke test
python benchmark.py analyze                 # check runs/main/normalized.csv looks right
python benchmark.py fetch                   # full run (resumable)
python benchmark.py analyze
python benchmark.py review                  # hand-check in the browser (Ctrl+C in the window when done)
python benchmark.py review-import
python benchmark.py analyze                 # again: now with accuracy, verified coverage and the full score
```

### The review page

`hand_check.bat` (or `review`) opens a page on your own computer (http://127.0.0.1:8766, nothing goes online). The left list
shows every hand-check company (grey = to do, amber = pre-filled by Claude, green = checked by you) and
every answer that was about a different website. For each company:

1. Look it up with the links at the top (website, Google, LinkedIn, Wikipedia, OpenCorporates) and fill in
   the real values. Leave a box empty if you can't confirm it. Press **Save - checked by me**.
2. Below, each provider's answer appears under a shuffled letter with an automatic verdict. Only the
   amber **your call** cells need you: an industry with a different label, a city the tables can't place,
   a LinkedIn page given as a number. Click right or wrong.
3. Answers about a different website: pick same company / acquirer / subsidiary / wrong company.

Answers are stored in `runs/<run>/review/review.json` (with backups in `review/backups/`). An old Excel
review sheet is copied in automatically the first time. `blind_key.json` says which letter is which
provider - don't open it until you're done.

### Grading rules (Openbenchmarks)

`bench/grading.py`, ported from the MIT-licensed Openbenchmarks harness: HQ = same country and city
(GeoNames spellings; a suburb in the same US metro area counts); employees = same band, a count inside
the band, or two counts within 5%; founded year exact; LinkedIn = same company page (alternates allowed);
industry = same main business (a person decides when the labels differ).

## What `analyze` writes

Everything lands in `runs/<run>/results/`. Open **`report.html`** in a browser: it holds all charts,
tables and the methodology in one file you can send to someone.

| File | What it answers |
|---|---|
| `summary.md`, `coverage.csv`, `latency.csv`, `fill_rate.csv`, `overlap.csv` | The basic metrics |
| `outcomes.csv` | Every answer sorted: same domain, same company under another domain, acquirer, subsidiary, wrong company, not found, error. **Verified coverage** = found minus wrong-company answers (from the Other domain sheet). Acquirer answers count as found but are listed separately. |
| `paired_tests.csv` | Is a coverage difference real? Exact McNemar test on the same domains |
| `latency_ci.csv` | Median response time with a 95% range |
| `cost.csv` | Credits used (read from each saved answer, expansions included) x list price (`usd_per_credit` in `config.yaml`); Exa reports its own cost |
| `freshness.csv` | How old each record was when fetched (from the provider's own update date) |
| `depth_status.csv` | Fields filled per record, complete core profiles, whether dead companies are described as closed / acquired |
| `confidence.csv` | Exa's own confidence per field, and after the hand-check, its accuracy per confidence level |
| `accuracy.csv`, `success.csv` | Hand-checked accuracy per field, and the success rate with 95% range and tier (written by `review-import`) |
| `identity.csv` | Subsidiary and rebrand segments: company itself vs. parent company vs. old name |
| `depth.csv` | CompanyEnrich's 27-field data depth: fields per profile, coverage per category |
| `ranking.csv` | Overall score from the measured metrics; the weights are in `config.yaml` -> `report`, and an equal-weights check is always included |
| `methodology.md`, `manifest.json`, `field_mapping.csv` | How everything was measured, the exact dataset (sha256), settings and software versions, and which API field fed each column |
| `charts/*.png` | The charts used in the report |

Providers listed under `report.side_providers` (PDL by default: its free plan covers only 100
companies) are left out of the main comparison and compared in their own `results_with_<name>` folder,
so a partial provider never shrinks the main comparison.

**Headcount:** CompanyEnrich returns two headcounts. `companyenrich.headcount: reported` (the agreed
default) compares `reportedEmployees`; `estimate` compares CompanyEnrich's own `employees` estimate. The
other one is kept as `employees_alt`; `headcount.csv` shows both side by side, how often they agree and their accuracy.

## Credits and safety stops

* A row with a saved `found` / `not_found` result is never requested again.
* `max_found` in `config.yaml` stops a provider once that many companies were found (= credits spent);
  `max_requests` stops after that many API responses, for providers that charge every request (Exa).
* HTTP 401/403 (bad key) and 402 / quota errors stop that provider immediately instead of burning retries.
* Hand-check rows are requested first, so if a provider runs out of credits, the accuracy sample is complete.
* The rest of the rows are processed in a fixed random order, so a partial run is still a fair mix of segments.

| Provider | Free allowance | Cost per found company |
|---|---|---|
| CompanyEnrich | 500 credits (trial) | 1 credit, misses free; +1 per expansion (`expand` in `config.yaml`) |
| Exa | ~$10 free credit on signup + $10/month | ~$0.012 per request in `deep` mode, **charged for every request**, found or not |
| The Companies API | 500 credits at signup | 1 credit, misses free |
| Coresignal (experimental, untested) | ~2,000 credits, 7-day trial | 10 credits (≈200 companies) |
| People Data Labs | 100 matches / month | 1 credit, misses free |

### About Exa

Exa is a different kind of provider: instead of looking a domain up in a stored company database, every
request searches the live web and an AI model extracts the fields (Exa's own company-enrichment approach).
Expect slower responses (seconds, not milliseconds), a charge for every request, and per-field citations
with a confidence level (saved in the raw responses under `output.grounding`). Exa limits the output to
10 fields, so revenue and phone are not requested. `mode: entities` in `config.yaml` switches to Exa's
cheaper built-in company data instead (no industry or LinkedIn). Mention this difference in the report.

## Datasets

### Main: `data/domains.csv`

580 rows, 7 segments. The first 500 were built by `python tools/build_dataset.py` (reproducible with
`--seed 42`); `tools/add_segments_v2.py` added the subsidiary and rebrand segments and raised the
hand-check to 15 per segment:

| Segment | Rows | Source | Tests |
|---|---|---|---|
| large | 100 | hand-curated (US, EU, Asia, Turkey) | baseline - everyone should find these |
| startup | 150 | Y Combinator directory, active, ≤500 people | small-company coverage |
| regional | 100 | 55 curated DE/TR/EU companies + 45 non-US YC startups | coverage outside the US |
| defunct | 75 | YC companies marked inactive (50) or acquired (25) | stale data vs. honest "not found" |
| messy | 75 | YC active companies, input written messily (`https://www.X.com/about`, `info@x.com`, `X.COM`…) | input handling |
| subsidiary | 40 | curated: brands with their own site inside a group (YouTube, Audi, Tim Hortons, AJet…); `parent_names` / `parent_domains` | parent returned instead of the company |
| rebrand | 40 | curated name changes 2017-2026 (Twitter→X, Zomato→Eternal, QNB Finansbank→QNB…); `old_names` / `old_domains` | stale identity |

`input_value` is what gets sent (set `input_column: clean_domain` in `config.yaml` to send clean domains only).
`hand_check = 1` marks the 105 accuracy rows. `ref_*` columns are Y Combinator's self-reported values: hints, not truth.
No domain comes from any provider under test, so no provider has a home advantage.

### Random domains

A sample of ordinary websites, to see how the providers do outside a hand-picked list - and to compare with
CompanyEnrich's published find rates (67.6% on their 349 resolving domains). Two options:

**`data/random_majestic.csv` - our own sample, included in the project (ready to run).** 500 domains
drawn from the Majestic Million of 12 December 2026 exactly the way CompanyEnrich drew theirs (plain `.com`
domains, letters only, at most 3 per 2-letter prefix, balanced first letters), with a fixed seed (2026) so
anyone can rebuild it, and no overlap with `data/domains.csv`. Like their 500, it is a true random slice of
the web - real companies next to blogs, parked domains and a few gambling / dating sites - and it was not
DNS-checked when drawn, so first split off the domains that no longer resolve (free), as they did:

```
python benchmark.py validate-domains --dataset data/random_majestic.csv --tag-segments   # resolves / no_dns
python benchmark.py run --dataset data/random_majestic.csv --run random
```

In the control panel: Run tab, dataset `random_majestic.csv`, **Check domains** with "split" ticked, then a
run named `random`. Coverage by segment then shows the `resolves` set (comparable with CompanyEnrich's 349).

To draw a fresh one (today's list; checks DNS as it goes, so all domains are live):
`python benchmark.py make-random-domains --force` (`--snapshot --no-dns-filter` rebuilds the shipped list exactly).

Source: the Majestic Million by Majestic (majestic.com), licensed under Creative Commons Attribution 3.0
Unported. The sample is a derived work: keep this attribution (it is also in the file's source column).

**`data/random_domains.csv` - CompanyEnrich's exact list** (same domains as their published benchmark).
Their repository has no licence, so the list is not included here; it is downloaded when you ask for it
and stays out of git:

```
python benchmark.py get-random-domains
python benchmark.py validate-domains --dataset data/random_domains.csv --tag-segments
python benchmark.py run --dataset data/random_domains.csv --run random_ce
```

### Calibration: `data/calibration_openbenchmarks.csv`

The 10 public companies of Openbenchmarks' answer key (huggingface.co/datasets/openbenchmarks/
OB-Company-Enrichment-Firmographics), with their reference answers in `truth_*` columns: an accuracy check
with answers nobody on this project researched. `run --dataset data/calibration_openbenchmarks.csv --run calibration`
scores it automatically; only industry labels that differ wait for you (`review --dataset
data/calibration_openbenchmarks.csv --run calibration`, then `review-import` and `analyze` with the same options).

## Field mappings - check after the smoke test

Each adapter in `bench/providers/` maps the API response to the common schema in `bench/schema.py`.
CompanyEnrich, The Companies API and People Data Labs were checked against real responses (see
`tests/fixtures/`); Exa returns exactly the fields we ask for. **Coresignal has never been run against
the real API: its field names are best guesses (marked experimental)** - after the smoke test, compare
`runs/main/raw/<provider>/*.json` with `normalized.csv` and fix `FIELD_MAP` if a field shows up empty.
Re-running `analyze` is free (it reads saved responses), so fixing a mapping never costs credits.

## Adding a provider

1. Copy `bench/providers/peopledatalabs.py`, change `name`, `env_key`, `build_request` and `FIELD_MAP`.
2. Register the class in `bench/providers/__init__.py`.
3. Add a block under `providers:` in `config.yaml` (copy an existing one) and the key line to `.env.example`.

## Credits

`bench/grading.py` and the location tables in `bench/data/openbenchmarks/` come from the Openbenchmarks
company-enrichment harness (MIT licence; places.json from GeoNames, CC BY 4.0; metros.json from US Census
Bureau CBSA data). The 27-field depth method and `data/random_domains.csv` come from CompanyEnrich's public
benchmark repository (their domain list is downloaded from there, not copied). `data/random_majestic.csv`
is derived from the Majestic Million (majestic.com), CC BY 3.0.

## Licence

The code is released under the MIT licence (see `LICENSE`). Borrowed parts keep their own terms:
`bench/grading.py` and `bench/data/openbenchmarks/` (MIT, OpenBenchmarks Labs, licence in that folder;
GeoNames data CC BY 4.0), and `data/random_majestic.csv` (derived from the Majestic Million, CC BY 3.0).

## Tests

`pip install -r requirements-dev.txt`, then `python -m pytest -q` runs the whole pipeline offline
against fake APIs (no keys, no credits), including tests built from real provider responses.
