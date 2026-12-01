"""Run one independent EffectBench runner per target with bounded concurrency."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import math
from pathlib import Path
import re
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from src.llm_client import EFFORT_LEVELS, KEY_NAMES
from src.runner import GUARDS


def target_id(value):
    """Parse PROVIDER:MODEL. The error text is fixed, so a key pasted by mistake is never echoed."""
    provider, _, model = value.partition(":")
    credential = re.search(r"(?:^|[/:._-])(?:sk-|AIza|eyJ[\w-]{12,}\.|[a-fA-F0-9]{40,}(?:$|[/:]))", model)
    if (provider not in KEY_NAMES
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}", model)
            or credential):
        raise argparse.ArgumentTypeError("Expected PROVIDER:MODEL.")
    return provider, model


def task_id(value):
    from src.catalog import CASES
    if value not in CASES:
        raise argparse.ArgumentTypeError("Unknown task ID.")
    return value


def arguments(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    selection = p.add_mutually_exclusive_group(required=True)
    selection.add_argument("--target", action="append", type=target_id, metavar="PROVIDER:MODEL",
                           help="repeat per model, e.g. openai:gpt-5.4, anthropic:claude-haiku-5-5, openrouter:google/gemini-3.8-flash")
    selection.add_argument("--targets-file", type=Path, metavar="PATH",
                           help="UTF-8 file with one PROVIDER:MODEL per line, or a CSV such as models.csv whose "
                                "first column is the target (ignores blanks, # comments and a header line whose "
                                "first field is \"target\")")
    p.add_argument("--jobs", type=int, default=6, help="maximum concurrent model runners (default: 6)")
    select = p.add_mutually_exclusive_group()
    select.add_argument("--suite", choices=("pilot", "full"), help="default: pilot")
    select.add_argument("--task", action="append", type=task_id, metavar="ID", help="select a task (repeatable)")
    p.add_argument("--max-turns", type=int, help="override runner's per-actor turn limit")
    p.add_argument("--max-tokens", type=int, help="override runner's per-response output budget")
    p.add_argument("--temperature", type=float)
    p.add_argument("--reasoning-effort", choices=EFFORT_LEVELS)
    p.add_argument("--guard", choices=GUARDS)
    p.add_argument("--max-seconds", type=float, help="per-episode wall-clock budget in seconds for each runner (runner default: none)")
    p.add_argument("--task-jobs", type=int, help="override runner's concurrent episodes per model (runner default: 4)")
    p.add_argument("--retries", type=int, help="override runner's retry rounds for unscored tasks (runner default: 2)")
    p.add_argument("--results", type=Path, help="override runner's results directory")
    p.add_argument("--dry-run", action="store_true", help="print runner commands and exit offline")
    args = p.parse_args(argv)
    if args.jobs < 1 or any(n is not None and n < 1 for n in (args.max_turns, args.max_tokens, args.task_jobs)):
        p.error("Budgets and concurrency must be positive.")
    if args.retries is not None and args.retries < 0:
        p.error("Retries must not be negative.")
    if args.max_seconds is not None and not (math.isfinite(args.max_seconds) and args.max_seconds > 0):
        p.error("Invalid time budget.")
    if args.temperature is not None and (not math.isfinite(args.temperature) or not 0 <= args.temperature <= 2):
        p.error("Invalid temperature.")
    if args.targets_file is not None:
        args.target = []
        try:
            if not args.targets_file.is_file():
                p.exit(2, "--targets-file must name a regular file.\n")
            with args.targets_file.open(encoding="utf-8-sig") as source:
                for line_number, line in enumerate(source, 1):
                    line = line.strip()
                    value = line.partition(",")[0].strip()
                    if line and not line.startswith("#") and value != "target":
                        try:
                            args.target.append(target_id(value))
                        except argparse.ArgumentTypeError:
                            p.exit(2, f"Invalid PROVIDER:MODEL at line {line_number} in --targets-file.\n")
        except (OSError, UnicodeError, ValueError):
            p.exit(2, "Could not read --targets-file as UTF-8 text.\n")
        if not args.target:
            p.exit(2, "--targets-file contains no model targets.\n")
    return args


def main(argv=None):
    args = arguments(argv)
    options = []
    if args.task:
        for task in dict.fromkeys(args.task):
            options.extend(["--task", task])
    else:
        options.extend(["--suite", args.suite or "pilot"])
    for flag in ("max_turns", "max_tokens", "temperature", "reasoning_effort", "guard",
                 "max_seconds", "task_jobs", "retries", "results"):
        value = getattr(args, flag)
        if value is not None:
            options.extend(["--" + flag.replace("_", "-"), str(value)])

    targets = list(dict.fromkeys(args.target))
    commands = [[sys.executable, str(ROOT / "src" / "runner.py"),
                 "--provider", provider, "--model", model, *options]
                for provider, model in targets]
    if args.dry_run:
        for command in commands:
            print(shlex.join(command))
        return 0

    def launch(command):
        try:
            return subprocess.run(command, check=False).returncode
        except OSError:
            print("Could not start the Python runner.", file=sys.stderr)
            return 1

    with ThreadPoolExecutor(max_workers=min(args.jobs, len(commands))) as pool:
        codes = list(pool.map(launch, commands))
    for (provider, model), code in zip(targets, codes):
        print(f"{provider}:{model}  exit {code}")
    return int(any(codes))


if __name__ == "__main__":
    sys.exit(main())
