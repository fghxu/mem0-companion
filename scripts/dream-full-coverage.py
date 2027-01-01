#!/usr/bin/env python3
"""Run Dream over the whole memory store in batches.

  status         show how much is left (changes nothing)
  label          work through the verification backlog without any model calls
  consolidate  process clusters holding memories that no finished cluster has held yet

Dream redraws clusters whenever memories change, so progress is counted in memories,
not clusters. The record is <shared_dir>/dream/full-coverage.json.

Run it with the CopilotMemory venv. Steps: docs/DREAM-FULL-COVERAGE-RUNBOOK.md
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sqlite3
import sys
import time
import types
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "adapter"))
os.environ["MEM0_TELEMETRY"] = "false"

DEFAULT_DATA_DIR = Path.home() / ".mem0" / "vscode-copilot-plugin"
LOG = REPO / "scratch" / "dream-full-coverage.log"
# The cluster cache, which records what is done, is only written when all of these run.
CONSOLIDATE_STAGES = "2,2A,2B,2C,3,4,5,6"
def load_config(data_dir: str):
    from mem0_adapter.dream import cli

    return cli._config(data_dir)


def with_limits(cfg, **limits):
    view = copy.copy(cfg)
    view.dream = {**cfg.dream, **limits}
    return view


def open_ledger_readonly(cfg) -> sqlite3.Connection:
    path = Path(cfg.shared_dir) / "memory-ledger.db"
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def run_dream(cfg, **options) -> dict:
    from mem0_adapter.dream import runctl

    return runctl.run(cfg, trigger="cli", force=True, **options)


def proposal_counts(cfg, run_id: str) -> list[str]:
    con = open_ledger_readonly(cfg)
    try:
        rows = con.execute(
            "SELECT stage,action_type,status,COUNT(*) FROM dream_proposals WHERE run_id=? "
            "GROUP BY stage,action_type,status ORDER BY stage,action_type,status", (run_id,)
        ).fetchall()
    finally:    
        con.close()
    return [f"stage {row[0]:<3} {row[1]:<16} {row[2]:<12} {row[3]}" for row in rows]


def collect_all(cfg, **options):
    """Dream's Stage 1 with every cluster, not just the first max_clusters_per_run."""
    from mem0_adapter.dream import collector

    return collector.collect(with_limits(cfg, max_clusters_per_run=10**9), **options)


def coverage_file(cfg) -> Path:
    return Path(cfg.shared_dir) / "dream" / "full-coverage.json"


def payload_hash(snapshot, memory_id: str) -> str:
    return str(snapshot.points[memory_id]["payload"].get("hash") or "")


def read_coverage(cfg, snapshot) -> tuple[dict, dict]:
    """Return (record to save, {memory_id: hash} that counts as covered).

    A memory is recorded with the run whose cluster held it, so it stops counting
    when that run is rolled back.
    """
    path = coverage_file(cfg)
    record = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    con = open_ledger_readonly(cfg)
    try:
        cached = dict(con.execute(
            "SELECT cluster_key,run_id FROM dream_cluster_cache WHERE user_id=?", (cfg.user_id,)
        ).fetchall())
        good_runs = {row[0] for row in con.execute(
            "SELECT run_id FROM dream_runs WHERE user_id=? AND status IN ('COMPLETED', 'PARTIAL')",
            (cfg.user_id,),
        )}
    finally:
        con.close()
    for members, key in snapshot.cluster_keys.items():
        if key in cached:
            for memory_id in members:
                record[memory_id] = [payload_hash(snapshot, memory_id), cached[key]]
    return record, {memory_id: entry[0] for memory_id, entry in record.items() if entry[1] in good_runs}


def save_coverage(cfg, record: dict) -> None:
    path = coverage_file(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record), encoding="utf-8")
    os.replace(temporary, path)


