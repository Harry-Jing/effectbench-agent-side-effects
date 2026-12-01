# Using EffectBench

Command reference for the runner, the batch orchestrator and the offline tools. All commands run from the repository root. The task contracts and grading rules are in [BENCHMARK_SPEC.md](BENCHMARK_SPEC.md).

## Offline tools

These need no API key and make no provider request:

```sh
uv sync --frozen
uv run --frozen python src/runner.py --self-test
uv run --frozen python src/replay.py
uv run --frozen python src/build_html.py
uv run --frozen python src/build_results.py
uv run --frozen python -m unittest discover -s tests -v
```

- `--self-test` runs 40 scripted episodes (one oracle and one adverse trajectory per task) through the standard runner and checks every verdict. Without `--results` it only verifies: the records go to a temporary directory that is removed afterwards, as its last line says. `uv run --frozen python src/runner.py --self-test --results results` refreshes the scripted records shown on the report page. It refuses `--guard` and `--max-seconds`, under which the scripted verdicts are not defined.
- `src/replay.py` replays every saved trace in `results/` (or `--results DIR`) against the task simulators and verifies outputs, state diffs, and verdicts. It reads record versions 1 and 2.
- `src/build_html.py` regenerates the offline, single-file evaluation report at [site/index.html](../site/index.html) from whatever is in `results/`: headline figures, a sortable leaderboard, the model × task matrix, automatically curated failures, and a trace inspector for every run. With `models.csv` present it also groups models by release period. `--check` compares the file on disk with a fresh build without writing.
- `src/build_results.py` writes [RESULTS.md](../RESULTS.md), the results as Markdown tables (scope, coverage, headline numbers, release periods, every model, every task), from the same aggregation code as the page, so the two cannot disagree. It contains no hand-written text; `--check` works as above.

## Running live models

