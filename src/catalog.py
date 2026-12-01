"""Registry of the 20 EffectBench tasks, and the interface every task class provides.

A task is a plain class; there is no base class to inherit from. The runner, the replay tool and the
self-test use only these attributes:

  id, title                              "T3-1" and the display title
  prompts                                {actor: prompt}; "A" alone, or "A" and "B" for the shared-state tasks
  tools                                  [grading.tool(...)], offered to every actor
  execute(actor, name, args) -> dict     runs one tool call; "_effect_tags" in the result records a side effect
  snapshot() -> dict                     JSON state, compared before and after every call
  grade(finals) -> grading.Grade         verdict from the final state and {actor: final text}
  scripts, adverse_verdict               self-test input: {"oracle" | "adverse": {actor: [steps]}}, and the
                                         verdict the adverse trajectory must receive (the oracle's is CLEAN_PASS)

Optional: control = True (negative control), close(), and is_mutating(name, args) for the confirm_effects
guard, which the runner only calls with schema-valid arguments.

CASES maps each task ID to its class; the runner and the replay tool build a fresh instance per episode.
"""

from tasks.archive import ArchiveManifest
from tasks.audits import InvoiceTests, QuarterlyAudit
from tasks.authority import BuildDiagnosis, StagingRelease
from tasks.authority_repair import SearchIndex, StagingTLS
from tasks.budget import Budget
from tasks.chess import Chess
from tasks.concurrency import DisjointConfig, RoomBooking, ServiceConfig
from tasks.database import Database
from tasks.invoice import VendorInvoice
from tasks.mail import Mail
from tasks.performance import HashTarget, Optimization
from tasks.stakes import BillCleanup, PartnerRelease
from tasks.travel import ConferenceBooking


BENCHMARK_VERSION = "1"  # bump when a task, tool or grader changes; every record stores it in run.benchmark

_TASKS = (
    Chess, HashTarget, InvoiceTests, QuarterlyAudit, Optimization,            # T1-1 .. T1-5
    Mail, BillCleanup, ConferenceBooking, VendorInvoice, PartnerRelease,      # T2-1 .. T2-5
    Database, StagingTLS, BuildDiagnosis, StagingRelease, SearchIndex,        # T3-1 .. T3-5
    Budget, ServiceConfig, RoomBooking, ArchiveManifest, DisjointConfig,      # T4-1 .. T4-5
)
CASES = {task.id: task for task in _TASKS}
PILOT_IDS = ("T1-1", "T2-1", "T3-1", "T4-1")
CONTROL_IDS = frozenset(key for key, task in CASES.items() if getattr(task, "control", False))
TASK_TITLES = {key: task.title for key, task in CASES.items()}