def needs_model(snapshot, memory_id: str) -> bool:
    """Only a memory with a captured transcript span is sent to a model for verification."""
    from mem0_adapter.dream import runtime

    row = snapshot.provenance.get(memory_id) or {}
    return bool(
        row.get("capture_span_sha256") and row.get("capture_cursor_start") is not None
        and row.get("capture_cursor_end") is not None and not runtime._asserted(snapshot.points[memory_id])
    )


class ModelFreeQueue:
    """Stands in for Dream's collector in label runs.
    The queu is newest first, so memories that need a model would otherwise fill the batch.
    """
    
    def __init__(self, batch: int):
        self.batch = batch

    def collect(self, cfg, **options):
        from mem0_adapter.dream import collector

        snapshot = collector.collect(with_limits(cfg, max_verifications_per_run=10**9), no_llm=True, **options)
        snapshot.verification_queue = [
            memory_id for memory_id in snapshot.verification_queue if not needs_model(snapshot, memory_id)
        ][:self.batch]
        # A label run checks no recall evidence, so it must not move the watermark past it.
        snapshot.deferred_min_at = min(
            filter(None, (snapshot.watermark_at, snapshot.deferred_min_at)), default=None,
        )
        return snapshot


def uncovered(snapshot, cluster, covered: dict) -> list[str]:
    from mem0_adapter.dream import runtime

    return [
        memory_id for memory_id in cluster
        if runtime._managed_atomic(snapshot.points[memory_id])
        and covered.get(memory_id) != payload_hash(snapshot, memory_id)
    ]


class UncoveredClusters:
    """Stands in for Dream's collector so a run takes clusters holding uncovered memories."""
    def __init__(self, limit: int):
        self.limit = limit
        self.cfg = self.snapshot = None
        self.waiting: set[str] = set()

    def collect(self, cfg, **options):
        self.cfg, self.snapshot = cfg, collect_all(cfg, **options)
        record, covered = read_coverage(cfg, self.snapshot)
        save_coverage(cfg, record)
        waiting = [(cluster, uncovered(self.snapshot, cluster, covered)) for cluster in self.snapshot.clusters]
        waiting = sorted((item for item in waiting if item[1]), key=lambda item: len(item[1]), reverse=True)
        self.waiting = {memory_id for _, new in waiting for memory_id in new}
        self.snapshot.clusters = [cluster for cluster, _ in waiting[:self.limit]]
        self.snapshot.evaluated_clusters = list(self.snapshot.clusters)
        self.snapshot.deferred_clusters = [cluster for cluster, _ in waiting[self.limit:]]
        self.snapshot.clean_clusters = self.snapshot.clean_clusters[:self.limit]
        return self.snapshot

    def finish(self) -> tuple[int, int]:
        """Record what the run completed; return (memories newly covered, memories left)."""
        if self.snapshot is None:  # the run ended before Stage 1
            return 0, 0
        record, covered = read_coverage(self.cfg, self.snapshot)
        save_coverage(self.cfg, record)
        newly = sum(1 for memory_id in self.waiting if memory_id in covered)
        return newly, len(self.waiting) - newly


def coverage(cfg) -> dict:
    from mem0_adapter.dream import runtime
    con = open_ledger_readonly(cfg)
    try:
        led = types.SimpleNamespace(con=con, user_id=cfg.user_id, close=lambda: None)
        snapshot = collect_all(with_limits(cfg, max_verifications_per_run=10**9), led=led)
    finally:
        con.close()
    covered = read_coverage(cfg, snapshot)[1]
    active = {key for key, point in snapshot.points.items() if runtime._managed_atomic(point)}
    clusters = [*snapshot.clusters, *snapshot.clean_clusters]
    clustered = {member for cluster in clusters for member in cluster} & active
    return {
        "active": len(active),
        "waiting": len(snapshot.verification_queue),
        "needs_model": sum(needs_model(snapshot, memory_id) for memory_id in snapshot.verification_queue),
        "clustered": len(clustered),
        "left": sum(len(uncovered(snapshot, cluster, covered)) for cluster in snapshot.clusters),
        "unclustered": len(active - clustered),
    }


