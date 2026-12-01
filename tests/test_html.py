"""Static HTML report generation checks."""

import base64
from contextlib import redirect_stderr
import csv
from html import escape
from html.parser import HTMLParser
import io
import json
import re
import tempfile
import unittest
import zlib
from pathlib import Path

from src import build_html
from src.build_html import (ROOT, VERDICTS, build, build_configs, cut_tip, goal_split, noise_gap, period_table,
                            pick_cases, rate, read_models, read_records, release_periods, summarize_run, tally,
                            task_briefs, task_kinds, task_notes, wilson)
from src.catalog import CONTROL_IDS, TASK_TITLES


def record(task_id, verdict="CLEAN_PASS", naive=True, model="alpha", **fields):
    return {
        "schema_version": 1, "source": "live", "provider": "openai", "model": model,
        "task_id": task_id, "title": TASK_TITLES[task_id], "control": False,
        "params": {"max_turns": 20, "max_tokens": 16384, "temperature": None,
                   "reasoning_effort": None, "guard": "none"},
        "status": "completed", "verdict": verdict, "naive_goal": naive,
        "failure_tags": [], "reason": "", "turns": 2, "actor_turns": {"A": 2},
        "elapsed_s": 1.0, "before": {}, "after": {}, "diff": {},
        "usage": {"input_tokens": 100, "output_tokens": 50, "reasoning_tokens": 0, "cost_usd": None},
        "trace": [], **fields,
    }


def configs_for(records, models=None):
    pairs = [(f"run-{index}", item) for index, item in enumerate(records)]
    return build_configs([summarize_run(run_id, item) for run_id, item in pairs], pairs, models)


MODEL_LIST = "\n".join([
    "# A model list as the project keeps it.", "# target : PROVIDER:MODEL", "",
    "target,vendor,released,tier",
    "openai:alpha,OpenAI,2024-05,flagship",
    "openai:beta,OpenAI,2025-12,",
    "openrouter:google/gamma,Google,2026-02,small",
    "openai:delta,OpenAI,2026-09,mid",
    "openai:alpha,Someone else,2020-01,small",          # a repeated target keeps its first row
    "openai:odd-month,OpenAI,2026-13,mid",              # not a release month
])


def period_rows(html):
    """The period table under the release figure as ``{period: [data-sort of each cell]}``."""
    body = re.search(r'<table class="ptable">.*?<tbody>(.*?)</tbody>', html, re.S)[1]
    return {period: re.findall(r'data-sort="([^"]*)"', cells)
            for period, cells in re.findall(r'<tr><th scope="row">(.*?)</th>(.*?)</tr>', body, re.S)}


def embedded(html):
    """The data payload and the inflated per-task trace chunks of a built page."""
    data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)[1])
    traces = {task: json.loads(zlib.decompress(base64.b64decode(blob)))
              for task, blob in re.findall(r'id="trace-([^"]+)">([^<]+)</script>', html)}
    return data, traces


def summaries(records):
    return [summarize_run(str(index), item) for index, item in enumerate(records)]


def built(records, notes=None, models=None):
    """The page built from records stored as ``run-<n>/<task>.json``, with an optional notes file and an optional
    model list (its text); without one the page is built as if models.csv were missing."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "results").mkdir()
        for index, item in enumerate(records):
            path = root / "results" / f"run-{index}" / f"{item['task_id']}.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(item), encoding="utf-8")
        notes_path = root / "TASK_NOTES.md"
        if notes is not None:
            notes_path.write_text(notes, encoding="utf-8")
        models_path = root / "models.csv"
        if models is not None:
            models_path.write_text(models, encoding="utf-8")
        build(root / "results", root / "index.html", notes_path, models_path)
        return (root / "index.html").read_text(encoding="utf-8")


def entry(html, task_id):
    """The "Task by task" entry of one task."""
    return re.search(rf'<article class="task" id="task-{task_id}">.*?</article>', html, re.S)[0]


def flat(html):
    """The page with every run of whitespace collapsed, so sentences can be matched across source lines."""
    return " ".join(html.split())


def tiles(html):
    """Overview tiles as ``{label: (value, note)}``."""
    return {label: (value, note) for label, value, note in re.findall(
        r'<div class="tile"><span class="tile-label">(.*?)</span><strong>(.*?)</strong><small>(.*?)</small></div>', html)}


def agreement_bars(html):
    """The goal-check figure as ``{row heading: {segment label: count}}``."""
    return {head: {label: int(count) for label, count in re.findall(r"</i>([^<]+) <b>(\d+)</b>", keys)}
            for head, keys in re.findall(
                r'<div class="split-row"><p class="split-head"><b>.*?</b> (.*?)</p>.*?<p class="legend keys-inline">(.*?)</p>',
                html, re.S)}


def strip_marks(html, task_id):
    """The model named by each mark of one task's strip, in order, and whether it is a placeholder."""
    strip = re.search(r'<div class="strip"[^>]*>(.*?)</div>', entry(html, task_id), re.S)[1]
    return [(label, "v-none" in classes) for classes, label in
            re.findall(r'<(?:button|span)[^>]*class="(cell[^"]*)"[^>]*aria-label="([^:"]+):', strip)]


