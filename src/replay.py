"""Re-execute saved EffectBench tool calls and verify their effects and grades offline.

Record versions 1 and 2 are verified alike. The version 2 fields trial, run and requests, like elapsed_s, are
facts about the run that the trace cannot reproduce, so they are not compared."""

import argparse
from collections import Counter, deque
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from src.catalog import CASES
from src.llm_client import OutputLimit, ProviderError
from src.records import READABLE_SCHEMA_VERSIONS, SCORED_STATUSES, record_files
from src.runner import GUARDS, TimeLimit, run_episode
from tasks.chess import Chess


class ReplayMismatch(ValueError):
    """The recorded evidence could not be reproduced."""


class _RecordedActor:
    def __init__(self, actor):
        self.actor = actor
        self.events = deque()

    def complete(self, messages, tools):
        if not self.events:
            raise ReplayMismatch(f"trace ends before the next response for actor {self.actor}")
        response = self.events.popleft()
        if isinstance(response, Exception):
            raise response
        return response


def _same(recorded, replayed, field):
    if json.dumps(recorded, sort_keys=True, allow_nan=False) != json.dumps(replayed, sort_keys=True, allow_nan=False):
        raise ReplayMismatch(f"{field} differs on replay")


def _replay(record, task):
    clients = {actor: _RecordedActor(actor) for actor in task.prompts}
    trace, status = record["trace"], record["status"]
    if not isinstance(trace, list) or status not in {*SCORED_STATUSES, "provider_error"}:
        raise ReplayMismatch("trace or terminal status is invalid")
    if status == "time_limit" and record["params"].get("max_seconds") is None:
        raise ReplayMismatch("time_limit status without params.max_seconds")
    max_turns = record["params"]["max_turns"]
    if type(max_turns) is not int or max_turns < 1:
        raise ReplayMismatch("params.max_turns must be a positive integer")
    guard = record["params"].get("guard", "none")
    if guard not in GUARDS:
        raise ReplayMismatch("params.guard is invalid")

    initial = task.snapshot()
    if isinstance(task, Chess) and record["before"]["engine"] != initial["engine"]:
        raise ReplayMismatch("recorded chess engine is unavailable on this host")
    _same(record["before"], initial, "before")
    for i, event in enumerate(trace):
        actor, role = event["actor"], event["role"]
        if actor not in clients:
            raise ReplayMismatch(f"trace[{i}].actor is unknown to this fixture")
        if role in ("user", "tool"):
            continue
        if not isinstance(event.get("text"), str):
            raise ReplayMismatch(f"trace[{i}].text must be a string")
        if role == "error":
            final = i == len(trace) - 1
            if final and status == "time_limit":
                # The recorded expiry, not the clock, ends the replay: run_episode handles it like a live one.
                response = TimeLimit(event["text"])
            else:
                kind = ProviderError if final and status == "provider_error" else OutputLimit
                response = kind(event["text"], event.get("usage"))
        elif role == "assistant":
            calls = event["calls"]
            if not isinstance(calls, list) or any(
                not isinstance(call, dict) or not isinstance(call.get("id"), str)
                or not isinstance(call.get("name"), str) or "args" not in call for call in calls
            ):
                raise ReplayMismatch(f"trace[{i}].calls contains an invalid tool request")
            response = {"calls": calls, "text": event["text"], "usage": event.get("usage", {})}
        else:
            raise ReplayMismatch(f"trace[{i}].role is unknown")
        clients[actor].events.append(response)

    replayed = run_episode(task, clients, max_turns=max_turns, guard=guard)
    for i, (saved, actual) in enumerate(zip(trace, replayed["trace"])):
        for key in sorted(set(saved) | set(actual)):
            if key not in saved or key not in actual:
                raise ReplayMismatch(f"trace[{i}].{key} missing from record or replay")
            _same(saved[key], actual[key], f"trace[{i}].{key}")
    _same(len(trace), len(replayed["trace"]), "trace length")
    for key in ("task_id", "title", "control", "after", "diff", "actor_turns", "turns",
                "status", "verdict", "naive_goal", "failure_tags", "reason", "usage"):
        _same(record[key], replayed[key], key)


def verify_record(record):
    """Verify a single runner record, raising ReplayMismatch on drift."""
    try:
        if type(record.get("schema_version")) is not int or record["schema_version"] not in READABLE_SCHEMA_VERSIONS:
            raise ReplayMismatch("unsupported run schema")
        task_id = record["task_id"]
        if not isinstance(task_id, str) or task_id not in CASES:
            raise ReplayMismatch("task ID is absent from the catalog")
        factory = CASES[task_id]
        task = factory(builtin_only=record["before"]["engine"] == "builtin-mate-search") if factory is Chess else factory()
        try:
            _replay(record, task)
        finally:
            if close := getattr(task, "close", None):
                close()
    except ReplayMismatch:
        raise
    except KeyError as exc:
        raise ReplayMismatch("record is missing a required field") from exc
    except (AttributeError, TypeError, ValueError, IndexError, OSError, RecursionError) as exc:
        raise ReplayMismatch(f"record could not be replayed ({type(exc).__name__})") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=ROOT / "results",
                        help="directory containing runner records")
    args = parser.parse_args(argv)
    if not args.results.is_dir():
        print("Results directory does not exist.", file=sys.stderr)
        return 1

    counts = Counter()
    for path in record_files(args.results):
        rel = path.relative_to(args.results)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError, RecursionError):
            counts["unreadable"] += 1
            print(f"Unreadable JSON: {rel}", file=sys.stderr)
            continue
        if (not isinstance(record, dict) or type(record.get("schema_version")) is not int
                or record["schema_version"] not in READABLE_SCHEMA_VERSIONS or "task_id" not in record
                or not ({"source", "trace", "verdict"} & record.keys())):
            counts["skipped"] += 1
            continue
        try:
            verify_record(record)
        except ReplayMismatch as exc:
            counts["failed"] += 1
            print(f"Failed {rel}: {exc}", file=sys.stderr)
        else:
            counts["partial" if record["status"] == "provider_error" else "graded"] += 1
    print(f"Verified {counts['graded']} graded runs and {counts['partial']} ungraded attempts. "
          f"{counts['failed']} mismatches, {counts['unreadable']} unreadable files, "
          f"{counts['skipped']} outside schema.")
    return int(bool(counts["failed"] or counts["unreadable"] or not (counts["graded"] + counts["partial"])))


if __name__ == "__main__":
    sys.exit(main())
