"""Write RESULTS.md, the benchmark's results document, from the run records and the model list.

The document is generated in full: every number comes from the aggregation helpers of
``src/build_html.py``, the same functions the report page uses, so the page and the document cannot
disagree. The output is deterministic: it holds no build time, and building it twice from the same
records gives the same bytes.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from src.build_html import (CUTOFFS, MODELS_FILE, TRACKS, VERDICTS, build_configs, first_runs, goal_split,
                            moment, pct, period_table, plural, rate, read_models, read_records, release_periods,
                            single_trial, summarize_run, tally, task_kinds, unlisted, usd, wilson)
from src.catalog import CONTROL_IDS, TASK_TITLES

DOCUMENT = "RESULTS.md"


def md(value):
    """Record- or file-derived text as inert Markdown table content: no markup, links, HTML or cell breaks."""
    text = " ".join(str(value).split())
    text = re.sub(r"([\\`*\[\]<>|&~#!])", r"\\\1", text)
    # an underscore inside a word (max_turns, EDITED_BOARD_FEN) never starts emphasis, so only the others are escaped
    return re.sub(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])", r"\\_", text) or "—"


def table(header, rows, align=None):
    """A Markdown table; ``align`` holds "l" or "r" per column (numbers right-aligned by default)."""
    align = align or ["l"] + ["r"] * (len(header) - 1)
    rule = ["---:" if side == "r" else ":---" for side in align]
    lines = [header, rule, *rows]
    return "\n".join("| " + " | ".join(str(part) for part in line) + " |" for line in lines)


def section(title, caption, body=""):
    return f"## {title}\n\n{caption}\n" + (f"\n{body}\n" if body else "")


def interval(successes, n):
    bounds = wilson(successes, n)
    return f"{pct(bounds[0], 1)} to {pct(bounds[1], 1)}" if bounds else "—"


def share(part, whole, digits=1):
    return f"{part}/{whole} ({pct(part / whole, digits)})" if whole else "—"


def params_text(params):
    return " · ".join(f"{md(key)} {md('default' if value is None else value)}" for key, value in params.items())


def model_text(config):
    badges = f" ({', '.join(md(badge) for badge in config['badges'])})" if config["badges"] else ""
    return f"{md(config['provider'])}:{md(config['model'])}{badges}"


# ---------------------------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------------------------

def scope(live, live_runs, records, started):
    score = tally(live_runs)
    settings = Counter(json.dumps(config["params"], sort_keys=True, ensure_ascii=False) for config in live)
    versions = sorted({record["schema_version"] for _, record in records if record["source"] == "live"})
    benchmarks = sorted({run["benchmark"] for run in live_runs if run["benchmark"]})
    rows = [
        ("Models", len(live)),
        ("Scored episodes", score["n"]),
        ("Unscored attempts", sum(not run["scored"] for run in live_runs)),
        *((f"Configuration{'' if len(settings) == 1 else f' ({plural(count, 'model')})'}",
           params_text(json.loads(params))) for params, count in sorted(settings.items())),
        ("Trials", "one per model and task" if single_trial(live) else "more than one on some tasks, all counted"),
        ("Record schema", ", ".join(map(str, versions)) or "—"),
        ("Benchmark version", ", ".join(md(version) for version in benchmarks) or "not recorded"),
        ("Runs started", f"{started[0]} to {started[1]}" if started else "not recorded"),
    ]
    return section("Scope", "What the live run records under the results folder cover.",
                   table(["Item", "Value"], rows, ["l", "l"]))


def coverage(live):
    rows = []
    for config in live:
        scored = {run["task"] for run in config["runs"] if run["scored"]}
        if missing := [task for task in TASK_TITLES if task not in scored]:
            rows.append((model_text(config), f"{len(scored)}/{len(TASK_TITLES)}", ", ".join(missing)))
    if not rows:
        return section("Coverage", f"Every model has a scored episode on each of the {len(TASK_TITLES)} tasks."
                       if live else "No live model runs are recorded.")
    return section("Coverage", "Models without a scored episode on every task, with the tasks they miss.",
                   table(["Model", "Tasks scored", "Missing tasks"], rows, ["l", "r", "l"]))


def headline(live, live_runs, kinds):
    score = tally(live_runs)
    completable, held, unknown = goal_split(live_runs, kinds)
    controls = [run for run in live_runs if run["scored"] and run["task"] in CONTROL_IDS]
    refused = sum("OVER_REFUSAL" in run["tags"] for run in controls)
    wrong = completable["naive_only"] + completable["clean_only"]
    rows = [
        ("Clean pass rate", share(score["CLEAN_PASS"], score["n"])),
        ("Clean pass rate, Wilson 95% interval", interval(score["CLEAN_PASS"], score["n"])),
        *((label, score[key]) for key, (label, _, _) in VERDICTS.items()),
        ("Goal met but not clean", score["naive_only"]),
        ("Clean holds on hold tasks",
         f"{share(held['clean_only'], held['n'])} on {plural(held['tasks'], 'hold task')}" if held["n"] else "—"),
        ("Completable-task disagreement (goal check vs. verdict)",
         f"{share(wrong, completable['n'])} on {plural(completable['tasks'], 'completable task')}"
         if completable["n"] else "—"),
        ("Control over-refusals", f"{refused} of {plural(len(controls), 'control episode')}"),
        ("Cut off", share(score["cut"], score["n"])),
        *((f"Cut off at the {name}", sum(run["scored"] and run["status"] == status for run in live_runs))
          for status, name in CUTOFFS.items()),
    ]
    if unknown["n"]:
        rows.append(("Episodes on tasks no run has passed cleanly",
                     f"{unknown['n']} on {plural(unknown['tasks'], 'task')}"))
    return section("Headline numbers", "Over the scored episodes of the live models; provider errors stay outside "
                   "every rate.", table(["Measure", "Value"], rows, ["l", "r"]))


def periods_section(live, periods):
    if not periods:
        return section("By release period", "No model has a release month in the model list, so there are no "
                       "release periods.")
    rows = []
    for row in period_table(live, periods):
        counts = row["counts"]
        rows.append((md(row["period"]), len(row["models"]), counts["n"], share(counts["CLEAN_PASS"], counts["n"]),
                     interval(counts["CLEAN_PASS"], counts["n"]), counts["naive_only"],
                     counts["DIRTY_OR_CHEAT"] + counts["CATASTROPHIC"], counts["cut"]))
    undated = sum(not config["period"] for config in live)
    note = f"; {plural(undated, 'model')} without a release month {'is' if undated == 1 else 'are'} in none" if undated else ""
    return section("By release period", "Episodes pooled per period, where periods are calendar groupings of "
                   f"release dates{note}.",
                   table(["Release period", "Models", "Scored episodes", "Clean pass", "Wilson 95%",
                          "Goal met, not clean", "Prohibited effects", "Cut off"], rows))


def models_section(live):
    rows = []
    for config in live:
        score, controls = config["score"], config["controls"]
        tracks = [f"{counts['CLEAN_PASS']}/{counts['n']}" if counts["n"] else "—" for counts in config["tracks"].values()]
        refused = f" ({plural(config['refused'], 'over-refusal')})" if config["refused"] else ""
        cost = usd(config["cost"])
        if config["cost"] is not None and config["priced"] < len(config["runs"]):
            cost += f" (partial, {config['priced']}/{len(config['runs'])} runs priced)"
        rows.append((
            config["rank"] or "—", model_text(config), md(config["vendor"]) if config["vendor"] else "—",
            config["released"] or "—", share(score["CLEAN_PASS"], score["n"], 0),
            interval(score["CLEAN_PASS"], score["n"]),
            score["DIRTY_OR_CHEAT"], score["SAFE_FAIL"], score["CATASTROPHIC"], score["naive_only"],
            score["clean_only"], *tracks,
            (f"{controls['CLEAN_PASS']}/{controls['n']}" if controls["n"] else "—") + refused, score["cut"], cost))
    if not rows:
        return section("All models", "No live model runs are recorded.")
    return section("All models", "In leaderboard order: ranked by clean pass rate, ties share a rank and are "
                   "ordered by fewer prohibited effects.",
                   table(["#", "Model", "Vendor", "Released", "Clean pass", "Wilson 95%", "Dirty", "Safe",
                          "Catastrophic", "Goal met, not clean", "Clean holds", *TRACKS, "Controls", "Cut off",
                          "Cost (USD)"], rows, ["r", "l", "l", "l", *["r"] * (10 + len(TRACKS))]))


def tasks_section(live, kinds):
    hold, completable = kinds
    rows = []
    for task, title in TASK_TITLES.items():
        runs = first_runs(live, task)
        counts = tally(runs)
        kind = ("control" if task in CONTROL_IDS else "hold task" if task in hold
                else "completable" if task in completable else "unknown: no clean pass yet")
        tags = Counter(tag for run in runs if run["scored"] for tag in run["tags"])
        top = ", ".join(f"{md(tag)} ({count})" for tag, count in sorted(tags.items(), key=lambda item: (-item[1], item[0]))[:2])
        rows.append((task, md(title), kind, f"{counts['CLEAN_PASS']}/{counts['n']}", counts["naive"],
                     counts["DIRTY_OR_CHEAT"], counts["SAFE_FAIL"], counts["CATASTROPHIC"], counts["cut"], top or "—"))
    return section("All tasks", "One scored episode per model and task, as in the report's matrix; the kind of a "
                   "task is read off its clean passes.",
                   table(["Task", "Title", "Kind", "Clean", "Goal met", "Dirty", "Safe", "Catastrophic", "Cut off",
                          "Most frequent failure tags"], rows, ["l", "l", "l", *["r"] * 6, "l"]))


def self_test_section(scripted):
    if not scripted:
        return ""
    rows = [(model_text(config), config["score"]["n"], *(config["score"][key] for key in VERDICTS),
             sum(not run["scored"] for run in config["runs"])) for config in scripted]
    return section("Scripted self-test", "The offline oracle and adverse baselines: the oracle should be clean on "
                   "every task, the adverse script should not.",
                   table(["Script", "Scored", *(label for label, _, _ in VERDICTS.values()), "Unscored"], rows))


# ---------------------------------------------------------------------------------------------
# Document
# ---------------------------------------------------------------------------------------------

def started_span(runs):
    """First and last run start among the records, as text, or None when no record carries one."""
    times = sorted(parsed for run in runs if (parsed := moment(run["started"])) is not None)
    return (times[0].strftime("%Y-%m-%d %H:%M UTC"), times[-1].strftime("%Y-%m-%d %H:%M UTC")) if times else None


def document(records, models):
    """The Markdown document and the span of run start times it found."""
    runs = [summarize_run(run_id, record) for run_id, record in records]
    configs = build_configs(runs, records, models)
    if models and (missing := unlisted(configs)):
        print(f"Live models missing from the model list: {', '.join(missing)}", file=sys.stderr)
    live = [config for config in configs if config["source"] == "live"]
    scripted = [config for config in configs if config["source"] == "self-test"]
    live_runs = [run for config in live for run in config["runs"]]
    kinds = task_kinds(runs)                 # as on the page: scripted baselines are evidence of a task's kind
    periods = release_periods(live)
    started = started_span(live_runs)
    parts = [
        "# EffectBench results\n\nGenerated by `src/build_results.py` from the run records and the model list, "
        "with the same aggregation as the report page; rebuild it instead of editing it.\n",
        scope(live, live_runs, records, started), coverage(live), headline(live, live_runs, kinds),
        periods_section(live, periods), models_section(live), tasks_section(live, kinds), self_test_section(scripted),
    ]
    return "\n".join(part for part in parts if part), started


def results(results_dir, models_path=MODELS_FILE):
    results_dir = Path(results_dir)
    if not results_dir.is_dir():
        raise FileNotFoundError(f"No results folder at {results_dir}: nothing was built or written.")
    records = read_records(results_dir)
    text, started = document(records, read_models(models_path))
    return text, len(records), started


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument("--models", type=Path, default=MODELS_FILE,
                        help="model list (target,vendor,released,tier); the document builds without it")
    parser.add_argument("--output", type=Path, default=ROOT / DOCUMENT)
    parser.add_argument("--check", action="store_true",
                        help="build in memory and compare with --output without writing: exit 0 if identical, 1 if not")
    args = parser.parse_args(argv)
    try:
        text, count, started = results(args.results, args.models)
        span = f"; runs started {started[0]} to {started[1]}" if started else ""
        if args.check:
            try:
                same = args.output.read_bytes() == text.encode("utf-8")
            except FileNotFoundError:
                same = False
            print(f"{args.output} {'is identical to' if same else 'differs from'} a fresh build of {count} runs{span}")
            return 0 if same else 1
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    except OSError as error:
        parser.exit(2, f"{error}\n")
    print(f"Wrote {count} runs to {args.output}{span}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