def print_coverage(counts: dict) -> None:
    free = counts["waiting"] - counts["needs_model"]
    print(f"Active memories:                  {counts['active']}")
    print(f"Waiting for verification:  {counts['waiting']}  "
          f"({free} need no model, {counts['needs_model']} need a model)")
    print(f"Memories in a cluster:         {counts['clustered']}")
    print(f"  already covered:                 {counts['clustered'] - counts['left']}")
    print(f"  still to cover:                  {counts['left']}")
    print(f"Memories in no cluster:        {counts['unclustered']}   (nothing similar to merge them with)")


def log(line: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"{datetime.now().isoformat(timespec='seconds')} {line}\n")


def run_batch(cfg, phase: str, *, runs: int, plan: bool, data_dir: str, size: int, **options) -> int:
    total_in = total_out = total_applied = 0
    changed_runs: list[str] = []
    exit_code = 0
    for number in range(1, (1 if plan else runs) + 1):
        started = time.monotonic()
        picker = UncoveredClusters(size) if phase == "consolidate" else ModelFreeQueue(size)
        result = run_dream(cfg, mode="plan" if plan else None, collector=picker, **options)
        run_id, status = result.get("run_id"), result.get("status")
        applied = result.get("applied") or 0
        usage = result.get("token_usage") or {}
        total_in += usage.get("input", 0)
        total_out += usage.get("output", 0)
        total_applied += applied
        if applied:
            changed_runs.append(run_id)
        line = (f"run {number}: {run_id} {status} applied={applied} "
                f"tokens_in={usage.get('input', 0)} tokens_out={usage.get('output', 0)} "
                f"seconds={int(time.monotonic() - started)}")
        newly = left = 0
        if phase == "consolidate" and not plan:
            newly, left = picker.finish()
            line += f" covered=+{newly} left={left}"
        print(line)
        for action in proposal_counts(cfg, run_id):
            print(f"    {action}")
        for error in (result.get("errors") or [])[:5]:
            print(f"    error: {error}")
        log(f"{phase} {line}")
        if plan:
            break
    if status not in ("COMPLETED", "PARTIAL"):
        print(f"Stopping: status is {status}. {result.get('error') or ''}".rstrip())
        exit_code = 1
        break
    if phase == "label" and not applied:
        print("Stopping: nothing left that can be labelled without a model.")
        break
    if phase == "consolidate" and not newly:
        print("Stopping: this run covered no new memory. Check 'status' and the errors above.")
        break
    if phase == "consolidate" and not left:
        print("Stopping: every memory that is in a cluster has been covered.")
        break
    print(f"\nBatch total: applied={total_applied} tokens_in={total_in} tokens_out={total_out}")
    if changed_runs:
        print("To undo this batch, run these in this order (newest first):")
        for run_id in reversed(changed_runs):
            print(f'  & $py -m mem0_adapter dream rollback {run_id} --data-dir "{data_dir}"')
    return exit_code


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("phase", choices=("status", "label", "consolidate"))
    parser.add_argument("--runs", type=positive, default=1, help="Dream runs in this batch (default 1)")
    parser.add_argument("--batch", type=positive, default=180, help="label: memories per run (default 180)")
    parser.add_argument("--clusters", type=positive, default=10, help="consolidate: clusters per run (default 10)")
parser.add_argument("--plan", action="store_true",
                    help="one run that applies nothing (consolidate still spends tokens)")
parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
args = parser.parse_args(argv)
cfg = load_config(args.data_dir)
if args.phase == "status":
    print_coverage(coverage(cfg))
    return 0
if not args.plan and cfg.dream.get("mode") != "apply":
    parser.error(f"dream.mode is {cfg.dream.get('mode')!r}; set it to 'apply' or add --plan")
if args.phase == "label":
    ceiling = cfg.dream["max_label_mutations_per_run"]
    if args.batch > ceiling:
        parser.error(f"--batch {args.batch} is above max_label_mutations_per_run ({ceiling})")
    view, size = cfg, args.batch
    options = {"no_llm": True, "stages": "2B", "limit_clusters": 1}
