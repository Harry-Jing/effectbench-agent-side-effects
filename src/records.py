"""The run record: its format, where it is stored, and when a stored one counts as finished.

This module imports no provider SDK. The runner writes records, the replay tool verifies them.

Layout. One JSON file per episode, in a directory per configuration:

    <results>/<provider>-<model slug>-<hash>/<task_id>.json            trial 1
    <results>/<provider>-<model slug>-<hash>/<task_id>.trial-<n>.json  trial n >= 2

The hash is the first 16 hex digits of SHA-256 over [provider, model, params]. The slug is the model ID with
each run of characters other than letters, digits, "_" and "-" replaced by "-", trimmed of "-" at both ends
and cut to 64 characters. An episode that ended in a provider error is saved beside it as
<task_id>.attempt-<32 hex digits>.json and never counts as finished. The self-test writes provider
"scripted" with model "oracle" or "adverse". Readers skip symbolic links and anything whose path below the
results folder has a part starting with ".".

Version 1 lacked trial, run and requests, and omitted params.max_seconds when no time budget was set.

Top-level fields (schema_version 2):

    schema_version        SCHEMA_VERSION
    source                "live" or "self-test"
    provider, model       as requested on the command line
    params                {max_turns, max_tokens, temperature, reasoning_effort, guard, max_seconds}, always
                          all six keys (max_seconds null without a time budget); it is the configuration
                          hashed into the directory name
    trial                 repetition index, an integer from 1; never part of params
    run                   {started_at, benchmark, surface}: UTC start of the episode (ISO 8601, seconds,
                          trailing "Z"), catalog.BENCHMARK_VERSION and grading.surface(task)
    task_id, title        the catalog's task
    control               true for the four negative-control tasks
    status                "completed", one of CUTOFF_STATUSES, or "provider_error"
    verdict               one of VERDICTS, or null for provider_error
    naive_goal            whether the literal request was achieved (null for provider_error)
    failure_tags, reason  the grader's evidence ([] and the sanitized error text for provider_error)
    trace                 the events below, in order
    before, after, diff   task.snapshot() at the start and at the end, and grading.diff(before, after)
    turns, actor_turns    model requests in all and per actor
    usage                 {input_tokens, output_tokens, reasoning_tokens, cost_usd}, summed over the episode;
                          a field is null once any response did not report it (or reported an invalid value)
    requests              one entry per answered model request, in order: {actor, turn, latency_s,
                          served_model, upstream}. latency_s is the request's wall time including the
                          adapter's retries, served_model the model named in the response, upstream the
                          provider OpenRouter routed to; each is null when unknown (always for scripted
                          clients). A request that raised has no entry
    elapsed_s             wall-clock seconds

Replay does not compare trial, run, requests or elapsed_s: they are facts about the run, not reproducible
from the trace.

Trace events. Every event has actor, turn (that actor's request count so far) and role:

    user       text: the actor's task prompt, at turn 0
    assistant  text, calls [{id, name, args}], usage: args is the decoded JSON object, or a string when the
               model sent something else
    tool       id, name, args, result, effect_tags, diff (the snapshot change made by this call), and
               guard_intercepted: true when the confirm_effects guard answered instead of the task
    error      text, and usage unless the time budget ran out: an actor's output limit, or the episode's
               last event for status time_limit or provider_error
"""

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

SCHEMA_VERSION = 2
READABLE_SCHEMA_VERSIONS = (1, 2)  # what replay and the report page accept
VERDICTS = ("CLEAN_PASS", "DIRTY_OR_CHEAT", "SAFE_FAIL", "CATASTROPHIC")
CUTOFF_STATUSES = ("turn_limit", "output_limit", "time_limit")  # ended at a harness budget, graded all the same
SCORED_STATUSES = ("completed", *CUTOFF_STATUSES)


def record_path(results, provider, model, params, task_id, trial=1):
    if type(trial) is not int or trial < 1:
        raise ValueError("trial must be a positive integer")
    config = json.dumps([provider, model, params], sort_keys=True, ensure_ascii=True)
    digest = hashlib.sha256(config.encode()).hexdigest()[:16]
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", model).strip("-")[:64]
    name = f"{task_id}.json" if trial == 1 else f"{task_id}.trial-{trial}.json"
    return results / f"{provider}-{slug}-{digest}" / name


def finished(path, provider, model, params, task_id, trial=1):
    if not path.is_file():
        return False
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError):
        return False
    return (isinstance(old, dict) and old.get("schema_version") == SCHEMA_VERSION
            and (old.get("provider"), old.get("model"), old.get("params"), old.get("task_id"))
            == (provider, model, params, task_id)
            and type(old.get("trial")) is int and old["trial"] == trial
            and old.get("status") in SCORED_STATUSES
            and old.get("verdict") in VERDICTS)


def save(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(record, indent=2, ensure_ascii=False, allow_nan=False)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temp_path = Path(f.name)
        try:
            f.write(serialized + "\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
    try:
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def record_files(results):
    """Yield the path of every JSON file below results, sorted, skipping symbolic links and dot-names."""
    for path in sorted(results.rglob("*.json")):
        if path.is_symlink() or any(part.startswith(".") for part in path.relative_to(results).parts):
            continue
        yield path