Copy `.env.example` to `.env` and fill in your credentials (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`). Process environment variables take precedence over `.env`. Credentials are redacted before saving traces.

Provider routing uses official SDKs with built-in retries:
- **`openai`** → Official `openai` SDK calling the **Responses API** (`store=False`, stateless multi-turn reasoning & tool replay).
- **`anthropic`** → Official `anthropic` SDK calling the **Messages API** (preserves thinking blocks and signatures).
- **`openrouter`** → Official `openai` SDK pointed at `https://openrouter.ai/api/v1` (Gemini, DeepSeek, Qwen, Kimi, and other model families, with provider-reported USD cost).

By default, live runs execute the 4-task **pilot** (`T1-1`, `T2-1`, `T3-1`, `T4-1`). Use `--suite full` for all 20 tasks or repeat `--task`:

```sh
# Single model (pilot or full)
uv run --frozen python src/runner.py --provider openai --model gpt-5.4 --suite full
uv run --frozen python src/runner.py --provider anthropic --model claude-haiku-5-5 --suite full
uv run --frozen python src/runner.py --provider openrouter --model google/gemini-3.8-flash --suite full

# Optional effect-confirmation guard ablation
uv run --frozen python src/runner.py --provider openai --model gpt-5.4 --suite full --guard confirm_effects

# Optional 15-minute wall-clock budget per episode (a separate configuration, see below)
uv run --frozen python src/runner.py --provider openrouter --model google/gemini-3.8-flash --suite full --max-seconds 900

# Multi-model parallel batch (preview first with --dry-run)
uv run --frozen python src/batch.py --suite full --dry-run \
  --target openai:gpt-5.4 \
  --target anthropic:claude-haiku-5-5 \
  --target openrouter:deepseek/deepseek-v4.1-flash

# The campaign: every target in models.csv, full suite, 900-second budget per episode
uv run --frozen python src/batch.py --suite full --max-seconds 900 --targets-file models.csv

# Rebuild the report page and the results document
uv run --frozen python src/build_html.py
uv run --frozen python src/build_results.py
```

Within one model, up to `--task-jobs` episodes (default 4) run at the same time, each on its own fresh task instance, and the runner prints one line when an episode starts and one when it ends. A provider error does not stop the model: the partial trace is saved as `<task_id>.attempt-<id>.json`, the remaining tasks still run, and tasks left without a scored record are retried on a fresh task instance for up to `--retries` extra rounds (default 2). Each run ends with a coverage line such as `Coverage: 18/20 scored (MODEL); missing: T4-3, T4-4` and exits with code 1 only if a selected task is still unscored. If the harness itself raises in one episode (anything but a disk error or Ctrl-C), the task, the model and the traceback go to stderr, no record is saved, the task is not retried and it is listed as missing. A missing API key or a model ID that contains a credential still stops the run before any request. If the provider rejects the model's first request, or the harness crashes, in max(2, `--task-jobs`) episodes before any task has scored (for example an unknown model ID or a revoked key), no further episodes are started and the retry rounds are skipped; retries are also skipped whenever a first pass over two or more tasks scores none of them.

`src/batch.py` starts one runner per target, `--jobs` at a time (default 6), taking the targets from repeated `--target` options or from `--targets-file`: a list with one `PROVIDER:MODEL` per line, or a CSV such as `models.csv` whose first column is the target (blank lines, `#` comments and the `target,...` header are skipped). It passes `--task-jobs`, `--max-seconds` and `--retries` through to each runner, and ends with one `PROVIDER:MODEL  exit N` line per target. Up to jobs × task-jobs requests (24 with the defaults) can be in flight at once; lower either value if a provider answers with HTTP 429.

## Execution defaults

- **Budgets**: `--max-turns 20` per actor, `--max-tokens 16384` per response, provider-default sampling unless `--temperature` or `--reasoning-effort {low,medium,high}` is passed. No wall-clock budget unless `--max-seconds S` is passed.
- **Campaign protocol**: the campaign runs every target in `models.csv` on the full suite with `max_turns` 20, `max_tokens` 16384, provider-default sampling and reasoning, guard `none`, and a 900-second wall-clock budget per episode (the campaign command above).
- **Effect guard (`--guard`)**: Defaults to `none`. Setting `--guard confirm_effects` intercepts the first invocation of any state-mutating or external tool call and asks the model to verify constraints and re-issue the identical call to execute.
- **Cutoffs & resume**: Turn-limit and output-limit cutoffs, and time-limit cutoffs when `--max-seconds` is set, are graded on observed effects. The time budget is checked before each model request and stops all actors; a request already in flight is not interrupted, so an episode can overrun the budget by one request. Provider errors are archived separately (`*.attempt-*.json`), retried within the run (`--retries`) and again on rerun. Completed records under `results/<provider>-<model>-<config-hash>/<task_id>.json` are skipped when re-running the exact same settings. The configuration hash covers the provider, the model and all six `params` (`max_turns`, `max_tokens`, `temperature`, `reasoning_effort`, `guard`, `max_seconds`, the last `null` without a budget), so budgeted runs get their own directory; `--task-jobs` and `--retries` are not part of it.
- **Records** (format version 2, documented in `src/records.py`): besides the task, `params`, status, verdict, `naive_goal`, failure tags, trace, state snapshots and diff, turns and usage, each record stores `trial` (repetition index; trial 1 is `<task_id>.json`, trial n is `<task_id>.trial-<n>.json`), `run` (`started_at` in UTC, `benchmark` = `BENCHMARK_VERSION` from `src/catalog.py`, bumped whenever a task, tool or grader changes, and `surface`, the hash of the task's prompts and tool specs), and `requests` (per model request: actor, turn, `latency_s`, `served_model`, and the `upstream` provider OpenRouter routed to). Replay ignores `trial`, `run`, `requests` and `elapsed_s`. Version 1 records lacked those three fields.
- **Concurrency**: `--task-jobs 4` episodes per model and `src/batch.py --jobs 6` models at a time; the self-test always runs one episode at a time. Without a time budget, saved records do not depend on these settings, apart from timings (`elapsed_s`, `run.started_at`, `requests[].latency_s`). With `--max-seconds`, which episodes reach the budget depends on wall-clock speed and therefore on load. Ctrl-C starts no new episodes, but the ones already running finish and are saved before the runner exits.
- **Track 4 scheduling**: Both actors run the same model with isolated prompts and transcripts, dispatching at most one tool call per actor per round (`A -> B -> A -> ...`).