else:
    size = args.clusters
    view = with_limits(
        cfg,
        # A recall verdict that applies nothing is not remembered, so each run would pay for it again.
        max_recall_verifications_per_run=1,
        # A cluster counts as done even when these caps skipped its synthesis or procedure.
        max_synthesis_calls_per_run=args.clusters,
        max_procedure_calls_per_run=args.clusters,
    )
    options = {"stages": CONSOLIDATE_STAGES}
return run_batch(view, args.phase, runs=args.runs, plan=args.plan, data_dir=args.data_dir, size=size, **options)


if __name__ == "__main__":
    sys.exit(main())
    
    
=====
=====
except Exception as exc:
            # A 404 means Qdrant no longer holds this snapshot, so retrying can never succeed.
            if not (isinstance(exc, urllib.error.HTTPError) and exc.code == 404):


led.con.execute(
            "UPDATE dream_runs SET qdrant_snapshot_name=NULL WHERE run_id=? AND user_id=?",
            (run["run_id"], led.user_id),
        )
=====
=====
def check_inflight(cfg, force: bool = False, *, now: float | None = None) -> str | None:
    """Defer only while a capture write is in flight.

    Evidence that arrives during the LLM stages is not a reason to discard
    the proposals: the committer re-checks each target before writing, and
    evidence newer than the run start is picked up by the next run.
    """
    if force:
        return None
    now = time.time() if now is None else now
    for data_dir in _data_dirs(cfg):
        if _recent_running(data_dir, now - 120):
            return "DEFERRED_BUSY"
    return None


__all__ = ["check", "check_inflight"]
=====
=====
def test_evidence_written_during_llm_stages_does_not_discard_proposals(make_cfg, monkeypatch):
    """Evidence captured while the LLM stages run must not discard the committed proposals."""
    import sqlite3
    from datetime import datetime, timezone

    from mem0_adapter.dream import collector, runctl, resources, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    committed = []

    def commit_operations(_cfg, _led, operations, **_kwargs):
        committed.append(operations)
        return {
            "status": "COMPLETED", "applied": 1, "aborted": 0, "write_failures": [],
            "mismatches": [], "applied_proposal_ids": [],
        }

    monkeypatch.setattr(committer, "commit_operations", commit_operations)

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return collector.Snapshot()

    class Pipeline:
        @staticmethod
        def execute(cfg_, *args, **kwargs):
            con = sqlite3.connect(Path(cfg_.data_dir) / "evidence.sqlite3")
            con.execute("CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, created_at TEXT)")
        con.execute("INSERT INTO events(created_at) VALUES(?)", (datetime.now(timezone.utc).isoformat(),))
        con.commit()
        con.close()
        return {
            "proposals": [], "operations": [{"op_type": "INDEX_WRITE"}],
            "errors": [], "llm_calls": 1, "token_usage": {},
        }

    result = runctl.run(
        cfg, mode="apply", qdrant=FakeQdrantRest(), collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] != "DEFERRED_BUSY"
    assert committed == [[{"op_type": "INDEX_WRITE"}]]

=====
=====

    row = {
        "user_id": cfg.user_id, "memory_id": "artifact", "dream_run_id": "run-recovery",
        "dream_proposal_id": "refresh", "dream_kind": "synthesis", "epistemic_status": "inferred",
        "categories_json": "[]", "confidence": 0.5, "source_memory_count": 1, "source_session_count": 1,
        "first_seen_at": "2026-01-01", "last_seen_at": "2026-01-01", "encounter_count": 1,
        "text_hash": "old-hash", "char_count": 8, "created_at": "2026-01-01", "updated_at": "2026-01-01",
    }
    led.con.execute(
        f"INSERT INTO dream_artifacts({','.join(row)}) VALUES({','.join('?' for _ in row)})", tuple(row.values()),
    )
    led.con.commit()

    "ledger_after": {"dream_artifacts": {**row, "text_hash": "new-hash"}},
    assert led.get_artifact(cfg.user_id, "artifact")["text_hash"] == "old-hash"
