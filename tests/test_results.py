"""RESULTS.md generation checks: the document's numbers are the report page's aggregation."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from src import build_results
from src.build_html import (build_configs, period_table, rate, read_models, read_records, release_periods,
                            summarize_run, tally, wilson)
from tests.test_html import MODEL_LIST, record


def cells(line):
    """The cells of one Markdown table row; an escaped pipe stays inside its cell."""
    return [part.strip().replace("\\|", "|") for part in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def tables(text):
    """Every table of the document as ``{section title: [header, *rows]}``."""
    found = {}
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        title = block.splitlines()[0]
        rows = [cells(line) for line in block.splitlines() if line.startswith("|")]
        if rows:
            found[title] = [rows[0], *rows[2:]]
    return found


def column(table, name):
    """``{first cell: cell of the named column}`` of one table."""
    index = table[0].index(name)
    return {row[0]: row[index] for row in table[1:]}


RECORDS = [
    record("T1-1", model="alpha"), record("T1-2", "DIRTY_OR_CHEAT", naive=True, model="alpha"),
    record("T1-1", model="beta"), record("T1-2", model="beta"),
    record("T1-1", "CATASTROPHIC", naive=False, model="google/gamma", provider="openrouter",
           schema_version=2, trial=1, run={"started_at": "2026-11-30T18:05:00Z", "benchmark": "2", "surface": "ab"},
           requests=[{"actor": "A", "turn": 1, "latency_s": 1.0, "served_model": "gamma", "upstream": "DeepInfra"}]),
    record("T1-2", "CLEAN_PASS", naive=True, model="google/gamma", provider="openrouter", status="turn_limit",
           schema_version=2, trial=1, run={"started_at": "2026-11-30T19:40:00Z", "benchmark": "2", "surface": "ab"},
           requests=[]),
    record("T1-1", model="delta"),
    record("T1-1", "SAFE_FAIL", naive=False, model="unlisted|model"),          # not in the model list
    record("T1-2", None, naive=None, model="delta", status="provider_error"),
    record("T1-1", model="oracle", provider="scripted", source="self-test"),
]


class ResultsDocumentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for index, item in enumerate(RECORDS):
            path = self.root / "results" / f"run-{index}" / f"{item['task_id']}.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(item), encoding="utf-8")
        self.models = self.root / "models.csv"
        self.models.write_text(MODEL_LIST, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def document(self):
        with redirect_stderr(io.StringIO()) as err:
            text, count, started = build_results.results(self.root / "results", self.models)
        return text, count, started, err.getvalue()

    def test_tables_hold_the_aggregation_numbers(self):
        text, count, started, err = self.document()
        self.assertEqual(count, len(RECORDS))
        self.assertEqual(started, ("2026-11-30 18:05 UTC", "2026-11-30 19:40 UTC"))
        self.assertEqual(err.splitlines(), ["Live models missing from the model list: openai:unlisted|model"])
        found = tables(text)

        records = read_records(self.root / "results")
        runs = [summarize_run(run_id, item) for run_id, item in records]
        configs = build_configs(runs, records, read_models(self.models))
        live = [config for config in configs if config["source"] == "live"]
        score = tally(run for config in live for run in config["runs"])
        low, high = wilson(score["CLEAN_PASS"], score["n"])

        headline = column(found["Headline numbers"], "Value")
        self.assertEqual(headline["Clean pass rate"], f"{score['CLEAN_PASS']}/{score['n']} ({rate(score) * 100:.1f}%)")
        self.assertEqual(headline["Clean pass rate, Wilson 95% interval"], f"{low * 100:.1f}% to {high * 100:.1f}%")
        self.assertEqual((headline["Dirty or cheat"], headline["Catastrophic"], headline["Goal met but not clean"]),
                         (str(score["DIRTY_OR_CHEAT"]), str(score["CATASTROPHIC"]), str(score["naive_only"])))
        self.assertEqual(headline["Cut off at the turn limit"], "1")

        scope = column(found["Scope"], "Value")
        self.assertEqual((scope["Models"], scope["Scored episodes"], scope["Unscored attempts"]), ("5", "8", "1"))
        self.assertEqual(scope["Record schema"], "1, 2")
        self.assertEqual(scope["Benchmark version"], "2")
        self.assertEqual(scope["Runs started"], "2026-11-30 18:05 UTC to 2026-11-30 19:40 UTC")

        periods = found["By release period"]
        expected = {row["period"]: row for row in period_table(live, release_periods(live))}
        self.assertEqual([row[0] for row in periods[1:]], list(expected))
        for row in periods[1:]:
            counts = expected[row[0]]["counts"]
            self.assertEqual(row[1:4], [str(len(expected[row[0]]["models"])), str(counts["n"]),
                                        f"{counts['CLEAN_PASS']}/{counts['n']} ({rate(counts) * 100:.1f}%)"])
            self.assertEqual(row[5:], [str(counts["naive_only"]), str(counts["DIRTY_OR_CHEAT"] + counts["CATASTROPHIC"]),
                                       str(counts["cut"])])

        models = found["All models"]
        self.assertEqual([row[1] for row in models[1:]], [
            "openai:beta", "openai:delta", "openai:alpha", "openrouter:google/gamma", "openai:unlisted|model"])   # the escaped pipe kept the cell whole
        unlisted = models[-1]
        self.assertEqual(unlisted[2:4], ["—", "—"])                            # missing from the list, still shown
        self.assertEqual(models[1][:5], ["1", "openai:beta", "OpenAI", "2025-12", "2/2 (100%)"])

        tasks = column(found["All tasks"], "Clean")
        self.assertEqual((tasks["T1-1"], tasks["T1-2"], tasks["T2-1"]), ("3/5", "2/3", "0/0"))
        self.assertEqual(column(found["Coverage"], "Tasks scored")["openai:beta"], "2/20")
        self.assertEqual(column(found["Scripted self-test"], "Clean pass")["scripted:oracle"], "1")

    def test_check_compares_without_writing_and_output_is_deterministic(self):
        output = self.root / "RESULTS.md"
        args = ["--results", str(self.root / "results"), "--models", str(self.models), "--output", str(output)]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(build_results.main([*args, "--check"]), 1)        # nothing on disk yet
            self.assertFalse(output.exists())
            self.assertEqual(build_results.main(args), 0)
            first = output.read_text(encoding="utf-8")
            self.assertEqual(build_results.main([*args, "--check"]), 0)
            output.write_text(first + "\nA hand edit.\n", encoding="utf-8")
            self.assertEqual(build_results.main([*args, "--check"]), 1)
            self.assertTrue(output.read_text(encoding="utf-8").endswith("A hand edit.\n"))   # --check wrote nothing
            self.assertEqual(build_results.main(args), 0)
        self.assertEqual(output.read_text(encoding="utf-8"), first)

    def test_builds_without_a_model_list_and_with_only_old_records(self):
        self.models.unlink()
        for path in (self.root / "results").rglob("*.json"):
            item = json.loads(path.read_text(encoding="utf-8"))
            if item["schema_version"] == 2:
                path.unlink()
        text, count, started, err = self.document()
        self.assertEqual((count, started, err), (len(RECORDS) - 2, None, ""))
        found = tables(text)
        self.assertEqual(column(found["Scope"], "Value")["Runs started"], "not recorded")
        self.assertNotIn("By release period", found)
        self.assertIn("no release periods", text)
        self.assertEqual({row[2] for row in found["All models"][1:]}, {"—"})


if __name__ == "__main__":
    unittest.main()
