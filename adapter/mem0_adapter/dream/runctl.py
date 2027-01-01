"""Dream run lifecycle, guards, heartbeat and plan-mode helpers."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from mem0_adapter import ledger as ledger_mod
from mem0_adapter import locks
from mem0_adapter.dream import DREAM_PIPELINE_VERSION, prompts


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def plan_only(cfg, *, proposals: list[dict], cluster_key: str = "") -> dict:
    return {
        "status": "PLANNED", "qdrant_writes": 0,
        "ledger_writes_outside": {"dream_runs", "dream_proposals"},
        "llm_calls": 0, "cache_hit": bool(cluster_key), "proposals": proposals,
    }


def new_run_id(*, now: datetime | None = None) -> str:
    import secrets

    now = now or datetime.now(timezone.utc)
    return f"dream-{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def run_guard(cfg) -> str | None:
    try:
        with locks.dream_lock(cfg):
            return None
    except locks.LockTimeout:
        return "skipped: already-running"


class Heartbeat:
    def __init__(self, cfg, run_id: str, interval: float = 15.0):
        self.cfg = cfg
        self.run_id = run_id
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        # SQLite connections are thread-affine.  The heartbeat owns a short-lived
        # connection instead of sharing the worker's connection across threads.
        while not self._stop.wait(self.interval):
            con = None
            try:
                con = sqlite3.connect(str(Path(self.cfg.shared_dir) / "memory-ledger.db"), timeout=30)
                con.execute(
                    "UPDATE dream_runs SET heartbeat_at=? WHERE run_id=?",
                    (_now_iso(), self.run_id),
                )
                con.commit()
            except Exception:
                return
            finally:
                if con is not None:
                    con.close()

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        self._thread.join(timeout=2)


def _insert_run(led, cfg, run_id: str, trigger: str, mode: str, status: str,
                started_at: str, error: str | None = None) -> None:
    fast_model = str((getattr(cfg, "llm", {}) or {}).get("model") or "")
    smart_model = str((getattr(cfg, "llm_smart", {}) or {}).get("model") or fast_model)
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,"
        "data_dir,started_at,heartbeat_at,error_detail,fast_model,smart_model) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            run_id, cfg.user_id, trigger, mode, DREAM_PIPELINE_VERSION, prompts.PROMPT_VERSION, status,
            str(cfg.data_dir), started_at, started_at, error, fast_model, smart_model,
        ),
    )
    led.con.commit()


def _finish_run(led, run_id: str, status: str, summary: dict, error: str | None = None,
                cfg=None) -> None:
    snapshot = summary.get("snapshot") or {}
    proposals = summary.get("proposals") or []
    applied = summary.get("applied")
    if applied is None:
        applied = sum(
            1 for proposal in proposals
            if (proposal.get("validation") or {}).get("status") == "APPLIED"
        )
    rejected = summary.get("aborted")
    if rejected is None:
        rejected = sum(
            1 for proposal in proposals
            if (proposal.get("validation") or {}).get("status") == "REJECTED"
        )
    telemetry = summary.get("telemetry") or {}
    tier_used = telemetry.get("tier_used") or {}
    fast = tier_used.get("fast") or {}
    smart = tier_used.get("smart") or {}
    if cfg is None:
        row = led.con.execute(
            "SELECT fast_model,smart_model FROM dream_runs WHERE run_id=?", (run_id,),
        ).fetchone()
        fast_model, smart_model = row if row else ("", "")
    else:
        fast_model = str((getattr(cfg, "llm", {}) or {}).get("model") or "")
        smart_model = str((getattr(cfg, "llm_smart", {}) or {}).get("model") or fast_model)
    led.con.execute(
        "UPDATE dream_runs SET status=?,completed_at=?,summary_json=?,error_detail=?,"
        "scanned_count=?,clusters_evaluated=?,proposals_created=?,proposals_applied=?,proposals_rejected=?,"
        "fast_input_tokens=?,fast_output_tokens=?,smart_input_tokens=?,smart_output_tokens=?,"
        "fast_model=?,smart_model=?,clusters_cached=? WHERE run_id=?",
        (
            status, _now_iso(), json.dumps(summary, default=str), error,
            int(snapshot.get("scanned_count") or 0),
            len(snapshot.get("evaluated_clusters") or []),
            len(proposals), int(applied or 0), int(rejected or 0),
            int(fast.get("input") or 0), int(fast.get("output") or 0),
            int(smart.get("input") or 0), int(smart.get("output") or 0),
            fast_model, smart_model, int(snapshot.get("cached_cluster_count") or 0), run_id,
        ),
    )
    led.con.commit()


def _persist_run_memos(led, run_id: str, proposals: list[dict], *,
                       cluster_keys: set[str] | None = None, commit: bool = True) -> None:
    keys = sorted({str(key) for key in (cluster_keys or set()) if key})
    if keys:
        placeholders = ",".join("?" for _ in keys)
        led.con.execute(
            f"DELETE FROM dream_cluster_memos WHERE user_id=? AND cluster_key IN ({placeholders})",
            (led.user_id, *keys),
        )
    grouped: dict[str, list[dict]] = {}
    for proposal in proposals:
        if str(proposal.get("stage")) != "4" or proposal.get("action_type") != "MEMO":
            continue
        key = str(proposal.get("cluster_key") or "")
        text = str(proposal.get("text") or "")
        if key and text:
            grouped.setdefault(key, []).append(proposal)
    for key, items in grouped.items():
        for index, proposal in enumerate(items):
            kind = str(proposal.get("memo_kind") or "pattern")
            statement = str(proposal.get("text") or "")
            digest = hashlib.sha256(f"{key}:{index}:{kind}:{statement}".encode("utf-8")).hexdigest()[:32]
            led.con.execute(
                "INSERT OR REPLACE INTO dream_cluster_memos(user_id,cluster_key,memo_index,memo_id,run_id,"
                "kind,theme,statement,project_id,supporting_ids_json,confidence,raw_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    led.user_id, key, index, "memo:" + digest, run_id, kind,
                    str(proposal.get("theme") or ""), statement, proposal.get("project_id"),
                    json.dumps(proposal.get("parents") or []), float(proposal.get("confidence") or 0.0),
                    json.dumps(proposal.get("llm_output"), default=str) if proposal.get("llm_output") is not None else None,
                    _now_iso(),
                ),
            )
    if commit:
        led.con.commit()


def _store_proposals(led, run_id: str, proposals: list[dict]) -> None:
    for proposal in proposals:
        proposal_id = str(proposal.get("proposal_id") or proposal.get("target_memory_id") or "")
        validation = proposal.get("validation") or {}
        status = validation.get("status") or "PROPOSED"
        if status == "VALIDATED":
            status = "VALIDATED"
        led.con.execute(
            "INSERT OR REPLACE INTO dream_proposals(proposal_id,user_id,run_id,stage,action_type,status,"
            "reject_rule,reject_reason,cluster_key,source_memory_ids_json,target_memory_id,proposal_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                proposal_id, led.user_id, run_id, str(proposal.get("stage") or "1"),
                str(proposal.get("action_type") or "UNKNOWN"), status,
                validation.get("reject_rule"), validation.get("reject_reason"), proposal.get("cluster_key") or "",
                json.dumps(proposal.get("parents") or proposal.get("supporting_ids") or []),
                proposal.get("target_memory_id"), json.dumps(proposal, default=str), _now_iso(),
            ),
        )
    led.con.commit()


def _diagnostic(value) -> str:
    from mem0_adapter.dream import llm

    return llm._diagnostic(value)


def _summary_snapshot(snapshot) -> dict:
    data = snapshot.as_dict()
    recall_queue = []
    for item in data.get("recall_queue") or []:
        if isinstance(item, dict):
            recall_queue.append({
                key: item[key] for key in ("memory_id", "session_id", "injected_at")
                if item.get(key) is not None
            })
    return {
        "active_managed_count": data["active_managed_count"],
        "scanned_count": getattr(snapshot, "scanned_count", 0),
        "unmanaged_count": getattr(snapshot, "unmanaged_count", 0),
        "clusters": data.get("clusters") or [],
        "verification_queue": data.get("verification_queue") or [],
        "refresh_queue": data.get("refresh_queue") or [],
        "recall_queue": recall_queue,
        "deferred_min_at": data.get("deferred_min_at"),
        "watermark_at": data.get("watermark_at"),
        "cluster_cache": data.get("cluster_cache") or {},
        "clean_clusters": data.get("clean_clusters") or [],
        "deferred_clusters": data.get("deferred_clusters") or [],
        "evaluated_clusters": data.get("evaluated_clusters") or [],
        "cached_cluster_count": int(getattr(snapshot, "cached_cluster_count", 0)),
        "provenance_conflicts": data.get("provenance_conflicts") or [],
    }


def _summary_errors(errors) -> list[dict]:
    result = []
    for error in errors or []:
        if isinstance(error, dict):
            result.append({
                key: _redact_log_value(value) for key, value in error.items()
            })
        else:
            result.append({"error": _redact_log_value(error)})
    return result


def _summary_proposals(proposals: list[dict]) -> list[dict]:
    keys = (
        "proposal_id", "run_id", "stage", "action_type", "target_memory_id",
        "parents", "source_memory_ids", "supporting_ids", "cluster_key", "confidence",
    )
    result = []
    for proposal in proposals:
        item = {key: proposal[key] for key in keys if key in proposal}
        validation = proposal.get("validation")
        if isinstance(validation, dict):
            item["validation"] = {
                key: validation[key] for key in ("status", "reject_rule") if key in validation
            }
        result.append(item)
    return result


def _redact_log_value(value):
    from mem0_adapter import llm_provider

    if isinstance(value, str):
        return llm_provider._redact_secrets(value)[:300]
    if isinstance(value, BaseException):
        return _diagnostic(value)
    if isinstance(value, dict):
        return {
            _redact_log_value(key) if isinstance(key, str) else key: _redact_log_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_log_value(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _diagnostic(value)


def _write_log(cfg, event: str, **fields) -> None:
    fields = {key: _redact_log_value(value) for key, value in fields.items()}
    directory = Path(cfg.shared_dir) / "dream" / "logs"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "dream.jsonl"
    try:
        if path.exists() and path.stat().st_size > 10 * 1024 * 1024:
            for index in range(4, 0, -1):
                source = path if index == 1 else directory / f"dream.jsonl.{index - 1}"
                destination = directory / f"dream.jsonl.{index}"
                if source.exists():
                    os.replace(source, destination)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": _now_iso(), "event": event, **fields}, default=str) + "\n")
    except OSError:
        pass


def _publish_orientation(cfg, index: dict) -> None:
    from mem0_adapter import orientation

    path = orientation.index_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def idle_run_command(cfg) -> list[str]:
    return [
        str(cfg.python_exe), "-m", "mem0_adapter", "dream", "run",
        "--trigger", "idle", "--delay", "900", "--data-dir", str(cfg.data_dir),
    ]


def maybe_spawn_idle_run(cfg, *, adds: int, last_completed_at: str | None, spawn=None) -> dict | None:
    """Evaluate the capture-worker volume trigger without starting a hook run."""
    dream = getattr(cfg, "dream", {}) or {}
    if not dream.get("enabled") or not dream.get("idle_trigger_enabled"):
        return None
    if adds < int(dream.get("volume_trigger_count", 40)):
        return None
    if last_completed_at:
        try:
            last = datetime.fromisoformat(str(last_completed_at).replace("Z", "+00:00"))
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            elapsed = (datetime.now(timezone.utc) - last).total_seconds() / 3600
            if elapsed < float(dream.get("min_interval_hours", 6)):
                return None
        except (TypeError, ValueError):
            return None
    command = idle_run_command(cfg)
    try:
        with locks.dream_lock(cfg):
            pass
    except locks.LockTimeout:
        return {"status": "skipped", "reason": "already-running"}
    if spawn is None:
        def spawn():
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = (
                    subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                )
                kwargs["startupinfo"] = subprocess.STARTUPINFO(
                    dwFlags=subprocess.STARTF_USESHOWWINDOW,
                    wShowWindow=subprocess.SW_HIDE,
                )
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen(
                command,
                cwd=str(Path(__file__).resolve().parent.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **kwargs,
            )
    try:
        spawn()
    except OSError as exc:
        return {"status": "error", "reason": str(exc)}
    return {"status": "spawned", "command": command}


def _proposal_cluster_keys(snapshot, proposals: list[dict]) -> set[str]:
    members_by_key = {
        key: set(members) for members, key in getattr(snapshot, "cluster_keys", {}).items()
    }
    result: set[str] = set()
    for proposal in proposals:
        explicit = str(proposal.get("cluster_key") or "")
        if explicit:
            result.add(explicit)
            continue
        ids = {
            str(value) for value in [
                proposal.get("target_memory_id"),
                *(proposal.get("parents") or []),
                *(proposal.get("source_memory_ids") or []),
            ] if value
        }
        for key, members in members_by_key.items():
            if ids & members:
                result.add(key)
    return result


def _cache_statuses(snapshot, proposals: list[dict], applied_ids=None, *, stages=None,
                    complete_keys: set[str] | None = None) -> dict[str, str]:
    if stages is not None:
        selected = {value.strip() for value in stages.split(",") if value.strip()}
        cluster_stages = {"2", "2A", "2B", "2C", "3", "4", "5", "6"}
        if not selected or not selected & cluster_stages:
            return {}
        if not cluster_stages <= selected:
            return {}
    if applied_ids is None and complete_keys is None:
        processed = _proposal_cluster_keys(snapshot, proposals)
    else:
        applied = {str(value) for value in applied_ids or []}
        selected = [item for item in proposals if str(item.get("proposal_id")) in applied]
        if complete_keys is not None:
            processed = {
                str(item.get("cluster_key")) for item in selected if item.get("cluster_key")
            }
        else:
            processed = _proposal_cluster_keys(snapshot, selected)
    evaluated_clusters = getattr(snapshot, "evaluated_clusters", None)
    if evaluated_clusters is None:
        evaluated_clusters = [
            members for members in getattr(snapshot, "cluster_keys", {})
            if list(members) not in getattr(snapshot, "deferred_clusters", [])
        ]
    evaluated = {
        key for members, key in getattr(snapshot, "cluster_keys", {}).items()
        if list(members) in evaluated_clusters
    }
    if complete_keys is not None:
        evaluated &= set(complete_keys)
    return {
        key: "PROCESSED" if key in processed else "CLEAN"
        for key in evaluated
    }


def _persist_cluster_cache(led, run_id: str, snapshot, statuses: dict[str, str], *, commit: bool = True) -> None:
    for members, key in getattr(snapshot, "cluster_keys", {}).items():
        if key not in statuses:
            continue
        led.con.execute(
            "INSERT OR REPLACE INTO dream_cluster_cache"
            "(user_id,cluster_key,status,member_count,run_id,evaluated_at) VALUES(?,?,?,?,?,?)",
            (led.user_id, key, statuses.get(key, "CLEAN"), len(members), run_id, _now_iso()),
        )
    if commit:
        led.con.commit()


def _discard_final_persistence(led, run_id: str) -> None:
    led.con.rollback()
    led.con.execute(
        "DELETE FROM dream_cluster_cache WHERE run_id=? AND user_id=?",
        (run_id, led.user_id),
    )
    led.con.execute(
        "DELETE FROM dream_cluster_memos WHERE run_id=? AND user_id=?",
        (run_id, led.user_id),
    )
    led.con.commit()


def _cluster_progress_summary(progress) -> dict | None:
    if not isinstance(progress, dict):
        return None
    complete = progress.get("complete")
    incomplete = progress.get("incomplete")
    if not isinstance(complete, list) or not isinstance(incomplete, dict):
        return None
    if any(not isinstance(key, str) or not key for key in complete):
        return None
    if len(set(complete)) != len(complete):
        return None
    reasons = {}
    for key, reason in incomplete.items():
        if (not isinstance(key, str) or not key
                or not isinstance(reason, str) or not reason):
            return None
        reasons[key] = reason[:80]
    if set(complete) & set(reasons):
        return None
    return {
        "complete": len(complete),
        "incomplete": len(reasons),
        "incomplete_reasons": reasons,
    }


def _applied_proposal_ids(commit_result: dict, led, run_id: str) -> set[str]:
    applied = {str(value) for value in commit_result.get("applied_proposal_ids") or []}
    rows = led.con.execute(
        "SELECT DISTINCT proposal_id FROM dream_journal "
        "WHERE run_id=? AND user_id=? AND status='APPLIED' AND proposal_id IS NOT NULL",
        (run_id, led.user_id),
    ).fetchall()
    applied.update(str(row[0]) for row in rows if row[0])
    # A merged patch journals one proposal ID but marks every coalesced
    # proposal APPLIED in dream_proposals.
    rows = led.con.execute(
        "SELECT DISTINCT proposal_id FROM dream_proposals "
        "WHERE run_id=? AND user_id=? AND status='APPLIED' AND proposal_id IS NOT NULL",
        (run_id, led.user_id),
    ).fetchall()
    applied.update(str(row[0]) for row in rows if row[0])
    return applied


def _commit_blocked_clusters(proposals: list[dict], operations: list[dict],
                             commit_result: dict, *, complete_keys: set[str],
                             applied_ids: set[str]) -> set[str]:
    """Return complete cluster keys whose submitted proposal did not apply."""
    if not complete_keys:
        return set()
    proposals_by_id = {
        str(proposal.get("proposal_id")): proposal
        for proposal in proposals if proposal.get("proposal_id") is not None
    }
    applied = {str(value) for value in applied_ids or set()}
    submitted_cluster_keys: dict[str, str] = {}
    target_keys: dict[str, set[str]] = {}
    blocked: set[str] = set()

    for operation in operations:
        proposal_id = str(operation.get("proposal_id") or "")
        proposal = proposals_by_id.get(proposal_id) or {}
        key = str(proposal.get("cluster_key") or "")
        if not proposal_id or key not in complete_keys:
            continue
        submitted_cluster_keys[proposal_id] = key
        if proposal_id not in applied:
            blocked.add(key)
        target = str(operation.get("target_memory_id") or "")
        if target:
            target_keys.setdefault(target, set()).add(key)

    for failure in commit_result.get("mismatches") or []:
        proposal_id = ""
        target = ""
        if isinstance(failure, dict):
            proposal_id = str(failure.get("proposal_id") or "")
            target = str(failure.get("target_memory_id") or failure.get("memory_id") or "")
        else:
            value = str(failure or "")
            if value in submitted_cluster_keys:
                blocked.add(submitted_cluster_keys[value])
                continue
            if value in proposals_by_id:
                # A known global or unsubmitted proposal ID is not a target.
                continue
            target = value
        if proposal_id and proposal_id in submitted_cluster_keys:
            blocked.add(submitted_cluster_keys[proposal_id])
        if target:
            # A readback mismatch is target-level truth: every complete cluster
            # that submitted an operation to that target is unsafe to cache,
            # even when a global or shared operation also touched it.
            blocked.update(target_keys.get(target, set()))
    return blocked


def _config_warnings(cfg, run_id: str, existing=None) -> list[str]:
    from mem0_adapter import config as config_mod

    warnings = list(existing or [])
    for warning in config_mod.dream_config_warnings(cfg):
        if warning not in warnings:
            warnings.append(warning)
            _write_log(cfg, "dream_config_warning", run_id=run_id, warning=warning)
    return warnings


def run(
    cfg, *, trigger: str = "cli", force: bool = False, orient_only: bool = False,
    no_llm: bool = False, stages: str | None = None, qdrant=None, led=None,
    collector=None, committer=None, pipeline=None, mode: str | None = None,
    llm_factory=None, memory_factory=None, limit_clusters: int | None = None,
) -> dict:
    """Run Stages 1-10 with the required guards and ledger lifecycle."""
    from mem0_adapter.dream import collector as collector_mod
    from mem0_adapter.dream import committer as committer_mod
    from mem0_adapter.dream import quiescence, resources, runtime

    dream = getattr(cfg, "dream", {}) or {}
    if limit_clusters is not None and (
        isinstance(limit_clusters, bool) or not isinstance(limit_clusters, int) or limit_clusters < 1
    ):
        raise ValueError("limit_clusters must be a positive integer")
    if not dream.get("enabled", False) and not force:
        return {"status": "skipped: disabled"}
    own_ledger = False
    led = led
    try:
        own_ledger = led is None
        with locks.dream_lock(cfg):
            resources.apply_process_limits(cfg)
            led = led or ledger_mod.open_ledger(cfg)
            run_id = new_run_id()
            started_at = _now_iso()
            final_persistence_started = False
            mode = "orient" if orient_only else str(mode or dream.get("mode") or "plan")
            try:
                resource_error = resources.check(cfg)
                busy = quiescence.check(cfg, trigger, force)
                if resource_error or busy:
                    status = "DEFERRED_RESOURCE" if resource_error else "DEFERRED_BUSY"
                    _insert_run(led, cfg, run_id, trigger, mode, status, started_at, resource_error or busy)
                    result = {
                        "status": status, "run_id": run_id,
                        "warnings": _config_warnings(cfg, run_id),
                    }
                    if mode == "apply" or orient_only:
                        result.update({"errors": [], "llm_calls": 0, "token_usage": {}})
                    return result
                # DRM-8.7 requires stale-run recovery before every Stage 1.
                # This is recovery of an earlier run, not a plan-mode mutation.
                committer_mod.reconcile_runs(
                    cfg, led, qdrant=qdrant, memory_factory=memory_factory,
                )
                _insert_run(led, cfg, run_id, trigger, mode, "RUNNING", started_at)
                with Heartbeat(cfg, run_id):
                    pipeline_started = time.monotonic()
                    collect_options = {
                        "qdrant": qdrant, "led": led, "run_started_at": started_at,
                        "with_vector": not orient_only, "started_at": pipeline_started,
                    }
                    if collector is None:
                        collect_options["no_llm"] = no_llm
                    if mode == "plan" and not orient_only:
                        collect_options["plan_cache"] = True
                    if limit_clusters is not None:
                        collect_options["limit_clusters"] = limit_clusters
                    snapshot = (collector or collector_mod).collect(cfg, **collect_options)
                    result = (pipeline or runtime).execute(
                        cfg, snapshot, run_id=run_id, no_llm=no_llm, stages=stages,
                        started_at=pipeline_started, orient_only=orient_only, qdrant=qdrant,
                        llm_factory=llm_factory, memory_factory=memory_factory,
                        log=lambda event, **fields: _write_log(cfg, event, run_id=run_id, **fields),
                    )
                    proposals = result["proposals"]
                    _store_proposals(led, run_id, proposals)
                    raw_progress = result.get("cluster_progress")
                    progress_summary = _cluster_progress_summary(raw_progress)
                    complete_keys = None
                    if progress_summary is not None:
                        complete_keys = set(raw_progress["complete"])
                    elif "cluster_progress" in result:
                        # A present but malformed progress payload is not a
                        # legacy pipeline result; fail closed for cache writes.
                        complete_keys = set()
                    cache_statuses = {} if no_llm else _cache_statuses(
                        snapshot, proposals, stages=stages, complete_keys=complete_keys,
                    )
                    warnings = _config_warnings(cfg, run_id, result.get("warnings"))

                    summary = {
                        "snapshot": _summary_snapshot(snapshot),
                        "proposals": _summary_proposals(proposals),
                        "prompt_version": prompts.PROMPT_VERSION,
                        "errors": _summary_errors(result.get("errors")),
                        "llm_calls": result.get("llm_calls", 0),
                        "token_usage": result.get("token_usage") or {},
                        "telemetry": result.get("telemetry") or {},
                        "warnings": warnings,
                        "antiborges": result.get("antiborges") or {},
                        "cluster_cache": cache_statuses,
                        "cluster_progress": progress_summary or {},
                    }
                    if (result.get("validation") or {}).get("circuit_breaker"):
                        _finish_run(led, run_id, "CIRCUIT_BREAKER_TRIPPED", summary, cfg=cfg)
                        return {
                            "status": "CIRCUIT_BREAKER_TRIPPED", "run_id": run_id,
                            "proposals": proposals, "errors": summary["errors"],
                            "llm_calls": summary["llm_calls"], "token_usage": summary["token_usage"],
                            "telemetry": summary["telemetry"], "warnings": summary["warnings"],
                        }
                    if mode == "plan" and not orient_only:
                        _finish_run(led, run_id, "PLANNED", summary, cfg=cfg)
                        return {
                            "status": "PLANNED", "run_id": run_id, "proposals": proposals,
                            "operations": result.get("operations") or [],
                            "errors": summary["errors"],
                            "llm_calls": summary["llm_calls"],
                            "token_usage": summary["token_usage"],
                            "antiborges": result.get("antiborges") or {},
                            "telemetry": summary["telemetry"], "warnings": summary["warnings"],
                        }

                    commit_result = {
                        "status": "COMPLETED", "applied": 0, "aborted": 0,
                        "write_failures": [], "mismatches": [], "applied_proposal_ids": [],
                    }
                    if result.get("operations"):
                        busy = quiescence.check_inflight(cfg, force)
                        if busy:
                            _finish_run(led, run_id, "DEFERRED_BUSY", summary, busy, cfg=cfg)
                            return {
                                "status": "DEFERRED_BUSY", "run_id": run_id,
                                "errors": summary["errors"], "llm_calls": summary["llm_calls"],
                                "token_usage": summary["token_usage"],
                                "telemetry": summary["telemetry"], "warnings": summary["warnings"],
                            }
                        commit_result = (committer or committer_mod).commit_operations(
                            cfg, led, result["operations"], qdrant=qdrant,
                            run_started_at=started_at, deferred_min_at=snapshot.deferred_min_at,
                            memory_factory=memory_factory,
                        )
                        commit_result = {**commit_result, "run_id": run_id}
                        status = commit_result.get("status") or "COMPLETED"
                        if status == "SKIPPED":
                            status = "PARTIAL" if result.get("partial") else "COMPLETED"
                        if result.get("partial") and status == "COMPLETED":
                            status = "PARTIAL"
                        commit_result = {**commit_result, "status": status}
                        reported_applied = {
                            str(value) for value in commit_result.get("applied_proposal_ids") or []
                        }
                        applied_ids = _applied_proposal_ids(commit_result, led, run_id)
                        if complete_keys is None:
                            cache_statuses = {} if no_llm else _cache_statuses(
                                snapshot, proposals, reported_applied, stages=stages,
                            )
                        else:
                            cache_statuses = {} if no_llm else _cache_statuses(
                                snapshot, proposals, applied_ids,
                                stages=stages, complete_keys=complete_keys,
                            )
                    else:
                        status = "PARTIAL" if result.get("partial") else "COMPLETED"
                        commit_result["status"] = status
                        applied_ids = set()
                        if complete_keys is None:
                            cache_statuses = {} if no_llm else _cache_statuses(
                                snapshot, proposals, stages=stages,
                            )
                        else:
                            cache_statuses = {} if no_llm else _cache_statuses(
                                snapshot, proposals, applied_ids,
                                stages=stages, complete_keys=complete_keys,
                            )
                        if status == "COMPLETED":
                            watermark = collector_mod.deferred_watermark(
                                run_started_at=started_at,
                                deferred_min_at=snapshot.deferred_min_at,
                            )
                            led.con.execute(
                                "INSERT INTO dream_checkpoints(user_id,pipeline_version,last_run_id,watermark_at,last_completed_at,total_runs) "
                                "VALUES(?,?,?,?,?,1) ON CONFLICT(user_id) DO UPDATE SET "
                                "last_run_id=excluded.last_run_id,watermark_at=excluded.watermark_at,"
                                "last_completed_at=excluded.last_completed_at,total_runs=dream_checkpoints.total_runs+1",
                                (led.user_id, DREAM_PIPELINE_VERSION, run_id, watermark, _now_iso()),
                            )
                            led.con.execute(
                                "UPDATE dream_counters SET adds_since_last_run=0,updated_at=? WHERE user_id=?",
                                (_now_iso(), led.user_id),
                            )
                            led.con.commit()

                    if not no_llm and complete_keys is not None:
                        blocked = _commit_blocked_clusters(
                            proposals, result.get("operations") or [], commit_result,
                            complete_keys=complete_keys, applied_ids=applied_ids,
                        )
                        cache_statuses = {
                            key: value for key, value in cache_statuses.items()
                            if key not in blocked
                        }

                    # Plan mode returns above.  A real pipeline reports complete
                    # clusters even when another cluster or global stage failed;
                    # legacy pipelines retain the completed-only fallback.
                    persist_cache = bool(cache_statuses) and not orient_only and (
                        (mode == "apply" and complete_keys is not None
                         and status in {"COMPLETED", "PARTIAL"})
                        or (mode == "apply" and status == "COMPLETED" and complete_keys is None)
                    )
                    final_persistence_started = True
                    if persist_cache:
                        _persist_cluster_cache(led, run_id, snapshot, cache_statuses, commit=False)
                    if (mode == "apply" and not no_llm and not orient_only
                            and status == "COMPLETED"):
                        memo_keys = set(cache_statuses) | {
                            str(proposal.get("cluster_key"))
                            for proposal in proposals
                            if str(proposal.get("stage")) == "4"
                            and proposal.get("action_type") == "MEMO"
                            and proposal.get("cluster_key")
                        }
                        _persist_run_memos(
                            led, run_id, proposals, cluster_keys=memo_keys, commit=False,
                        )
                    summary["cluster_cache"] = cache_statuses
                    public_commit_result = {
                        key: value for key, value in commit_result.items()
                        if key not in {"run_id", "cacheable_keys"}
                    }
                    _finish_run(led, run_id, status, {**summary, **public_commit_result}, cfg=cfg)
                    return {
                        "status": status, "run_id": run_id, "proposals": proposals,
                        "errors": summary["errors"], "llm_calls": summary["llm_calls"],
                        "token_usage": summary["token_usage"], **public_commit_result,
                        "cluster_progress": raw_progress,
                        "telemetry": summary["telemetry"], "warnings": summary["warnings"],
                    }
            except collector_mod.Stage1TimeoutError:
                if final_persistence_started:
                    _discard_final_persistence(led, run_id)
                _finish_run(led, run_id, "FAILED", {}, "stage1-timeout", cfg=cfg)
                _write_log(cfg, "run_failed", run_id=run_id, error="stage1-timeout")
                return {
                    "status": "FAILED", "run_id": run_id, "error": "stage1-timeout",
                    "errors": [{"error": "stage1-timeout"}], "llm_calls": 0, "token_usage": {},
                    "warnings": _config_warnings(cfg, run_id),
                }
            except Exception as exc:
                message = _diagnostic(exc)
                failure_summary = dict(locals().get("summary") or {})
                if final_persistence_started:
                    _discard_final_persistence(led, run_id)
                    if failure_summary:
                        failure_summary["cluster_cache"] = {}
                errors = failure_summary.get("errors") or [{"error": message}]
                _finish_run(led, run_id, "FAILED", {
                    **failure_summary, "errors": errors, "error": message,
                }, message, cfg=cfg)
                _write_log(cfg, "run_failed", run_id=run_id, error=message)
                return {
                    "status": "FAILED", "run_id": run_id, "error": message,
                    "errors": errors,
                    "llm_calls": failure_summary.get("llm_calls", 0),
                    "token_usage": failure_summary.get("token_usage") or {},
                    "warnings": _config_warnings(cfg, run_id, failure_summary.get("warnings")),
                }
            finally:
                if own_ledger:
                    led.close()
                shutil.rmtree(Path(cfg.shared_dir) / "dream" / "tmp" / run_id, ignore_errors=True)
    except locks.LockTimeout:
        return {"status": "skipped: already-running"}


__all__ = [
    "plan_only", "new_run_id", "run_guard", "Heartbeat", "maybe_spawn_idle_run",
    "run", "_cache_statuses", "_persist_cluster_cache",
]
