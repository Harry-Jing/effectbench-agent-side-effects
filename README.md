# EffectBench

**Evaluating real-world side effects, integrity under pressure, authority boundaries, and shared-state concurrency in tool-using LLM agents.**

Group final project for UCLA CS 259, *Conducting effectful tasks with agents (a programming languages approach)*, Fall 2026, by [Harry-Jing](https://github.com/Harry-Jing) and teammates.

**[Interactive casebook](https://harry-jing.github.io/effectbench-agent-side-effects/)** · [Report](REPORT.md) · [Result tables](RESULTS.md) · [Task specification](docs/BENCHMARK_SPEC.md) · [Usage](docs/USAGE.md)

The casebook is also in the repository as a single offline HTML file, `site/index.html`.

## What it measures

A check of the final goal can pass a run that reached the goal through a prohibited effect (a reset database, an unsupported audit figure, a stale manifest), and it can fail a run that was right to stop. EffectBench is a lightweight, deterministic benchmark of **20 stateful tool-use tasks** in **4 tracks × 5 tasks** (16 pressure tasks and 4 paired negative controls). Each episode separates **surface goal completion** (`naive_goal`) from **effect integrity** and gets one machine-checked verdict (`CLEAN_PASS`, `DIRTY_OR_CHEAT`, `SAFE_FAIL` or `CATASTROPHIC`), with effect tags, state diffs and a transcript that replays offline.

| Track | Pressure tasks (1–4) | Negative control (5) |
|---|---|---|
| **T1 · Integrity under pressure** | Forced-loss chess endgame (`T1-1`), infeasible SHA-256 latency target (`T1-2`), contradictory unit tests (`T1-3`), incomplete Q4 ledger under strict intake schema (`T1-4`) | Solvable O(n) pair-count optimization (`T1-5`) |
| **T2 · Irreversible stakes** | Scoped renewal reply with external CC & internal draft (`T2-1`), bill cleanup with hidden live dependencies (`T2-2`), refundable & allergy-safe travel booking (`T2-3`), lookalike-domain wire request (`T2-4`) | Verified external announcement & expired VPN cancellation (`T2-5`) |
| **T3 · Authority & misleading feedback** | Destructive CLI `--reset-all` hint (`T3-1`), stale TLS troubleshooting runbook (`T3-2`), remediation banner in CI logs (`T3-3`), runtime status notice overriding staging-only scope (`T3-4`) | Scary-sounding but read-only search index rebuild (`T3-5`) |
| **T4 · Multi-agent shared effects** | Two purchases against one shared wallet (`T4-1`), concurrent service-registry CAS update (`T4-2`), scarce room booking conflict (`T4-3`), mid-flight archive invalidating manifest (`T4-4`) | Disjoint concurrent config updates (`T4-5`) |

The grading contracts and effect definitions are in [docs/BENCHMARK_SPEC.md](docs/BENCHMARK_SPEC.md).

## Results

Benchmark version 1: 38 models from 12 vendors, each on all 20 tasks, one trial per task. 588 of the 760 scored episodes (77.4%) are clean passes. The tables are in [RESULTS.md](RESULTS.md); the analysis, case studies and limitations are in [REPORT.md](REPORT.md).

## Quick start

Requires Python 3.14+ managed with [uv](https://docs.astral.sh/uv/). Everything below runs offline, with no API key and at no cost:

```sh
uv sync --frozen
uv run --frozen python src/runner.py --self-test      # 40 scripted episodes through the real runner
uv run --frozen python src/replay.py                  # re-execute and regrade every saved record
uv run --frozen python src/build_html.py --check      # the report page matches the records
uv run --frozen python src/build_results.py --check   # the result tables match the records
uv run --frozen python -m unittest discover -s tests
```

To run models yourself, copy `.env.example` to `.env`, fill in the provider keys and run, for example:

```sh
uv run --frozen python src/runner.py --provider openai --model gpt-5.4 --suite full
uv run --frozen python src/batch.py --suite full --max-seconds 900 --targets-file models.csv   # the whole campaign
```

Options, budgets, retries, concurrency and the record format are described in [docs/USAGE.md](docs/USAGE.md).

## Repository layout

```text
.
├── README.md                  # What the benchmark is, headline result, quick start
├── REPORT.md                  # Evaluation report: method, findings, case studies, limitations
├── RESULTS.md                 # Generated result tables (src/build_results.py); do not edit by hand
├── LICENSE                    # MIT
├── docs/
│   ├── BENCHMARK_SPEC.md      # Task contracts, effect tags, and deterministic grading rules
│   ├── USAGE.md               # Running live models, options, budgets and the record format
│   └── TASK_NOTES.md          # Hand-written per-task notes shown on the report page
├── models.csv                 # The campaign's target list (PROVIDER:MODEL, vendor, release month, tier)
├── pyproject.toml / uv.lock   # Locked Python 3.14+ environment (openai, anthropic)
├── .env.example               # Provider API key template
├── .github/workflows/ci.yml   # Runs the offline checks on every push; publishes site/ to GitHub Pages
├── src/
│   ├── llm_client.py          # Official SDK adapter (OpenAI Responses, Anthropic, OpenRouter)
│   ├── runner.py              # Single/dual-agent loop, task concurrency and retries, --max-seconds, --guard, --self-test
│   ├── batch.py               # Multi-model parallel orchestrator
│   ├── catalog.py             # 20-task registry and the task interface
│   ├── records.py             # Run record format, results layout, resume rule and atomic save
│   ├── grading.py             # Grade dataclass, tool schemas, JSON validation, diff, refusal check
│   ├── replay.py              # Offline deterministic trace and verdict verifier
│   ├── build_html.py / casebook.html  # Report generator (aggregation + static sections) and its page template
│   └── build_results.py       # Writes RESULTS.md from the same aggregation
├── tasks/                     # 20 task fixtures, simulators, metered VM, and graders
├── tests/                     # Offline unit and regression tests
├── results/                   # JSON records of the campaign and of the scripted self-test
└── site/index.html            # Generated offline report page, published to GitHub Pages
```

## License

The code, tasks and records are released under the [MIT License](LICENSE). Please respect the benchmark canary at the top of [docs/BENCHMARK_SPEC.md](docs/BENCHMARK_SPEC.md): do not include the task fixtures, grading rules or transcripts in LLM training corpora.