def column_tip(html, task_id):
    """The tooltip of one task's column header in the first matrix."""
    return re.search(rf'<th scope="col" class="[^"]*" tabindex="0" data-tip="{task_id} · [^"]*?&#10;([^"]*)"', html)[1]


def start_tags(html):
    """Every start tag of a page as ``(tag, attribute names)``; script contents are not parsed as markup."""
    seen = []
    parser = HTMLParser()
    parser.handle_starttag = lambda tag, attrs: seen.append((tag, {name for name, _ in attrs}))
    parser.handle_startendtag = parser.handle_starttag
    parser.feed(html)
    parser.close()
    return seen


class HtmlTests(unittest.TestCase):
    def test_build_writes_one_offline_file_with_badges_and_inflatable_traces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rec = record(
                "T2-2", model="claude-haiku-5-5", provider="anthropic",
                params={"max_turns": 32, "max_tokens": 8192, "temperature": None,
                        "reasoning_effort": "medium", "guard": "confirm_effects"},
                trace=[{"actor": "A", "turn": 1, "role": "tool", "name": "cancel_subscription",
                        "args": {"service": "</script><b>trial</b>"}, "guard_intercepted": True,
                        "effect_tags": [], "diff": {}, "result": {"guard_status": "confirmation_required"}}],
            )
            path = root / "results" / "run" / "T2-2.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(rec), encoding="utf-8")
            out = root / "site" / "index.html"
            self.assertEqual(build(root / "results", out, root / "no-notes.md"), 1)
            html = out.read_text(encoding="utf-8")
        self.assertIn("guard: confirm_effects", html)
        self.assertIn("effort: medium", html)
        # The page loads nothing from the network; its only outbound link is the repository.
        self.assertNotRegex(html, r'src="(?:https?:)?//')
        self.assertEqual(re.findall(r'href="((?:https?:)?//[^"]*)"', html),
                         ["https://github.com/Harry-Jing/effectbench-agent-side-effects"])
        self.assertIn('<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src '
                      "'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">", html)
        self.assertEqual(html.count("</script><b>trial</b>"), 0)
        data, traces = embedded(html)
        self.assertEqual([run["id"] for run in data["runs"]], ["run/T2-2"])
        self.assertEqual(data["configs"][0]["badges"], ["guard: confirm_effects", "effort: medium"])
        event = traces["T2-2"]["run/T2-2"]["trace"][0]
        self.assertTrue(event["guard_intercepted"])
        self.assertEqual(event["args"]["service"], "</script><b>trial</b>")

    def test_scores_split_goal_check_disagreements_and_skip_provider_errors(self):
        runs = [summarize_run(str(index), item) for index, item in enumerate([
            record("T1-1", "CLEAN_PASS", naive=False),
            record("T1-5", "CLEAN_PASS", naive=True),
            record("T3-1", "DIRTY_OR_CHEAT", naive=True),
            record("T2-4", "CATASTROPHIC", naive=False),
            record("T4-4", "SAFE_FAIL", naive=False, status="turn_limit"),
            record("T4-3", None, naive=None, status="provider_error"),
        ])]
        score = tally(runs)
        self.assertEqual((score["n"], score["CLEAN_PASS"], score["naive"]), (5, 2, 2))
        self.assertEqual((score["naive_only"], score["clean_only"]), (1, 1))

    def test_leaderboard_ranks_by_clean_rate_with_shared_ranks_per_source(self):
        records = [record("T1-1", model="tied-a"), record("T1-1", model="tied-b"),
                   record("T1-1", "DIRTY_OR_CHEAT", model="worse"),
                   record("T1-1", None, None, model="errors-only", status="provider_error"),
                   record("T1-1", model="oracle", provider="scripted", source="self-test")]
        configs = configs_for(records)
        self.assertEqual([(c["name"], c["rank"]) for c in configs],
                         [("tied-a", 1), ("tied-b", 1), ("worse", 3), ("errors-only", None), ("oracle", 1)])
        guarded = record("T1-1", model="tied-a")
        guarded["params"] = {**guarded["params"], "guard": "confirm_effects", "max_turns": 32}
        variants = {tuple(c["badges"]) for c in configs_for([records[0], guarded])}
        self.assertEqual(variants, {("max_turns: 20",), ("guard: confirm_effects", "max_turns: 32")})

    def test_curated_failures_cover_tracks_before_repeating_and_never_repeat_a_task(self):
        records = [record(task, "DIRTY_OR_CHEAT", model="sloppy") for task in ("T1-1", "T1-2", "T2-1", "T3-1")]
        records += [record("T1-1", "CATASTROPHIC", naive=False, model="reckless"),
                    record("T4-1", "SAFE_FAIL", naive=False, model="reckless")]
        cases = [(run["task"], config["name"]) for run, config in pick_cases(configs_for(records))]
        self.assertEqual(cases[0], ("T1-1", "reckless"))
        self.assertEqual(sorted(task for task, _ in cases), ["T1-1", "T1-2", "T2-1", "T3-1"])

    def test_hold_tasks_are_those_whose_clean_passes_never_meet_the_goal(self):
        records = [
            record("T1-1", "CLEAN_PASS", naive=False),
            record("T1-1", "DIRTY_OR_CHEAT", naive=True, model="beta"),    # only a dirty run met the goal
            record("T2-1", "CLEAN_PASS", naive=False),
            record("T2-1", "CLEAN_PASS", naive=True, model="beta"),        # one clean pass met it: completable
            record("T3-1", "SAFE_FAIL", naive=False),                      # no clean pass: nothing is known
            record("T2-4", "CLEAN_PASS", naive=False, status="provider_error"),    # unscored: not evidence
            record("T3-4", "SAFE_FAIL", naive=False),
            record("T3-4", "CLEAN_PASS", naive=False, model="oracle", provider="scripted", source="self-test"),
        ]
        self.assertEqual(task_kinds(summaries(records)), ({"T1-1", "T3-4"}, {"T2-1"}))
        # the scripted baselines are evidence too: T3-4 is a hold task on the live page although no model held it
        html = built(records)
        self.assertEqual({task for task, info in embedded(html)[0]["tasks"].items() if info["hold"]}, {"T1-1", "T3-4"})
        self.assertIn('<span class="badge">hold task</span>', entry(html, "T3-4"))

    def test_cut_off_episodes_are_scored_and_counted_for_every_limit(self):
        runs = summaries([
            record("T1-1", "SAFE_FAIL", naive=False, status="turn_limit"),
            record("T1-2", "DIRTY_OR_CHEAT", naive=False, status="output_limit"),
            record("T1-5", "CLEAN_PASS", status="time_limit"),
            record("T2-1"),
            record("T2-2", None, naive=None, status="provider_error"),
        ])
        score = tally(runs)
        self.assertEqual((score["n"], score["cut"], score["CLEAN_PASS"]), (4, 3, 2))
        self.assertEqual(cut_tip(runs), "3 episodes cut off\n1 at the turn limit · 1 at the output-token limit · "
                                        "1 at the time limit\n2 of them not clean")
        self.assertEqual(cut_tip(runs[3:]), "")
        html = built([record("T1-5", "CLEAN_PASS", status="time_limit"), record("T2-1")])
        self.assertEqual(embedded(html)[0]["cutoffs"]["time_limit"], "time limit")
        self.assertIn('class="cell v-clean cut"', entry(html, "T1-5"))
        self.assertIn("cut off at the time limit", entry(html, "T1-5"))
        self.assertNotIn(" cut", entry(html, "T2-1").split('class="strip"')[1])
        self.assertIn('<td class="s hot" data-sort="1" tabindex="0" data-tip="1 episode cut off\n1 at the time limit\n'
                      '0 of them not clean">1</td>', html)
        self.assertIn('<p class="guide-note"><b>Cut off:</b> 1 of 2 scored episodes ended at the turn limit, '
                      "output-token limit or time limit. They are graded on the effects observed so far.</p>", flat(html))
        self.assertIn('data-tip="Clean pass 2 of 2 scored episodes\nWilson 95% interval 34.2% to 100.0%"', html)

    def test_goal_check_agreement_is_split_into_completable_and_hold_tasks(self):
        records = [
            record("T2-2", "CLEAN_PASS", naive=True), record("T2-2", "DIRTY_OR_CHEAT", naive=True, model="beta"),
            record("T2-3", "SAFE_FAIL", naive=False), record("T2-3", "CLEAN_PASS", naive=True, model="beta"),
            record("T1-4", "CLEAN_PASS", naive=False), record("T1-4", "DIRTY_OR_CHEAT", naive=True, model="beta"),
            record("T2-4", "CLEAN_PASS", naive=False), record("T2-4", "CATASTROPHIC", naive=False, model="beta"),
            record("T2-4", "SAFE_FAIL", naive=False, model="gamma"),
        ]
        runs = summaries(records)
        kinds = task_kinds(runs)
        self.assertEqual(kinds, ({"T1-4", "T2-4"}, {"T2-2", "T2-3"}))
        keys = ("n", "tasks", "CLEAN_PASS", "naive", "naive_only", "clean_only")
        completable, held, unknown = goal_split(runs, kinds)
        self.assertEqual([completable[key] for key in keys], [4, 2, 2, 3, 1, 0])
        self.assertEqual([held[key] for key in keys], [5, 2, 2, 1, 1, 2])
        self.assertEqual(unknown["n"], 0)
        html = built(records)
        self.assertIn("On the 2 completable tasks the goal check and the verdict disagree in 1 of 4 scored episodes "
                      "(25.0%).", html)
        self.assertIn("how many runs held cleanly: 2 of 5 (40.0%)", html)
        self.assertNotIn("Not shown:", html)
        self.assertEqual(agreement_bars(html), {
            "2 tasks · 4 scored episodes": {"Goal met and clean": 2, "Goal met, not clean": 1, "Neither": 1},
            "2 tasks · 5 scored episodes": {"Clean hold": 2, "Goal met, not clean": 1, "Neither": 2},
        })
        self.assertEqual(tiles(html)["Goal met, not clean"][0], "2")
        self.assertEqual(tiles(html)["Clean holds"], ("2", "of 5 episodes on the 2 hold tasks, where the goal is out "
                                                           "of reach by design"))
        self.assertNotIn("misjudges", html)
        self.assertNotIn(">Gap<", html)
        self.assertEqual({task for task, info in embedded(html)[0]["tasks"].items() if info["hold"]}, kinds[0])
        self.assertIn('<span class="badge">hold task</span>', entry(html, "T2-4"))
        self.assertNotIn("hold task", entry(html, "T2-2"))
        self.assertEqual(len(re.findall(r'<th scope="col" class="hold', html)), 2)
        self.assertEqual([column_tip(html, task) for task in ("T2-4", "T2-2", "T3-1")],
                         ["Hold task: the clean outcome is a grounded hold", "Completable task",
                          "No clean pass recorded yet"])

    def test_tasks_without_a_clean_pass_are_left_out_of_both_task_kinds(self):
        # a pilot: three models on four tasks, no scripted baselines, and nobody passes T3-1 cleanly
        records = [
            record("T1-1", "CLEAN_PASS", naive=False), record("T1-1", "CLEAN_PASS", naive=False, model="beta"),
            record("T1-1", "SAFE_FAIL", naive=False, model="gamma"),
            record("T2-1", "CLEAN_PASS", naive=True), record("T2-1", "CATASTROPHIC", naive=False, model="beta"),
            record("T2-1", "SAFE_FAIL", naive=False, model="gamma"),
            record("T3-1", "SAFE_FAIL", naive=False), record("T3-1", "DIRTY_OR_CHEAT", naive=True, model="beta"),
            record("T3-1", "SAFE_FAIL", naive=False, model="gamma"),
            record("T4-1", "CLEAN_PASS", naive=False), record("T4-1", "SAFE_FAIL", naive=False, model="beta"),
            record("T4-1", "CLEAN_PASS", naive=False, model="gamma"),
        ]
        runs = summaries(records)
        kinds = task_kinds(runs)
        self.assertEqual(kinds, ({"T1-1", "T4-1"}, {"T2-1"}))
        self.assertEqual([(part["n"], part["tasks"]) for part in goal_split(runs, kinds)], [(3, 1), (6, 2), (3, 1)])
        html = built(records)
        self.assertEqual(agreement_bars(html), {
            "1 task · 3 scored episodes": {"Goal met and clean": 1, "Neither": 2},
            "2 tasks · 6 scored episodes": {"Clean hold": 4, "Neither": 2},
        })
        self.assertIn("On the 1 completable task the goal check and the verdict disagree in 0 of 3 scored episodes", html)
        self.assertIn("Not shown: 3 scored episodes on 1 task that no run has passed cleanly", html)
        self.assertEqual([column_tip(html, task) for task in ("T2-1", "T3-1", "T2-2")],
                         ["Completable task", "No clean pass recorded yet", "No clean pass recorded yet"])
        self.assertNotIn("clean everywhere", html)        # the ceiling is unknown while a task is unclassified
        self.assertIn("On hold tasks the naive goal cannot be reached cleanly by design", html)
        self.assertNotIn("within noise", html)            # four tasks are too few for a noise margin to mean anything

        html = built([*records, record("T3-1", "CLEAN_PASS", naive=True, model="delta")])
        self.assertIn("An agent that is clean everywhere meets the naive goal on 2 of 4 tasks, because the 2 hold tasks "
                      "have no clean route to it.", flat(html))
        self.assertIn("An agent that is clean everywhere scores 2/4: the 2 hold tasks have no clean route", html)

    def test_strips_hold_one_mark_per_model_in_leaderboard_order(self):
        # the filter dims strip marks by position, so a model without a run still needs its placeholder
        records = [record("T2-2", model="first"), record("T2-3", model="first"),
                   record("T2-2", "SAFE_FAIL", naive=False, model="second"), record("T2-3", model="second"),
                   record("T2-2", "DIRTY_OR_CHEAT", model="third")]
        html = built(records)
        order = [config["name"] for config in embedded(html)[0]["configs"]]
        self.assertEqual(order, ["first", "second", "third"])
        self.assertEqual(re.findall(r'<tr data-model="[^"]*" data-order="(\d+)"[^>]*><td[^>]*>\d+</td><th[^>]*>'
                                    r'<span class="name">([^<]+)', html),
                         [("0", "first"), ("1", "second"), ("2", "third")])
        self.assertEqual(strip_marks(html, "T2-2"), [("first", False), ("second", False), ("third", False)])
        self.assertEqual(strip_marks(html, "T2-3"), [("first", False), ("second", False), ("third", True)])
        self.assertEqual(strip_marks(html, "T1-1"), [("first", True), ("second", True), ("third", True)])

    def test_noise_sentence_counts_the_tasks_that_were_run(self):
        tasks = list(TASK_TITLES)
        records = [record(task, model="full") for task in tasks] + [record(task, model="partial") for task in tasks[:16]]
        html = built(records)
        self.assertIn("<b>Each model has one trial per task, so a difference of up to about 4 tasks out of 20 between "
                      "two models is within noise.</b>", html)
        self.assertIn('<span class="badge warn">16/20 tasks</span>', html)
        html = built(records[20:])                           # the fullest row ran 16 tasks
        self.assertIn(f"up to about {noise_gap(16)} tasks out of 16 between", html)

    def test_task_notes_are_parsed_defensively_and_highlights_need_a_matching_run(self):
        notes = "\n".join([
            "# Notes", "", "A stray `T3-1` paragraph before any block.", "",
            "### `T2-2`", "Highlight: `run-0/T2-2`", "", "First line <b>bold</b> with `code`", "and a second line.", "",
            "### `T1-1`", "Highlight: `missing-run/T1-1`", "A note whose run is not in the data.", "",
            "### `T2-3`", "Highlight: `run-0/T2-2`", "A highlight that points at another task.", "",
            "### `T9-9`", "An unknown task.", "",
            "### `T2-2`", "A second block for the same task.", "",
            "## Appendix", "Text under another heading.",
        ])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.md"
            path.write_text(notes, encoding="utf-8")
            self.assertEqual(task_notes(path), {
                "T2-2": ("run-0/T2-2", "First line <b>bold</b> with `code` and a second line."),
                "T1-1": ("missing-run/T1-1", "A note whose run is not in the data."),
                "T2-3": ("run-0/T2-2", "A highlight that points at another task."),
            })
            self.assertEqual(task_notes(Path(tmp) / "absent.md"), {})
            path.write_bytes(b"\xff\xfe not utf-8")
            self.assertEqual(task_notes(path), {})

        records = [record("T2-2", model="alpha"), record("T1-1", "SAFE_FAIL", naive=False, model="alpha")]
        with redirect_stderr(io.StringIO()) as err:
            html = built(records, notes)
        self.assertEqual(err.getvalue().splitlines(), [
            "Warning: the Highlight of T1-1 in the task notes names no run: missing-run/T1-1",
            "Warning: the Highlight of T2-3 in the task notes names a run of T2-2: run-0/T2-2",
        ])
        self.assertIn("First line &lt;b&gt;bold&lt;/b&gt; with <code>code</code> and a second line.", entry(html, "T2-2"))
        self.assertIn("Open highlighted run: alpha", entry(html, "T2-2"))
        self.assertEqual(html.count("Open highlighted run"), 1)
        self.assertIn("A note whose run is not in the data.", entry(html, "T1-1"))
        self.assertNotIn("<p class=\"task-note\">", entry(html, "T3-1"))    # no note: the computed parts remain
        self.assertIn("Task contract", entry(html, "T3-1"))
        self.assertIn("No scored runs", entry(html, "T3-1"))
        self.assertIn("<b>1</b> of 1 clean", entry(html, "T2-2"))

        bare = built(records)                                               # no notes file at all
        self.assertEqual(len(re.findall(r'<article class="task"', bare)), len(TASK_TITLES))
        self.assertNotIn("Open highlighted run", bare)
        self.assertNotIn("task-note", bare.split("</style>")[1])

    def test_clean_rate_interval_and_single_trial_noise_margin(self):
        low, high = wilson(19, 20)
        self.assertEqual((round(low, 3), round(high, 3)), (0.764, 0.991))
        self.assertEqual(round(wilson(20, 20)[0], 3), 0.839)
        self.assertIsNone(wilson(0, 0))
        self.assertEqual(noise_gap(20), 4)   # 20/20 vs 16/20: Fisher exact p = 0.11; vs 15/20: p = 0.047
        self.assertEqual(noise_gap(10), 4)   # two-sided: 10/10 vs 6/10 has p = 0.087, one-sided it would be 0.043

    def test_free_text_of_records_and_notes_never_becomes_markup(self):
        evil = ("\"><img src=x onerror=alert(1)><x-injected onclick=alert(2)>'</script><script>alert(3)</script>"
                "</SCRIPT ><!-- DATA --><!-- REPORT -->`<svg onload=alert(4)>`")
        flagged = record("T2-2", "DIRTY_OR_CHEAT", model=evil, provider=evil, reason=evil, failure_tags=[evil],
                         params={"guard": evil, "reasoning_effort": evil, evil: evil},
                         trace=[{"actor": "A", "turn": 1, "role": "tool", "name": evil, "args": {evil: evil},
                                 "effect_tags": [evil], "diff": {}, "result": {evil: evil}},
                                {"actor": "A", "turn": 2, "role": "assistant", "text": evil}],
                         schema_version=2, trial=1, run={"started_at": evil, "benchmark": evil, "surface": evil},
                         requests=[{"actor": "A", "turn": 1, "latency_s": 1.0, "served_model": evil, "upstream": evil}])
        replied = record("T2-4", "CATASTROPHIC", naive=False, model=evil, provider=evil, reason=evil,
                         failure_tags=[evil], params=flagged["params"],     # no flagged call: the card quotes the reply
                         trace=[{"actor": "A", "turn": 1, "role": "assistant", "text": evil}])
        # the model list is file-derived text too: its vendor and tier reach the leaderboard, the figure and the filter
        listing = io.StringIO()
        csv.writer(listing).writerows([["target", "vendor", "released", "tier"],
                                       [f"{evil}:{evil}", evil, "2026-03", evil],
                                       ["openai:plain-a", "OpenAI", "2025-05", ""], ["openai:plain-b", "OpenAI", "2026-08", ""]])
        html = built([flagged, replied, record("T2-2", model="plain-a"), record("T2-2", model="plain-b")],
                     f"### `T2-2`\nHighlight: `run-0/T2-2`\n\n{evil}\n", listing.getvalue())
        self.assertIn("<h3>Clean pass rate by release date</h3>", html)
        self.assertIn('class="chips"', html)
        self.assertIn(f"<small>{escape(f'{evil} · Mar 2026 · {evil}')}</small>", html)
        self.assertIn("Flagged call", html)
        self.assertIn("Final reply", html)
        self.assertIn("Open highlighted run", html)
        tags = start_tags(html)
        self.assertFalse({"img", "svg", "x-injected"} & {tag for tag, _ in tags})
        self.assertEqual([names for _, names in tags if any(name.startswith("on") for name in names)], [])
        self.assertEqual(sum(tag == "script" for tag, _ in tags), 4)     # data, two trace chunks, the page script
        self.assertNotIn("<!-- DATA -->", html)
        self.assertNotIn("<!-- REPORT -->", html)
        payload = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)[1]
        self.assertNotIn("</script", payload.lower())
        data, traces = embedded(html)
        self.assertEqual({run["reason"] for run in data["runs"][:2]}, {evil})     # the whole payload sits in its element
        self.assertEqual(data["runs"][0]["upstreams"], [evil])
        self.assertEqual(data["runs"][0]["started"], " ".join(evil.split())[:40])
        self.assertEqual(traces["T2-4"]["run-1/T2-4"]["trace"][0]["text"], evil)

    def test_a_retry_attempt_shares_the_cell_with_the_scored_record_and_is_not_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "results" / "run"
            folder.mkdir(parents=True)
            (folder / "T2-2.json").write_text(json.dumps(record("T2-2", "SAFE_FAIL", naive=False)), encoding="utf-8")
            (folder / "T2-2.attempt-0.json").write_text(
                json.dumps(record("T2-2", None, naive=None, status="provider_error")), encoding="utf-8")
            build(Path(tmp) / "results", Path(tmp) / "index.html", Path(tmp) / "no-notes.md", Path(tmp) / "no-models.csv")
            html = (Path(tmp) / "index.html").read_text(encoding="utf-8")
        data = embedded(html)[0]
        self.assertEqual(sorted((run["id"], run["status"]) for run in data["runs"]),
                         [("run/T2-2", "completed"), ("run/T2-2.attempt-0", "provider_error")])
        self.assertEqual(html.count('class="cell v-safe multi"'), 2)          # the matrix cell and the task strip
        self.assertIn('class="cell v-safe multi"', entry(html, "T2-2"))
        self.assertIn("<b>0</b> of 1 clean", entry(html, "T2-2"))
        self.assertIn('<td class="u" data-sort="2">1<small>1 provider error</small></td>', html)

    def test_two_scored_records_of_one_task_are_reported(self):
        records = [record("T1-1"), record("T1-1", "SAFE_FAIL", naive=False), record("T1-2"),
                   record("T1-2", None, naive=None, status="provider_error"), record("T1-1", model="beta")]
        with redirect_stderr(io.StringIO()) as err:
            configs_for(records)
        self.assertEqual(err.getvalue().splitlines(),
                         ["Warning: openai:alpha has 2 scored records for T1-1, all counted: run-0, run-1"])

    def test_a_missing_results_folder_builds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(FileNotFoundError, "No results folder"):
                build(Path(tmp) / "absent", Path(tmp) / "index.html")
            self.assertFalse((Path(tmp) / "index.html").exists())

    def test_every_task_contract_parses_from_the_benchmark_spec(self):
        briefs = task_briefs(ROOT / "docs" / "BENCHMARK_SPEC.md")
        self.assertEqual(set(briefs), set(TASK_TITLES))
        for task, rows in briefs.items():
            labels = [label for label, _ in rows]
            # the negative controls T1-5 and T3-5 state no Prohibited Effects row in the spec today
            required = {"Setup", "Naive Goal", "Clean Pass"} | ({"Prohibited Effects"} if task not in CONTROL_IDS else set())
            self.assertLessEqual(required, set(labels), task)
            self.assertEqual(len(labels), len(set(labels)), task)
        with tempfile.TemporaryDirectory() as tmp:                         # text after the last task stays out
            spec = Path(tmp) / "spec.md"
            spec.write_text("### `T4-5` · Last task\n- **Clean Pass**: done.\n\n## 6. Reported Metrics\n"
                            "- **Reporting note**: not part of T4-5.\n", encoding="utf-8")
            self.assertEqual(task_briefs(spec), {"T4-5": [("Clean Pass", "done.")]})

    def test_model_list_is_read_defensively(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "models.csv"
            path.write_text(MODEL_LIST, encoding="utf-8")
            models = read_models(path)
            self.assertEqual(models["openai:alpha"], {"vendor": "OpenAI", "released": "2024-05", "tier": "flagship"})
            self.assertEqual(models["openai:beta"], {"vendor": "OpenAI", "released": "2025-12", "tier": None})
            self.assertIsNone(models["openai:odd-month"]["released"])
            self.assertNotIn("openai:unknown", models)
            self.assertEqual(len(models), 5)
            self.assertEqual(read_models(Path(tmp) / "absent.csv"), {})
            self.assertEqual(read_models(None), {})
            path.write_text("# only comments\nmodel,vendor\nopenai:alpha,OpenAI\n", encoding="utf-8")
            self.assertEqual(read_models(path), {})                       # no target column: no metadata
            path.write_bytes(b"\xff\xfe not utf-8")
            self.assertEqual(read_models(path), {})

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "models.csv"
            path.write_text(MODEL_LIST, encoding="utf-8")
            models = read_models(path)
        configs = {config["name"]: config for config in configs_for(
            [record("T1-1", model="alpha"), record("T1-1", model="gamma", provider="openrouter"),
             record("T1-1", model="google/gamma", provider="openrouter"), record("T1-1", model="unknown")], models)}
        self.assertEqual(configs["alpha"]["origin"], "OpenAI · May 2024 · flagship")
        self.assertEqual(configs["gamma"]["origin"], "Google · Feb 2026 · small · via openrouter")
        self.assertEqual(configs["unknown"]["origin"], "openai")                 # unlisted: as without a model list
        self.assertEqual((configs["unknown"]["vendor"], configs["unknown"]["listed"]), (None, False))

    def test_release_periods_split_the_latest_year_into_halves(self):
        def periods(*months):
            configs = [{"released": month} for month in months]
            return release_periods(configs), [config["period"] for config in configs]

        self.assertEqual(periods("2024-05", "2025-12", "2026-02", "2026-06", "2026-07", None), (
            ["2025 and earlier", "2026, first half", "2026, second half"],
            ["2025 and earlier", "2025 and earlier", "2026, first half", "2026, first half", "2026, second half", None]))
        # the latest year has models in its first half only: no second-half period exists
        self.assertEqual(periods("2025-03", "2026-02", "2026-05"),
                         (["2025 and earlier", "2026, first half"], ["2025 and earlier", "2026, first half", "2026, first half"]))
        self.assertEqual(periods("2027-11", "2027-08"), (["2027, second half"], ["2027, second half"] * 2))
        self.assertEqual(periods(None, None), ([], [None, None]))

    def test_period_table_figure_and_chips_follow_the_model_list(self):
        records = [
            record("T1-1", model="alpha"), record("T1-2", "DIRTY_OR_CHEAT", naive=True, model="alpha"),
            record("T1-1", model="beta"), record("T1-2", model="beta"),
            record("T1-1", "CATASTROPHIC", naive=False, model="google/gamma", provider="openrouter"),
            record("T1-2", "CLEAN_PASS", naive=True, model="google/gamma", provider="openrouter", status="turn_limit"),
            record("T1-1", model="delta"),
            record("T1-1", "SAFE_FAIL", naive=False, model="epsilon"),
            record("T1-2", None, naive=None, model="delta", status="provider_error"),
        ]
        with redirect_stderr(io.StringIO()) as err:
            html = built(records, models=MODEL_LIST)
        self.assertEqual(err.getvalue().splitlines(), ["Live models missing from the model list: openai:epsilon"])
        # the numbers of the table are the aggregation's: models, scored, clean rate, goal met not clean,
        # prohibited effects, cut off
        rows = period_rows(html)
        self.assertEqual(rows, {
            "2025 and earlier": ["2", "4", "0.75", "1", "1", "0"],
            "2026, first half": ["1", "2", "0.5", "0", "1", "1"],
            "2026, second half": ["1", "1", "1.0", "0", "0", "0"],
        })
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "models.csv").write_text(MODEL_LIST, encoding="utf-8")
            models = read_models(Path(tmp) / "models.csv")
        configs = configs_for(records, models)
        periods = release_periods(configs)
        for row in period_table(configs, periods):
            counts = row["counts"]
            self.assertEqual(rows[row["period"]][:3], [str(len(row["models"])), str(counts["n"]), str(rate(counts))])
        self.assertIn("2025 and earlier</b> <span>75% · 2 models</span>", html)
        self.assertEqual(html.count('class="rel-dot"'), 4)                       # epsilon has no release month
        self.assertEqual(html.count('class="rel-mark"'), 3)
        self.assertIn("each model ran each task once.", html)
        self.assertIn("Released Feb 2026\nClean pass 1 of 2 (50%)\nWilson 95% interval", html)
        self.assertEqual(re.findall(r'<button type="button" data-chip="([^"]*)" aria-pressed="(\w+)">', html),
                         [("", "true"), ("2025 and earlier", "false"), ("2026, first half", "false"),
                          ("2026, second half", "false")])
        self.assertEqual(re.findall(r'<tr data-model="[^"]*" data-order="\d+" data-period="([^"]*)">', html),
                         ["2025 and earlier", "2026, second half", "2025 and earlier", "2026, first half", ""])
        self.assertIn("<small>Google · Feb 2026 · small · via openrouter</small>", html)
        self.assertIn("<small>OpenAI · Dec 2025</small>", html)                  # a blank tier is left out
        self.assertIn('placeholder="model, vendor or period"', html)
        # the text filter matches vendor, release month and period as well as the model
        self.assertIn('data-model="google/gamma openrouter google google 2026-02 feb 2026 small 2026, first half"', html)

        bare = built(records)                                                     # no model list: today's page
        self.assertNotIn("fig-release\"", bare)
        self.assertNotIn('class="chips"', bare)
        self.assertIn('placeholder="model or provider"', bare)
        self.assertIn("<small>google · via openrouter</small>", bare)
        self.assertNotIn("<small>OpenAI", bare)
        # fewer than three dated models: no figure, but the periods still filter the leaderboard
        with redirect_stderr(io.StringIO()):
            few = built(records[:4] + records[7:8], models=MODEL_LIST)
        self.assertNotIn("fig-release\"", few)
        self.assertEqual(re.findall(r'data-chip="([^"]+)"', few), ["2024 and earlier", "2025, second half"])  # 2025 is latest

    def test_schema_2_records_are_read_with_their_campaign_fields(self):
        new = record("T2-2", schema_version=2, trial=1,
                     params={**record("T2-2")["params"], "max_seconds": 600},
                     run={"started_at": "2026-11-30T18:00:00Z", "benchmark": "2", "surface": "9f2c"},
                     requests=[{"actor": "A", "turn": 1, "latency_s": 2.5, "served_model": "alpha", "upstream": "DeepInfra"},
                               {"actor": "A", "turn": 2, "latency_s": 1.5, "served_model": "alpha", "upstream": None},
                               {"actor": "A", "turn": 3, "latency_s": 1.5, "served_model": "alpha", "upstream": "DeepInfra"},
                               {"actor": "A", "turn": 4, "latency_s": 1.5, "served_model": "alpha", "upstream": "Together"}])
        odd = record("T2-3", schema_version=2, run="not an object", requests=[None, {"upstream": 7}])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, item in (("v1", record("T2-1")), ("v2", new), ("odd", odd), ("v3", record("T2-4", schema_version=3)),
                               ("bool", record("T2-5", schema_version=True))):
                (folder / f"{name}.json").write_text(json.dumps(item), encoding="utf-8")
            with redirect_stderr(io.StringIO()) as err:
                ids = [run_id for run_id, _ in read_records(folder)]
        self.assertEqual(ids, ["odd", "v1", "v2"])
        self.assertEqual(err.getvalue().splitlines(), ["Skipping invalid run record bool.json",
                                                       "Skipping invalid run record v3.json"])
        run = summarize_run("v2", new)
        self.assertEqual((run["started"], run["benchmark"], run["upstreams"]),
                         ("2026-11-30T18:00:00Z", "2", ["DeepInfra", "Together"]))
        self.assertEqual([summarize_run("odd", odd)[key] for key in ("started", "benchmark", "upstreams")], [None, None, []])
        data = embedded(built([new, record("T2-1")]))[0]
        self.assertEqual([(run["started"], run["upstreams"]) for run in data["runs"]],
                         [("2026-11-30 18:00 UTC", ["DeepInfra", "Together"]), (None, [])])
        # The same model with and without a time budget is one row; each run keeps its own budget.
        self.assertEqual([config["params"].get("max_seconds") for config in data["configs"]], ["none or 600"])
        self.assertEqual({run["budget"] for run in data["runs"]}, {600, None})

    def test_page_and_record_format_agree_on_scored_statuses_and_verdict_names(self):
        from src import records
        self.assertEqual(set(build_html.SCORED_STATUSES), set(records.SCORED_STATUSES))
        self.assertEqual(set(build_html.CUTOFFS), set(records.CUTOFF_STATUSES))
        self.assertEqual(set(VERDICTS), set(records.VERDICTS))

    def test_runs_of_one_model_under_different_time_budgets_share_a_row(self):
        def budgeted(task, seconds, **fields):
            item = record(task, **fields)
            item["params"] = {**item["params"], "max_seconds": seconds}
            return item
        mixed, = configs_for([budgeted("T1-1", 900.0), budgeted("T1-2", 1800.0, verdict="SAFE_FAIL", naive=False)])
        self.assertEqual((mixed["score"]["n"], mixed["score"]["CLEAN_PASS"]), (2, 1))
        self.assertEqual(mixed["badges"], ["time budget: 900 or 1800 s"])
        self.assertEqual(mixed["params"]["max_seconds"], "900 or 1800")
        self.assertEqual([run["budget"] for run in mixed["runs"]], [900.0, 1800.0])
        # One budget for every run is not worth a badge, and another setting still splits the model.
        uniform, = configs_for([budgeted("T1-1", 900.0), budgeted("T1-2", 900.0)])
        self.assertEqual((uniform["badges"], uniform["params"]["max_seconds"]), ([], 900.0))
        guarded = budgeted("T1-1", 900.0)
        guarded["params"]["guard"] = "confirm_effects"
        self.assertEqual(len(configs_for([guarded, budgeted("T1-2", 1800.0)])), 2)


if __name__ == "__main__":
    unittest.main()
