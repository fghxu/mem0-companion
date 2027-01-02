"""Executable Dream pipeline used by the run lifecycle.

Stages 2-8 produce proposals and their operations.  Stage 9 validates the
proposals; Stage 10 is deliberately left to ``committer`` so plan mode can use
exactly the same proposals without performing any writes.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mem0_adapter import config as config_mod
from mem0_adapter import entities
from mem0_adapter import platforms

platforms.disable_mem0_telemetry()

from mem0_adapter.dream import DREAM_NAMESPACE, DREAM_PIPELINE_VERSION
from mem0_adapter.dream import collector, committer, consolidator, encounters, llm, models
from mem0_adapter.dream import orienter, prompts, reflector, transcripts, validator


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _payload(point: dict | None) -> dict:
    if not point:
        return {}
    value = point.get("payload")
    return value if isinstance(value, dict) else point


def _meta(point: dict | None) -> dict:
    payload = _payload(point)
    metadata = payload.get("metadata")
    provenance = point.get("provenance") if isinstance(point, dict) else None
    merged = {**payload, **metadata} if isinstance(metadata, dict) else dict(payload)
    if isinstance(point, dict) and point.get("classification"):
        merged["classification"] = point["classification"]
    if isinstance(provenance, dict):
        merged.update(provenance)
    return merged


def _text(point: dict | None) -> str:
    payload = _payload(point)
    return str(payload.get("data") or payload.get("memory") or payload.get("text") or "")


def _id(point: dict) -> str:
    return str(point.get("id") or point.get("memory_id") or "")


def _active(point: dict) -> bool:
    meta = _meta(point)
    return (
        not meta.get("archived")
        and meta.get("origin") != "dream"
        and meta.get("classification") != "unmanaged"
        and (point.get("classification") if isinstance(point, dict) else None) != "unmanaged"
        and _payload(point).get("managed") is not False
    )


def _asserted(point: dict) -> bool:
    meta = _meta(point)
    return bool(meta.get("verbatim") or meta.get("memory_source") == "memory_add")


def _managed_atomic(point: dict) -> bool:
    classification = point.get("classification") or _meta(point).get("classification")
    return _active(point) and classification not in ("dream", "unmanaged")


def _session(point: dict, snapshot=None) -> str:
    provenance = point.get("provenance") if isinstance(point, dict) else None
    if not isinstance(provenance, dict) or not provenance:
        provenance = (snapshot.provenance.get(str(_id(point))) or {}) if snapshot is not None else {}
    if isinstance(provenance, dict) and provenance:
        return str(provenance.get("session_id") or "")
    meta = _meta(point)
    return str(meta.get("session_id") or "")


def _session_start(point: dict, snapshot=None) -> str:
    provenance = point.get("provenance") if isinstance(point, dict) else None
    if not isinstance(provenance, dict) or not provenance:
        provenance = (snapshot.provenance.get(str(_id(point))) or {}) if snapshot is not None else {}
    meta = _meta(point)
    return str(
        provenance.get("session_start") or meta.get("session_start")
        or meta.get("first_seen_at") or provenance.get("created_at") or ""
    )


def _point(snapshot, memory_id: str) -> dict:
    point = snapshot.points.get(str(memory_id))
    if point is None:
        return {"id": str(memory_id), "payload": {}}
    return {**point, "provenance": snapshot.provenance.get(str(memory_id)) or {}}


def _prov(snapshot, memory_id: str) -> dict:
    return snapshot.provenance.get(str(memory_id)) or {}


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result


def _record(point: dict, slice_text: str = "", snapshot=None) -> dict:
    meta = _meta(point)
    provenance = point.get("provenance") if isinstance(point, dict) else None
    if not isinstance(provenance, dict) or not provenance:
        provenance = (snapshot.provenance.get(str(_id(point))) or {}) if snapshot is not None else {}
    return {
        "memory_id": _id(point), "text": _text(point),
        "entities": sorted(entities.extract(_text(point))),
        "session_id": _session(point, snapshot), "project_id": meta.get("project_id"),
        "host": provenance.get("host") or meta.get("host") or meta.get("machine"),
        "session_start": provenance.get("session_start") or meta.get("session_start") or meta.get("first_seen_at"),
        "verbatim": _asserted(point), "slice": slice_text,
    }


def _artifact_id(proposal_id: str) -> str:
    return str(uuid.uuid5(DREAM_NAMESPACE, proposal_id))


def _proposal_id(run_id: str, cluster_key: str, stage: str, index: int) -> str:
    return committer.proposal_id(run_id, cluster_key, stage, index)


def _tokens_for(snapshot, ids) -> dict:
    """CAS tokens for only the memories an operation can touch or cite."""
    out = {}
    for value in ids:
        key = str(value)
        if key in snapshot.tokens:
            out[key] = snapshot.tokens[key]
    return out


def _patch(target: str, fields: dict, snapshot, proposal: dict, **extra) -> dict:
    fields = dict(fields)
    if fields.get("archived") and "archived_at" not in fields:
        fields["archived_at"] = _now()
    operation = {
        "op_type": "QDRANT_PATCH", "target_memory_id": target,
        "fields": dict(fields), "expected_token": snapshot.tokens.get(target) or {},
        "expected_tokens": {},
        "parents": list(proposal.get("parents") or []),
    }
    operation.update(extra)
    operation["expected_tokens"] = _tokens_for(
        snapshot, [operation.get("target_memory_id"), *(operation.get("parents") or [])],
    )
    return operation


def _lemmatized(text: str) -> str:
    try:
        from mem0.utils.lemmatization import lemmatize_for_bm25
        return lemmatize_for_bm25(text) or text
    except Exception:  # noqa: BLE001 - lemmatizer is optional
        return text


def _insert(proposal: dict, snapshot, cfg, run_id: str, *, kind: str, text: str,
            categories: list[str], tags: list[str], confidence: float) -> dict:
    target = str(proposal.get("update_artifact_id") or proposal.get("target_memory_id") or _artifact_id(proposal["proposal_id"]))
    proposal["target_memory_id"] = target
    parents = [_point(snapshot, value) for value in proposal.get("parents") or []]
    now = _now()
    aggregate = encounters.artifact_aggregate(parents, snapshot.encounters)
    first = aggregate["first_seen_at"] or now
    last = aggregate["last_seen_at"] or now
    projects = {_meta(parent).get("project_id") for parent in parents}
    projects.discard(None)
    dirs: set[str] = set()
    for parent in parents:
        value = _meta(parent).get("dirs") or []
        if isinstance(value, str):
            value = [value]
        dirs.update(str(item) for item in value)
    existing = _payload(snapshot.points.get(target))
    epistemic = {"correction": "corrected", "consolidation": "consolidated",
                 "synthesis": "inferred", "verified_procedure": "verified_procedure"}[kind]
    categories = ["synthesized_knowledge", *[value for value in categories if value != "synthesized_knowledge"]]
    payload = {
        "data": text, "hash": _md5(text), "text_lemmatized": _lemmatized(text),
        "user_id": cfg.user_id, "created_at": existing.get("created_at") or now,
        "updated_at": now, "origin": "dream", "host": "dream", "source_agent": "mem0-dream",
        "machine": getattr(cfg, "machine_id", "dream"),
        "project_id": next(iter(projects)) if len(projects) == 1 else None,
        "dirs": sorted(dirs), "dream_kind": kind, "epistemic_status": epistemic,
        "derivation_depth": 1, "category": "synthesized_knowledge", "categories": categories,
        "tags": list(tags), "confidence": min(0.95, float(confidence)),
        "archived": False, "dream_state": "active", "decay_factor": 1.0,
        "source_memory_count": aggregate["source_memory_count"],
        "source_session_count": aggregate["source_session_count"],
        "first_seen_at": first, "last_seen_at": last,
        "encounter_count": aggregate["encounter_count"],
        "dream_run_id": run_id, "dream_proposal_id": proposal["proposal_id"],
        "source_memory_ids": [str(value) for value in (proposal.get("parents") or [])],
        "rev": int(existing.get("rev") or 0) + 1,
    }
    relation = {"correction": "corrects", "consolidation": "consolidated_from",
                "synthesis": "synthesized_from", "verified_procedure": "procedure_from"}[kind]
    lineage = []
    for parent in proposal.get("parents") or []:
        parent = str(parent)
        meta = {**_meta(_point(snapshot, parent)), **_prov(snapshot, parent)}
        lineage.append({
            "user_id": cfg.user_id, "child_memory_id": target, "parent_memory_id": parent,
            "parent_owner_machine_id": str(meta.get("machine_id") or meta.get("machine") or "unknown"),
            "parent_session_id": str(meta.get("session_id") or "unknown"),
            "parent_event_start": meta.get("event_range_start"), "parent_event_end": meta.get("event_range_end"),
            "relation": relation, "run_id": run_id, "created_at": now,
        })
    artifact = {
        "user_id": cfg.user_id, "memory_id": target, "dream_run_id": run_id,
        "dream_proposal_id": proposal["proposal_id"], "dream_kind": kind, "dream_state": "active",
        "epistemic_status": epistemic, "categories_json": _json(categories),
        "project_id": payload["project_id"], "theme_key": str(proposal.get("theme") or ""),
        "confidence": payload["confidence"], "decay_factor": 1.0,
        "source_memory_count": payload["source_memory_count"],
        "source_session_count": payload["source_session_count"],
        "first_seen_at": first, "last_seen_at": last, "encounter_count": payload["encounter_count"],
        "how_verified_json": _json(proposal.get("how_verified") or {}), "traps_json": _json(proposal.get("traps") or []),
        "stale": 0, "text_hash": payload["hash"], "char_count": len(text), "dream_model": "dream",
        "created_at": payload["created_at"], "updated_at": now,
    }
    operation = {
        "op_type": "QDRANT_INSERT", "target_memory_id": target, "insert_payload": payload,
        "expected_token": snapshot.tokens.get(target) or {},
        "expected_tokens": _tokens_for(snapshot, [target, *(proposal.get("parents") or [])]),
        "parents": list(proposal.get("parents") or []),
        "ledger_after": {
            "dream_artifacts": artifact,
            "dream_lineage": lineage,
            "memory_state": {
                "kind": "dream",
                "archived": 0,
                "dream_state": "active",
                "epistemic_status": epistemic,
                "confidence": payload["confidence"],
                "decay_factor": 1.0,
                "first_seen_at": first,
                "last_seen_at": last,
                "encounter_count": payload["encounter_count"],
                "categories_json": _json(categories),
                "last_dreamed_hash": payload["hash"],
                "last_dream_run_id": run_id,
            },
        },
    }
    if proposal.get("update_artifact_id"):
        operation["update_artifact_id"] = str(proposal["update_artifact_id"])
    return operation


class _Runner:
    def __init__(self, cfg, snapshot, run_id: str, *, no_llm: bool, stages: set[str] | None,
                 started: float, llm_factory: Callable | None, memory_factory: Callable | None,
                 log: Callable | None):
        self.cfg, self.snapshot, self.run_id = cfg, snapshot, run_id
        self.no_llm, self.stages, self.started = no_llm, stages, started
        self.llm_factory, self.memory_factory, self.log = llm_factory, memory_factory, log or (lambda *a, **k: None)
        self.budget = llm.TokenBudget(cfg)
        self.clients: dict[str, Any] = {}
        self.disabled_tiers: set[str] = set()
        self.temperature_logged: set[str] = set()
        self.consecutive_failures: dict[str, int] = {}
        self.proposals: list[dict] = []
        self.slices: dict[str, dict] = {}
        self.memos: list[dict] = []
        self.errors: list[dict] = []
        self.llm_calls = 0
        self.partial = False
        self.wiki_pages: list[dict] = []
        self.ambiguous: set[str] = set()
        self.counter = 0
        self.stage_calls: dict[str, int] = {}
        self.prompt_calls: dict[str, int] = {}
        self.memo_cache_hits = 0
        self.output_cap_streak: dict[str, int] = {}
        self.cluster_order: list[str] = []
        self.cluster_incomplete: dict[str, str] = {}

    def begin_cluster_tracking(self) -> None:
        self.cluster_order = []
        for cluster in self.snapshot.clusters:
            key = self.snapshot.cluster_keys.get(tuple(cluster))
            if not key:
                members = [_point(self.snapshot, value) for value in cluster]
                key = _cluster_key(self, members)
                self.snapshot.cluster_keys[tuple(cluster)] = key
            if key and key not in self.cluster_order:
                self.cluster_order.append(key)

    def mark_cluster_incomplete(self, cluster_key: str | None, reason: str) -> None:
        if not cluster_key:
            return
        self.partial = True
        if cluster_key in self.cluster_incomplete:
            return
        self.cluster_incomplete[cluster_key] = str(reason)[:80]
        self.log(
            "cluster_incomplete", cluster_key=cluster_key,
            reason=self.cluster_incomplete[cluster_key],
        )

    def cluster_progress(self) -> dict:
        return {
            "complete": [
                key for key in self.cluster_order if key not in self.cluster_incomplete
            ],
            "incomplete": {
                key: self.cluster_incomplete[key]
                for key in self.cluster_order if key in self.cluster_incomplete
            },
        }

    def telemetry(self) -> dict:
        return {
            "used": dict(self.budget.used),
            "tier_used": {tier: dict(values) for tier, values in self.budget.tier_used.items()},
            "stage_used": dict(self.budget.stage_used),
            "prompt_used": dict(self.budget.prompt_used),
            "stage_calls": dict(self.stage_calls),
            "prompt_calls": dict(self.prompt_calls),
            "retries": int(self.budget.retries),
            "output_cap_violations": int(self.budget.output_cap_violations),
            "memo_cache_hits": int(self.memo_cache_hits),
        }

    def enabled(self, stage: str) -> bool:
        if self.stages is None:
            return True
        if stage == "2A":
            return bool({"2", "2A", "2B", "2C"} & self.stages)
        if stage == "2B":
            return bool({"2", "2B", "2C"} & self.stages)
        if stage == "2C":
            return bool({"2", "2C"} & self.stages)
        return stage in self.stages

    def add(self, action: str, *, stage: str, target: str = "", parents: list[str] | None = None,
            fields: dict | None = None, text: str = "", cluster_key: str = "",
            slice_info: dict | None = None, operations: list[dict] | None = None, **extra) -> dict:
        self.counter += 1
        proposal_id = _proposal_id(self.run_id, cluster_key, stage, self.counter)
        proposal = {
            "proposal_id": proposal_id, "run_id": self.run_id, "stage": stage,
            "action_type": action, "target_memory_id": target,
            "parents": list(parents or []), "fields": dict(fields or {}), "text": text,
            "cluster_key": cluster_key, "confidence": float(extra.pop("confidence", 0.5)),
            "operations": operations or [], **extra,
        }
        if action in ("CORRECTION", "CONSOLIDATION", "SYNTHESIS", "PROCEDURE", "INSERT") and not target:
            proposal["target_memory_id"] = _artifact_id(proposal_id)
        if slice_info is not None:
            self.slices[proposal_id] = slice_info
        self.proposals.append(proposal)
        return proposal

    def call(self, tier: str, model, records: list[dict], stage: str, unit: str, *,
             prompt_key: str, cluster_key: str | None = None):
        if self.no_llm or not self.enabled(stage) or not records:
            return None
        if tier in self.disabled_tiers:
            self.mark_cluster_incomplete(cluster_key, "tier-disabled")
            return None
        if time.monotonic() - self.started >= float((getattr(self.cfg, "dream", {}) or {}).get("max_wall_seconds", 10800)):
            self.partial = True
            self.mark_cluster_incomplete(cluster_key, "wall-time")
            return None

        def error_entry(error: str) -> dict:
            entry = {"stage": stage, "unit": unit, "error": error}
            if cluster_key:
                entry["cluster_key"] = cluster_key
            return entry

        def error_log(event: str, **fields) -> None:
            if cluster_key:
                fields["cluster_key"] = cluster_key
            self.log(event, **fields)

        reservation = None
        cap = int((getattr(self.cfg, "dream", {}) or {}).get("stage_output_tokens", {}).get(prompt_key, 0) or 0)
        estimated_input = 0
        try:
            system = prompts.system_prompt(prompt_key)
            user = prompts.build_user_message(
                records, str((getattr(self.cfg, "dream", {}) or {}).get("instructions") or ""),
            )
            prompt_chars = len(system) + len(user)
            estimated_input = llm.estimate_input_tokens(prompt_chars, prompt_key)
            if self.budget.exhausted or not self.budget.allow(
                prompt_chars, stage=stage, prompt_key=prompt_key, max_output_tokens=cap or None,
            ):
                self.partial = True
                self.errors.append(error_entry("token-budget"))
                error_log("token-budget", stage=stage, tier=tier, unit=unit)
                self.mark_cluster_incomplete(cluster_key, "token-budget")
                return None
            if tier not in self.clients:
                self.clients[tier] = self.llm_factory(tier) if self.llm_factory else llm.StructuredLLM(self.cfg, tier, self.budget)
            client = self.clients[tier]
            if isinstance(client, llm.StructuredLLM):
                rung = client.current_rung
                if client.endpoint.structured_mode != "auto":
                    rung = client.endpoint.structured_mode
                prompt_chars = llm._message_chars(llm._initial_messages(
                    model, system, user, client.endpoint, rung,
                ))
                estimated_input = llm.estimate_input_tokens(prompt_chars, prompt_key)
            if not self.budget.allow(
                prompt_chars, stage=stage, prompt_key=prompt_key, max_output_tokens=cap or None,
            ):
                self.partial = True
                self.errors.append(error_entry("token-budget"))
                error_log("token-budget", stage=stage, tier=tier, unit=unit)
                self.mark_cluster_incomplete(cluster_key, "token-budget")
                return None
            reservation = self.budget.reserve(
                tier, input_chars=prompt_chars, stage=stage, prompt_key=prompt_key,
            )
            if not self.budget.allow(
                prompt_chars, stage=stage, prompt_key=prompt_key,
                reservation=reservation, max_output_tokens=cap or None,
            ):
                self.budget.release(reservation, success=False)
                self.partial = True
                self.errors.append(error_entry("token-budget"))
                error_log("token-budget", stage=stage, tier=tier, unit=unit)
                self.mark_cluster_incomplete(cluster_key, "token-budget")
                return None
            parsed, raw = client.call(
                model, system=system, user=user, max_output_tokens=cap or None,
                stage=stage, prompt_key=prompt_key, reservation=reservation,
            )
            self.llm_calls += 1
            self.stage_calls[stage] = self.stage_calls.get(stage, 0) + 1
            self.prompt_calls[prompt_key] = self.prompt_calls.get(prompt_key, 0) + 1
            self.consecutive_failures[tier] = 0
            self._note_client(tier)
            input_tokens = int(getattr(client, "last_input_tokens", None) or estimated_input)
            output_tokens = int(getattr(client, "last_output_tokens", None) or 0)
            self.log(
                "llm_usage", stage=stage, prompt_key=prompt_key, tier=tier, unit=unit,
                input_tokens=input_tokens, output_tokens=output_tokens,
                requested_cap=cap or None, estimated_input_tokens=estimated_input,
            )
            if cap and output_tokens > cap + max(100, int(cap * 0.25)):
                self.budget.output_cap_violations += 1
                self.output_cap_streak[tier] = self.output_cap_streak.get(tier, 0) + 1
                self.log(
                    "llm_output_over_cap", stage=stage, prompt_key=prompt_key,
                    requested_cap=cap, actual_output_tokens=output_tokens,
                )
                if self.output_cap_streak[tier] >= 3:
                    self._disable_tier(tier, stage, reason="output-cap")
                    self.partial = True
            else:
                self.output_cap_streak[tier] = 0
            if reservation in self.budget.reserved:
                self.budget.release(
                    reservation,
                    input_tokens=getattr(client, "last_input_tokens", None),
                    output_tokens=output_tokens,
                )
            return parsed, raw
        except Exception as exc:
            if reservation is not None and reservation in self.budget.reserved:
                self.budget.release(reservation, success=False)
            self._note_client(tier)
            client = self.clients.get(tier)
            self.partial = True
            if (
                isinstance(exc, llm.StructuredOutputError)
                and str(exc) == "Dream token budget exhausted"
            ):
                self.errors.append(error_entry("token-budget"))
                error_log("token-budget", stage=stage, tier=tier, unit=unit)
                self.mark_cluster_incomplete(cluster_key, "token-budget")
                return None
            self.log(
                "llm_usage", stage=stage, prompt_key=prompt_key, tier=tier, unit=unit,
                input_tokens=int(getattr(client, "last_input_tokens", None) or estimated_input),
                output_tokens=int(getattr(client, "last_output_tokens", None) or 0),
                requested_cap=cap or None, estimated_input_tokens=estimated_input,
            )
            reason = getattr(exc, "reason", None)
            message = llm._diagnostic(exc)
            self.errors.append(error_entry(message))
            error_log("llm_error", stage=stage, tier=tier, unit=unit, error=message)
            if reason in ("llm-auth", "llm-unreachable", "llm-unavailable", "llm-timeout"):
                cluster_reason = reason
            elif isinstance(exc, llm.StructuredOutputError):
                cluster_reason = "structured-output"
            else:
                cluster_reason = "llm-error"
            self.mark_cluster_incomplete(cluster_key, cluster_reason)
            if reason in ("llm-auth", "llm-unreachable"):
                self._disable_tier(tier, stage)
            elif reason in ("llm-unavailable", "llm-timeout"):
                self.consecutive_failures[tier] = self.consecutive_failures.get(tier, 0) + 1
                if self.consecutive_failures[tier] >= 3:
                    self._disable_tier(tier, stage)
            return None

    def _note_client(self, tier: str) -> None:
        client = self.clients.get(tier)
        if getattr(client, "temperature_dropped", False) and tier not in self.temperature_logged:
            self.temperature_logged.add(tier)
            self.log("llm_temperature_dropped", tier=tier)

    def _disable_tier(self, tier: str, stage: str, reason: str = "") -> None:
        if tier in self.disabled_tiers:
            return
        self.disabled_tiers.add(tier)
        self.log("llm_tier_disabled", stage=stage, tier=tier, reason=reason)

    def memory(self):
        if self.memory_factory:
            return self.memory_factory()
        from mem0_adapter import llm_provider
        return llm_provider.memory(self.cfg)


def _slice(run: _Runner, memory_id: str) -> dict:
    row = _prov(run.snapshot, memory_id)
    if not row:
        return {"text": "", "truncated_tool_lines": set(), "reason": "no-provenance"}
    result = transcripts.slice_for_memory(
        run.cfg, row, run_tmp=Path(run.cfg.shared_dir) / "dream" / "tmp" / run.run_id,
        tail_chars=int((getattr(run.cfg, "dream", {}) or {}).get("slice_tail_chars", 3000)),
        cited_turn_ids=_meta(_point(run.snapshot, memory_id)).get("cited_turn_ids") or [],
    )
    if isinstance(result, transcripts.Unverifiable):
        return {"text": "", "truncated_tool_lines": set(), "reason": result.reason}
    return {"text": result.text, "truncated_tool_lines": result.truncated_tool_lines,
            "claim_window": result.claim_window, "tail": result.tail}


def _recall_verification(run: _Runner) -> None:
    if not run.enabled("2A"):
        return
    verified: dict[str, list[dict]] = {}
    evidence: dict[str, list[dict]] = {}
    verified_pairs: set[tuple[str, str, str]] = set()
    recall_limit = int((getattr(run.cfg, "dream", {}) or {}).get(
        "max_recall_verifications_per_run", 20,
    ))
    recall_calls = 0
    retrievals = sorted(
        run.snapshot.recall_queue,
        key=lambda item: _parse_time(item.get("injected_at")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    for retrieval in retrievals:
        memory_id = str(retrieval.get("memory_id") or "")
        session_id = str(retrieval.get("session_id") or "")
        point = _point(run.snapshot, memory_id)
        if not memory_id or not session_id or not _active(point) or _asserted(point):
            continue
        session = next(
            (
                row for row in run.snapshot.sessions
                if str(row.get("session_id")) == session_id
                and str(row.get("data_dir") or run.cfg.data_dir) == str(retrieval.get("data_dir") or run.cfg.data_dir)
            ),
            {},
        )
        injected = _parse_time(retrieval.get("injected_at"))
        started_value = (
            session.get("session_start") or _prov(run.snapshot, memory_id).get("session_start")
            or _meta(point).get("session_start")
            or (run.snapshot.states.get(memory_id) or {}).get("origin_session_start")
        )
        started = _parse_time(started_value)
        if injected is None or started is None or started > injected:
            continue
        machine_id = str(
            session.get("machine_id") or _prov(run.snapshot, memory_id).get("machine_id")
            or run.cfg.machine_id
        )
        pair = (memory_id, machine_id, session_id)
        if pair in verified_pairs:
            continue
        if any(
            str(row.get("memory_id")) == memory_id
            and str(row.get("machine_id") or run.cfg.machine_id) == machine_id
            and str(row.get("session_id")) == session_id
            and encounters.counted(row)
            for row in run.snapshot.encounters
        ):
            continue
        context = transcripts.after_injection(
            run.cfg, session, str(retrieval.get("injected_at") or ""),
            max_chars=int((getattr(run.cfg, "dream", {}) or {}).get("slice_tail_chars", 3000)),
        )
        memory_entities = entities.extract(_text(point))
        context_entities = entities.extract(" ".join(item.get("content", "") for item in context or []))
        if context is not None and not memory_entities & context_entities:
            run.add(
                "RECALL_IGNORED", stage="2A", target=memory_id,
                fields={}, operations=[], session_id=session_id,
                injected_at=retrieval.get("injected_at"), reason="no-technical-entities",
            )
            continue
        if not run.enabled("2B"):
            continue
        if run.no_llm:
            continue
        if recall_calls >= recall_limit:
            continue
        recall_calls += 1
        result = run.call("fast", models.RecallVerdict, [{
            **_record(point, snapshot=run.snapshot), "session_id": session_id,
            "injected_at": retrieval.get("injected_at"),
            "post_injection_messages": context or [],
            "context_unavailable": context is None,
        }        ], "2B", f"{memory_id}:{session_id}", prompt_key="2B.recall")
        if result is None:
            continue
        parsed, raw = result
        quote = str(parsed.evidence_quote or "").strip()
        context_text = "\n".join(item.get("content", "") for item in context or [])
        if (
            not parsed.applied or not quote or context is None
            or str(parsed.memory_id) != memory_id or str(parsed.session_id) != session_id
            or validator._normalized(quote) not in validator._normalized(context_text)
        ):
            continue
        encounter = {
            "memory_id": memory_id,
            "machine_id": machine_id,
            "session_id": session_id,
            "seen_at": str(started_value),
            "source": "recall_verified", "counted": True,
        }
        verified_pairs.add(pair)
        verified.setdefault(memory_id, []).append(encounter)
        evidence.setdefault(memory_id, []).append({
            "session_id": session_id, "quote": quote, "raw": raw,
            "confidence": parsed.confidence, "context_text": context_text,
        })

    all_verified = [item for values in verified.values() for item in values]
    for memory_id, memory_encounters in verified.items():
        point = _point(run.snapshot, memory_id)
        aggregate = encounters.atomic_aggregate(
            point, provenance=_prov(run.snapshot, memory_id),
            state=run.snapshot.states.get(memory_id),
            encounters=[*run.snapshot.encounters, *all_verified],
        )
        fields = {key: value for key, value in aggregate.items() if value is not None}
        first = evidence[memory_id][0]
        run.add(
            "LEDGER_ONLY", stage="2B", target=memory_id, fields=fields,
            operations=[_patch(
                memory_id, fields, run.snapshot, {},
                ledger_after={"encounters": memory_encounters},
            )],
            llm_output=first["raw"], confidence=first["confidence"],
            evidence_quote=first["quote"], evidence_required=True,
            recall_verifications=[
                {"session_id": item["session_id"], "evidence_quote": item["quote"]}
                for item in evidence[memory_id]
            ],
            slice_info={"text": first["context_text"], "truncated_tool_lines": set()},
        )


def _refresh_stale(run: _Runner) -> None:
    if not run.enabled("5"):
        return
    for memory_id in run.snapshot.refresh_queue:
        artifact = run.snapshot.artifacts.get(memory_id) or {}
        point = _point(run.snapshot, memory_id)
        if not artifact or _payload(point).get("archived"):
            continue
        parent_ids = [
            str(row.get("parent_memory_id")) for row in run.snapshot.lineage
            if str(row.get("child_memory_id")) == memory_id
            and _active(_point(run.snapshot, row.get("parent_memory_id")))
        ]
        parents = [_point(run.snapshot, value) for value in parent_ids]
        if not reflector.synthesis_eligible(parents, run.cfg, provenance=run.snapshot.provenance):
            fields = {"archived": True, "dream_state": "superseded"}
            artifact_after = {
                **artifact, "dream_state": "superseded", "stale": 0,
                "updated_at": _now(),
            }
            run.add("ARCHIVE", stage="5", target=memory_id, fields=fields,
                    operations=[_patch(
                        memory_id, fields, run.snapshot, {},
                        ledger_after={"dream_artifacts": artifact_after},
                    )])
            continue
        result = run.call("smart", models.SynthesisProposal,
                          [_record(point, snapshot=run.snapshot) for point in parents], "5", memory_id,
                          prompt_key="5.refresh")
        if result is None:
            continue
        parsed, raw = result
        if not parsed.supporting_ids or any(value not in parent_ids for value in parsed.supporting_ids):
            continue
        proposal = run.add("SYNTHESIS", stage="5", target=memory_id, parents=parsed.supporting_ids,
                           text=parsed.text, categories=[parsed.domain_category], tags=parsed.tags,
                           confidence=min(0.95, parsed.confidence), llm_output=raw,
                           dream_kind="synthesis", update_artifact_id=memory_id)
        proposal["operations"] = [_insert(proposal, run.snapshot, run.cfg, run.run_id, kind="synthesis",
                                           text=parsed.text, categories=[parsed.domain_category],
                                           tags=parsed.tags, confidence=parsed.confidence)]


def _verification(run: _Runner) -> None:
    if not run.enabled("2B"):
        return
    for memory_id in run.snapshot.verification_queue:
        point = _point(run.snapshot, memory_id)
        if point.get("classification") != "atomic":
            continue
        slice_info = _slice(run, memory_id)
        if _asserted(point):
            run.add("VERIFY", stage="2B", target=memory_id, fields={"epistemic_status": "user_asserted"},
                    operations=[_patch(memory_id, {"epistemic_status": "user_asserted"}, run.snapshot, {})], slice_info=slice_info)
            continue
        if not slice_info.get("text"):
            fields = {"epistemic_status": "unverifiable"}
            run.add("LEDGER_ONLY", stage="2B", target=memory_id, fields=fields,
                    operations=[_patch(memory_id, fields, run.snapshot, {})],
                    unverifiable_reason=slice_info.get("reason") or "window", slice_info=slice_info)
            continue
        result = run.call("fast", models.TranscriptVerdict, [
            _record(point, slice_info["text"], run.snapshot)
        ], "2B", memory_id, prompt_key="2B.transcript")
        if result is None:
            continue
        parsed, raw = result
        if str(parsed.memory_id) != memory_id:
            continue
        base = {
            "evidence_quote": parsed.evidence_quote or "",
            "evidence_required": parsed.verdict != "UNVERIFIABLE",
            "llm_output": raw, "confidence": parsed.confidence,
        }
        if parsed.verdict == "VERIFIED":
            fields = {"epistemic_status": "transcript_verified"}
            run.add("VERIFY", stage="2B", target=memory_id, fields=fields, operations=[_patch(memory_id, fields, run.snapshot, {})], slice_info=slice_info, **base)
        elif parsed.verdict == "UNVERIFIABLE":
            fields = {"epistemic_status": "unverifiable"}
            run.add("LEDGER_ONLY", stage="2B", target=memory_id, fields=fields,
                    operations=[_patch(memory_id, fields, run.snapshot, {})], slice_info=slice_info, **base)
        elif parsed.verdict == "CONTRADICTED_NO_FIX":
            fields = {"archived": True, "dream_state": "quarantined", "epistemic_status": "quarantined"}
            run.add("QUARANTINE", stage="2B", target=memory_id, fields=fields, operations=[_patch(memory_id, fields, run.snapshot, {})], slice_info=slice_info, **base)
        elif parsed.verdict == "CONTRADICTED_CORRECTABLE":
            if not parsed.corrected_text:
                continue
            correction = run.add("CORRECTION", stage="2B", parents=[memory_id], text=parsed.corrected_text,
                                 dream_kind="correction", slice_info=slice_info, **base)
            correction["atomic_group"] = correction["proposal_id"]
            correction["operations"] = [_insert(correction, run.snapshot, run.cfg, run.run_id, kind="correction",
                                                text=parsed.corrected_text, categories=["problems_and_fixes"], tags=[], confidence=parsed.confidence)]
            fields = {"archived": True, "dream_state": "superseded", "superseded_by": correction["target_memory_id"]}
            run.add("SUPERSEDE", stage="2B", target=memory_id, parents=[memory_id], fields=fields,
                    operations=[_patch(
                        memory_id, fields, run.snapshot, {}, parents=[memory_id],
                        ledger_after={"edges": [{
                            "src_memory_id": correction["target_memory_id"], "relation": "corrects",
                            "dst_memory_id": memory_id,
                        }]},
                    )],
                    atomic_group=correction["proposal_id"], slice_info=slice_info)


_DEICTIC_RE = re.compile(r"^(?:it|this|that|the issue|yesterday|today)\b", re.I)
_SNAPSHOT_RE = re.compile(
    r"has\s+\d+\s+lines|contains\s+the\s+files|directory\s+lists|current\s+branch\s+is",
    re.I,
)
_RATIONALE_RE = re.compile(r"because|must|workaround|root cause|decided", re.I)


def _screen_deterministic(run: _Runner) -> None:
    for memory_id, point in run.snapshot.points.items():
        if not _managed_atomic(point) or _asserted(point):
            continue
        text = _text(point)
        ambiguous = len(text) < 25 or (_DEICTIC_RE.match(text) and not entities.extract(text))
        if ambiguous:
            run.ambiguous.add(memory_id)
        if not run.enabled("2A"):
            continue
        if ambiguous:
            run.add("AMBIGUOUS", stage="2A", target=memory_id, fields={}, operations=[],
                    reason="ambiguous-text")
            continue
        if _SNAPSHOT_RE.search(text) and not _RATIONALE_RE.search(text):
            run.add("LEDGER_ONLY", stage="2A", target=memory_id,
                    fields={"derivability": "git_derivable"},
                    operations=[_patch(memory_id, {"derivability": "git_derivable"}, run.snapshot, {})])


def _duplicates(run: _Runner) -> set[str]:
    if not run.enabled("2A"):
        return set()
    handled: set[str] = set()
    for cluster in run.snapshot.clusters:
        members = [_point(run.snapshot, value) for value in cluster]
        key = run.snapshot.cluster_keys.get(tuple(cluster), "")
        for index, left in enumerate(members):
            for right in members[index + 1:]:
                left_id, right_id = _id(left), _id(right)
                if (
                    left_id in handled or right_id in handled or left_id in run.ambiguous
                    or right_id in run.ambiguous or not _active(left) or not _active(right)
                    or _asserted(left) or _asserted(right)
                ):
                    continue
                if entities.conflicts(_text(left), _text(right)):
                    continue
                same_hash = bool(_payload(left).get("hash")) and _payload(left).get("hash") == _payload(right).get("hash")
                cosine = collector._cosine(
                    collector._exact_vector(run.snapshot.vectors, run.snapshot.exact_vectors, left_id),
                    collector._exact_vector(run.snapshot.vectors, run.snapshot.exact_vectors, right_id),
                )
                near = cosine >= 0.95 and not entities.conflicts(_text(left), _text(right)) and not entities.new_entities(_text(left), _text(right)) and not entities.new_entities(_text(right), _text(left))
                if not same_hash and not near:
                    continue
                older, newer = (left, right) if str(_prov(run.snapshot, left_id).get("created_at") or "") <= str(_prov(run.snapshot, right_id).get("created_at") or "") else (right, left)
                older_id, newer_id = _id(older), _id(newer)
                fields = {"archived": True, "dream_state": "deduped", "superseded_by": older_id}
                run.add("DEDUPE", stage="2A", target=newer_id, parents=[older_id], fields=fields, cluster_key=key,
                        operations=[_patch(newer_id, fields, run.snapshot, {}, parents=[older_id], ledger_after={"encounters": [{
                            "memory_id": older_id, "session_id": _session(newer, run.snapshot), "seen_at": _now(), "source": "dream_merge", "counted": True,
                        }]})])
                handled.update((left_id, right_id))
    return handled


def _cluster_key(run: _Runner, members: list[dict]) -> str:
    descriptors = []
    for point in members:
        memory_id = _id(point)
        descriptor_point = point if memory_id not in run.snapshot.points else None
        descriptors.append(collector.cluster_member_descriptor(
            run.snapshot, memory_id, point=descriptor_point,
        ))
    fast_model = str((run.cfg.llm or {}).get("model") or "")
    smart_model = str((getattr(run.cfg, "llm_smart", {}) or {}).get("model") or fast_model)
    return collector.cluster_key(
        run.cfg, pipeline_version=DREAM_PIPELINE_VERSION, prompt_version=prompts.PROMPT_VERSION,
        fast_model=fast_model, smart_model=smart_model, members=descriptors,
    )


def _triage(run: _Runner, handled: set[str]) -> set[tuple[str, ...]] | None:
    if not run.enabled("2B"):
        return None
    consolidation_clusters: set[tuple[str, ...]] = set()
    for cluster in run.snapshot.clusters:
        members = [
            _point(run.snapshot, value) for value in cluster
            if value not in handled
        ]
        members = [
            point for point in members
            if _active(point) and not _asserted(point) and _id(point) not in run.ambiguous
        ]
        if len(members) < 2:
            continue
        member_ids = {_id(point) for point in members}
        tight = float((getattr(run.cfg, "dream", {}) or {}).get("tight_cosine_threshold", 0.88))
        escalated = any(
            collector._cosine(
                collector._exact_vector(run.snapshot.vectors, run.snapshot.exact_vectors, _id(left)),
                collector._exact_vector(run.snapshot.vectors, run.snapshot.exact_vectors, _id(right)),
            ) >= tight
            and entities.conflicts(_text(left), _text(right))
            for index, left in enumerate(members) for right in members[index + 1:]
        )
        near = any(
            tight <= collector._cosine(
                collector._exact_vector(run.snapshot.vectors, run.snapshot.exact_vectors, _id(left)),
                collector._exact_vector(run.snapshot.vectors, run.snapshot.exact_vectors, _id(right)),
            ) < 0.95
            for index, left in enumerate(members) for right in members[index + 1:]
        )
        if not escalated and not near:
            continue
        key = run.snapshot.cluster_keys.get(tuple(cluster)) or _cluster_key(run, members)
        result = run.call("fast", models.ClusterTriage, [
            _record(point, _slice(run, _id(point)).get("text", ""), run.snapshot)
            for point in members
        ], "2B", key, prompt_key="2B.triage", cluster_key=key)
        if result is None:
            continue
        parsed, raw = result
        findings = list(parsed.findings)
        reasked: set[int] = set()
        suppressed: set[int] = set()
        for index, finding in enumerate(findings):
            if finding.type not in ("CONTRADICTION_ERROR", "TEMPORAL_SUPERSESSION") or finding.confidence >= 0.85:
                continue
            if not run.enabled("2C"):
                continue
            ids = [str(value) for value in finding.member_ids]
            if len(ids) != 2 or len(set(ids)) != 2 or any(value not in member_ids for value in ids):
                suppressed.add(index)
                continue
            slices = [_slice(run, memory_id) for memory_id in ids]
            if any(not item.get("text") for item in slices):
                suppressed.add(index)
                continue
            smart = run.call("smart", models.ClusterTriage, [
                {
                    **_record(_point(run.snapshot, memory_id), item.get("text", ""), run.snapshot),
                    "fast_finding": finding.model_dump(),
                }
                for memory_id, item in zip(ids, slices)
            ], "2C", f"{key}:{index}", prompt_key="2C.reask", cluster_key=key)
            if smart is None:
                suppressed.add(index)
                continue
            replacement, smart_raw = smart
            matching = [
                item for item in replacement.findings
                if set(str(value) for value in item.member_ids) == set(ids)
            ]
            if len(matching) != 1:
                suppressed.add(index)
                continue
            findings[index] = matching[0]
            reasked.add(index)
            suppressed.discard(index)
            raw = (
                {**raw, "smart_reask": smart_raw} if isinstance(raw, dict)
                else {"fast": raw, "smart": smart_raw}
            )
        for index, finding in enumerate(findings):
            if index in suppressed:
                continue
            ids = [str(value) for value in finding.member_ids]
            if not ids or len(set(ids)) != len(ids) or any(value not in member_ids for value in ids):
                continue
            if finding.type in ("SEMANTIC_DUP", "FRAGMENTS"):
                consolidation_clusters.add(tuple(cluster))
            stage = "2C" if index in reasked else "2B"
            if finding.type == "TEMPORAL_SUPERSESSION":
                older_id, newer_id = str(finding.older_id or ""), str(finding.newer_id or "")
                if older_id not in ids or newer_id not in ids or older_id == newer_id:
                    continue
                older = _point(run.snapshot, older_id)
                newer = _point(run.snapshot, newer_id)
                if not _active(older) or not _active(newer) or _asserted(older) or _asserted(newer):
                    continue
                older_start = _parse_time(_session_start(older, run.snapshot))
                newer_start = _parse_time(_session_start(newer, run.snapshot))
                if older_start is None or newer_start is None or newer_start <= older_start:
                    continue
                fields = {
                    "archived": True, "dream_state": "superseded", "superseded_by": newer_id,
                    "valid_until": _session_start(newer, run.snapshot),
                }
                run.add(
                    "SUPERSEDE", stage=stage, target=older_id, parents=[newer_id], fields=fields,
                    operations=[_patch(
                        older_id, fields, run.snapshot, {}, parents=[newer_id],
                        ledger_after={"edges": [{
                            "src_memory_id": newer_id, "relation": "supersedes", "dst_memory_id": older_id,
                        }]},
                    )], cluster_key=key, confidence=finding.confidence, llm_output=raw,
                )
            elif finding.type == "SCOPE_DIFFERENCE":
                if len(ids) != 2 or any(not finding.scope_qualifiers.get(value) for value in ids):
                    continue
                for memory_id in ids:
                    qualifier = finding.scope_qualifiers[memory_id]
                    other = next(value for value in ids if value != memory_id)
                    fields = {"scope_qualifier": qualifier}
                    run.add(
                        "SCOPE", stage=stage, target=memory_id, fields=fields, cluster_key=key,
                        operations=[_patch(
                            memory_id, fields, run.snapshot, {},
                            ledger_after={"edges": [{
                                "src_memory_id": memory_id, "relation": "contradicts",
                                "dst_memory_id": other, "scope_qualifier": qualifier,
                            }]},
                        )], confidence=finding.confidence, llm_output=raw,
                    )
            elif finding.type in ("CONTRADICTION_ERROR", "UNRESOLVED_CONFLICT"):
                if len(ids) < 2:
                    continue
                group = hashlib.sha256((key + ":" + ":".join(sorted(ids))).encode()).hexdigest()[:16]
                for memory_id in ids:
                    fields = {"conflict_group_id": group}
                    run.add(
                        "LEDGER_ONLY", stage=stage, target=memory_id, fields=fields, cluster_key=key,
                        operations=[{
                            "op_type": "LEDGER_ONLY", "target_memory_id": memory_id,
                            "fields": fields, "expected_token": run.snapshot.tokens.get(memory_id) or {},
                            "expected_tokens": _tokens_for(run.snapshot, [memory_id]), "parents": [],
                            "ledger_after": {"memory_state": {
                                "conflict_group_id": group,
                            }},
                        }],
                        confidence=finding.confidence, llm_output=raw,
                    )
    return consolidation_clusters


def _consolidation(
    run: _Runner, handled: set[str] | None = None,
    consolidation_clusters: set[tuple[str, ...]] | None = None,
) -> None:
    if not run.enabled("3") or consolidation_clusters is None:
        return
    handled = handled or set()
    for cluster in run.snapshot.clusters:
        if consolidation_clusters is not None and tuple(cluster) not in consolidation_clusters:
            continue
        members = [
            _point(run.snapshot, value) for value in cluster
            if value not in handled
        ]
        if (not 2 <= len(members) <= 8
                or any(not _active(point) or _asserted(point) or _id(point) in run.ambiguous
                       for point in members)
                or any(
                    entities.conflicts(_text(left), _text(right))
                    for index, left in enumerate(members) for right in members[index + 1:]
                )):
            continue
        key = run.snapshot.cluster_keys.get(tuple(cluster)) or _cluster_key(run, members)
        result = run.call("smart", models.ConsolidationProposal, [
            _record(point, snapshot=run.snapshot) for point in members
        ], "3", key, prompt_key="3.consolidate", cluster_key=key)
        if result is None:
            continue
        parsed, raw = result
        member_ids = {_id(point) for point in members}
        source_ids = [str(value) for value in parsed.source_ids]
        if len(source_ids) < 2 or any(value not in member_ids for value in source_ids):
            continue
        archive_ids = [
            value for value in parsed.archive_ids
            if value in member_ids and value in consolidator.archive_eligible_sources(members)
        ]
        if parsed.outcome == "WINNER":
            winner = parsed.winner_id or source_ids[0]
            if winner not in member_ids:
                continue
            for memory_id in archive_ids:
                if memory_id == winner:
                    continue
                fields = {"archived": True, "dream_state": "deduped", "superseded_by": winner}
                run.add("DEDUPE", stage="3", target=memory_id, parents=[winner], fields=fields, cluster_key=key,
                        operations=[_patch(memory_id, fields, run.snapshot, {}, parents=[winner], ledger_after={"encounters": [{
                            "memory_id": winner, "session_id": _session(_point(run.snapshot, memory_id), run.snapshot), "seen_at": _now(), "source": "dream_merge", "counted": True,
                        }]})])
        elif parsed.outcome == "MERGE" and parsed.text:
            proposal = run.add("CONSOLIDATION", stage="3", parents=source_ids, text=parsed.text,
                               categories=parsed.categories, tags=parsed.tags, confidence=0.8,
                               llm_output=raw, dream_kind="consolidation", cluster_key=key)
            proposal["atomic_group"] = proposal["proposal_id"]
            if archive_ids:
                merge_check = validator.validate_merge(run.cfg, parsed.text, [_point(run.snapshot, value) for value in archive_ids])
                if merge_check["status"] != "VALIDATED":
                    proposal["validation"] = merge_check
            proposal["operations"] = [_insert(proposal, run.snapshot, run.cfg, run.run_id, kind="consolidation",
                                               text=parsed.text, categories=parsed.categories, tags=parsed.tags, confidence=0.8)]
            for memory_id in archive_ids:
                fields = {"archived": True, "dream_state": "consolidated_source", "superseded_by": proposal["target_memory_id"]}
                run.add("ARCHIVE", stage="3", target=memory_id, parents=source_ids, fields=fields, cluster_key=key,
                        atomic_group=proposal["proposal_id"], operations=[_patch(memory_id, fields, run.snapshot, {}, parents=source_ids)])


def _reflection(run: _Runner) -> None:
    if not run.enabled("4"):
        return
    for index, cluster in enumerate(run.snapshot.clusters):
        members = [_point(run.snapshot, value) for value in cluster]
        key = run.snapshot.cluster_keys.get(tuple(cluster)) or _cluster_key(run, members)
        sessions = {_session(point, run.snapshot) for point in members if _session(point, run.snapshot)}
        if (len(members) < 2 or len(sessions) < 2
                or any(not _active(point) or _id(point) in run.ambiguous for point in members)):
            continue
        if key in run.snapshot.memo_cache:
            run.memos.extend(run.snapshot.memo_cache[key])
            run.memo_cache_hits += 1
            continue
        result = run.call("smart", models.ReflectionBatch, [
            _record(point, snapshot=run.snapshot) for point in members
        ], "4", str(index), prompt_key="4.reflect", cluster_key=key)
        if result is None:
            continue
        parsed, raw = result
        for memo in parsed.memos:
            if not memo.supporting_ids or any(value not in {_id(point) for point in members} for value in memo.supporting_ids):
                continue
            item = run.add("MEMO", stage="4", parents=memo.supporting_ids, text=memo.statement, cluster_key=key,
                           memo_kind=memo.kind, theme=memo.theme, project_id=memo.project_id,
                           confidence=memo.confidence, llm_output=raw, fresh=True)
            run.memos.append(item)


def _synthesis(run: _Runner) -> None:
    if not run.enabled("5"):
        return
    existing = [point for point in run.snapshot.points.values()
                if _payload(point).get("origin") == "dream" and _payload(point).get("dream_kind") == "synthesis" and not _payload(point).get("archived")]
    claimed_artifacts: set[str] = set()
    calls = 0
    cap = int((getattr(run.cfg, "dream", {}) or {}).get("max_synthesis_calls_per_run", 10))
    cap_reached = False
    for memo in run.memos:
        if cap_reached:
            break
        if not memo.get("fresh", True) or memo.get("memo_kind") not in ("pattern", "recurring_problem", "preference"):
            continue
        parents = [_point(run.snapshot, value) for value in memo.get("parents") or []]
        if (any(_id(point) in run.ambiguous for point in parents)
                or not reflector.synthesis_eligible(parents, run.cfg, provenance=run.snapshot.provenance)):
            continue
        calls += 1
        result = run.call("smart", models.SynthesisProposal,
                          [_record(point, snapshot=run.snapshot) for point in parents] + [{"memo": memo.get("text")}], "5", memo["proposal_id"],
                          prompt_key="5.synthesis", cluster_key=memo.get("cluster_key"))
        if calls >= cap and not cap_reached:
            cap_reached = True
            run.log("stage_cap_reached", stage="5", count=calls)
        if result is None:
            continue
        parsed, raw = result
        if not parsed.supporting_ids or any(value not in {_id(point) for point in parents} for value in parsed.supporting_ids):
            continue

        matches: list[tuple[float, str]] = []
        try:
            if existing:
                vector = run.memory().embedding_model.embed(parsed.text, "add")
                for point in existing:
                    cosine = collector._cosine(
                        vector,
                        collector._exact_vector(run.snapshot.vectors, run.snapshot.exact_vectors, _id(point)),
                    )
                    if cosine >= 0.85:
                        matches.append((cosine, _id(point)))
                matches.sort(key=lambda item: (-item[0], item[1]))
        except Exception as exc:
            cluster_key = memo.get("cluster_key") or ""
            proposal = run.add("SYNTHESIS", stage="5", parents=parsed.supporting_ids, text=parsed.text,
                               categories=[parsed.domain_category], tags=parsed.tags,
                               confidence=min(0.95, parsed.confidence), llm_output=raw, dream_kind="synthesis",
                               cluster_key=cluster_key)
            run.partial = True
            run.mark_cluster_incomplete(cluster_key, "embedding-error")
            error = {
                "stage": "5", "unit": proposal["proposal_id"],
                "error": llm._diagnostic(exc),
            }
            if cluster_key:
                error["cluster_key"] = cluster_key
            run.errors.append(error)
            proposal["operations"] = [_insert(proposal, run.snapshot, run.cfg, run.run_id, kind="synthesis",
                                               text=parsed.text, categories=[parsed.domain_category], tags=parsed.tags, confidence=parsed.confidence)]
            continue

        chosen = next((artifact_id for _cosine, artifact_id in matches
                       if artifact_id not in claimed_artifacts), None)
        if matches and chosen is None:
            run.log("synthesis-target-claimed", stage="5", unit=memo["proposal_id"], target=matches[0][1])
            continue

        proposal = run.add("SYNTHESIS", stage="5", parents=parsed.supporting_ids, text=parsed.text,
                           categories=[parsed.domain_category], tags=parsed.tags,
                           confidence=min(0.95, parsed.confidence), llm_output=raw, dream_kind="synthesis",
                           cluster_key=memo.get("cluster_key") or "")
        if chosen is not None:
            proposal["update_artifact_id"] = chosen
            proposal["target_memory_id"] = chosen
            claimed_artifacts.add(chosen)
        proposal["operations"] = [_insert(proposal, run.snapshot, run.cfg, run.run_id, kind="synthesis",
                                           text=parsed.text, categories=[parsed.domain_category], tags=parsed.tags, confidence=parsed.confidence)]


def _procedures(run: _Runner) -> None:
    if not run.enabled("6"):
        return
    calls = 0
    cap = int((getattr(run.cfg, "dream", {}) or {}).get("max_procedure_calls_per_run", 10))
    cap_reached = False
    for memo in run.memos:
        if cap_reached:
            break
        if not memo.get("fresh", True) or memo.get("memo_kind") not in ("trap", "recurring_problem"):
            continue
        parents = [_point(run.snapshot, value) for value in memo.get("parents") or []]
        if not parents:
            continue
        slices = [_slice(run, _id(point)) for point in parents[:3]]
        calls += 1
        result = run.call("smart", models.ProcedureProposal,
                          [_record(point, info.get("text", ""), run.snapshot) for point, info in zip(parents[:3], slices)], "6", memo["proposal_id"],
                          prompt_key="6.procedure", cluster_key=memo.get("cluster_key"))
        if calls >= cap and not cap_reached:
            cap_reached = True
            run.log("stage_cap_reached", stage="6", count=calls)
        if result is None:
            continue
        parsed, raw = result
        if not parsed.supporting_ids or any(value not in {_id(point) for point in parents} for value in parsed.supporting_ids):
            continue
        text = reflector.procedure_artifact(run.cfg, parsed.model_dump()) or ""
        verified = parsed.how_verified
        proposal = run.add("PROCEDURE", stage="6", parents=parsed.supporting_ids, text=text,
                           categories=["synthesized_knowledge", parsed.domain_category], tags=parsed.tags,
                           confidence=parsed.confidence, how_verified=verified.model_dump(),
                           traps=[item.model_dump() for item in parsed.traps], llm_output=raw, dream_kind="verified_procedure",
                           cluster_key=memo.get("cluster_key") or "")
        valid = False
        if verified.kind == "user_asserted":
            parent = _point(run.snapshot, verified.memory_id)
            valid = (
                str(verified.memory_id) in {str(value) for value in proposal.get("parents") or []}
                and _meta(parent).get("memory_source") == "memory_add"
                and _meta(parent).get("verbatim") is True
            )
        else:
            matching = [
                info for point, info in zip(parents, slices)
                if _id(point) == str(verified.memory_id)
                and _session(point, run.snapshot) == str(verified.session_id or "")
            ]
            quote = verified.evidence_quote or ""
            valid = bool(
                matching and quote and validator.SUCCESS_RE.search(quote)
                and not validator.FAILURE_RE.search(quote)
                and validator._normalized(quote) in validator._normalized(matching[0].get("text") or "")
            )
            if matching:
                proposal["evidence_quote"] = quote
                run.slices[proposal["proposal_id"]] = matching[0]
        if not valid:
            proposal["validation"] = {"status": "REJECTED", "reject_rule": 3, "reject_reason": "unverified-procedure"}
        else:
            proposal["operations"] = [_insert(proposal, run.snapshot, run.cfg, run.run_id, kind="verified_procedure",
                                               text=text, categories=["synthesized_knowledge", parsed.domain_category], tags=parsed.tags, confidence=parsed.confidence)]


def _categories(run: _Runner) -> None:
    if not run.enabled("7A"):
        return
    candidates = [
        point for point in run.snapshot.points.values()
        if _managed_atomic(point) and not _meta(point).get("categories")
    ]
    for start in range(0, min(100, len(candidates)), 20):
        batch = candidates[start:start + 20]
        result = run.call("fast", models.CategoryBatch, [
            _record(point, snapshot=run.snapshot) for point in batch
        ], "7A", str(start), prompt_key="7A.categories")
        if result is None:
            continue
        parsed, _ = result
        for assignment in parsed.assignments:
            if assignment.memory_id not in {_id(point) for point in batch}:
                continue
            fields = {"categories": [assignment.category]}
            run.add("CATEGORY", stage="7A", target=assignment.memory_id, fields=fields,
                    operations=[_patch(assignment.memory_id, fields, run.snapshot, {})])


def _citation_active(cfg, memory_id: str, current_points: dict) -> bool:
    record = current_points.get(str(memory_id))
    if record is None:
        return False
    meta = _meta(record)
    return (
        meta.get("user_id") == cfg.user_id
        and record.get("classification") != "unmanaged"
        and not meta.get("archived")
        and meta.get("origin") != "dream"
        and meta.get("classification") != "unmanaged"
        and not meta.get("superseded_by")
        and meta.get("dream_state") not in ("deleted", "tombstoned", "rolled_back")
    )


def _filter_cited_items(cfg, items: list[dict], current_points: dict, *, require_citations: bool) -> list[dict]:
    filtered = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_citations = item.get("citations") or []
        if isinstance(raw_citations, str):
            raw_citations = [raw_citations]
        citations = [str(value) for value in raw_citations if value]
        if require_citations and not citations:
            continue
        if citations and not all(_citation_active(cfg, value, current_points) for value in citations):
            continue
        if isinstance(item.get("citations"), str):
            item = {**item, "citations": citations}
        filtered.append(item)
    return filtered


def _filter_orientation_proposal(cfg, proposal: dict, current_points: dict) -> None:
    index = proposal.get("index")
    if isinstance(index, dict):
        index = {
            **index,
            "user_profile": _filter_cited_items(
                cfg, index.get("user_profile") or [], current_points, require_citations=True
            ),
            "standing_constraints": _filter_cited_items(
                cfg, index.get("standing_constraints") or [], current_points, require_citations=True
            ),
            "active_projects": _filter_cited_items(
                cfg, index.get("active_projects") or [], current_points, require_citations=False
            ),
        }
        proposal["index"] = index
        proposal["bullets"] = [*index["user_profile"], *index["standing_constraints"]]
    else:
        proposal["bullets"] = _filter_cited_items(
            cfg, proposal.get("bullets") or [], current_points, require_citations=True
        )
    if isinstance(proposal.get("index"), dict):
        for operation in proposal.get("operations") or []:
            if operation.get("op_type") == "INDEX_WRITE" and operation.get("target_memory_id") == "orientation":
                operation["content"] = json.dumps(proposal["index"], ensure_ascii=False, indent=2)


def _orientation(run: _Runner, *, orient_only: bool = False) -> None:
    if not run.enabled("7B"):
        return
    dream = getattr(run.cfg, "dream", {}) or {}
    if not orient_only and run.stages is None and not dream.get("orientation_enabled", True):
        return
    bullets: list[dict] = []
    constraints: list[dict] = []
    summaries: list[dict] = []
    labels: dict[str, str] = {}
    candidates = [{"read_only_pins": (getattr(run.cfg, "dream", {}) or {}).get("orientation_pins") or {}}]
    for point in run.snapshot.points.values():
        meta = _meta(point)
        categories = meta.get("categories") or []
        if isinstance(categories, str):
            categories = [categories]
        encounters = int(meta.get("encounter_count") or 1)
        if _managed_atomic(point) and (
            meta.get("memory_source") == "memory_add"
            or "personal_profile" in categories
            or ("decisions_and_constraints" in categories and encounters >= 2)
        ):
            candidates.append(_record(point, snapshot=run.snapshot))
    candidates.extend({"memo": memo.get("text"), "supporting_ids": memo.get("parents")}
                      for memo in run.memos if memo.get("memo_kind") in ("preference", "project_trajectory"))
    projects = []
    tags = set()
    for point in run.snapshot.points.values():
        meta = _meta(point)
        if not _managed_atomic(point):
            continue
        project_id = meta.get("project_id")
        if project_id:
            projects.append({"project_id": str(project_id)})
        point_tags = meta.get("tags") or []
        if isinstance(point_tags, str):
            point_tags = [point_tags]
        tags.update(str(tag).lower().lstrip("#") for tag in point_tags if str(tag).strip())
    candidates.append({"projects": sorted({item["project_id"] for item in projects})})
    candidates.append({"tags": sorted(tags)})
    llm_used = False
    if not run.no_llm:
        result = run.call("smart", models.OrientationProposal, candidates, "7B", "orientation", prompt_key="7B.orientation")
        if result is not None:
            llm_used = True
            parsed, _ = result
            bullets = [item.model_dump() for item in parsed.user_profile]
            constraints = [item.model_dump() for item in parsed.standing_constraints]
            summaries = [item.model_dump() for item in parsed.project_summaries]
            labels = parsed.topic_labels
    index = orienter.build_index(
        run.cfg, sessions=run.snapshot.sessions, points=list(run.snapshot.points.values()),
        llm_bullets=bullets, standing_constraints=constraints, project_summaries=summaries,
        topic_labels=labels, run_id=run.run_id, generator="dream" if llm_used else "orient-no-llm",
    )
    from mem0_adapter import orientation
    path = orientation.index_path(run.cfg)
    content = json.dumps(index, ensure_ascii=False, indent=2)
    run.add("ORIENTATION", stage="7B", target="orientation", index=index, path=str(path),
            bullets=[*index["user_profile"], *index["standing_constraints"]],
            operations=[{"op_type": "INDEX_WRITE", "target_memory_id": "orientation", "path": str(path), "content": content}])


def _decay(run: _Runner) -> None:
    if not run.enabled("8"):
        return
    dream = getattr(run.cfg, "dream", {}) or {}
    now = datetime.now(timezone.utc)
    cited = {str(row.get("parent_memory_id")) for row in run.snapshot.lineage
             if (run.snapshot.artifacts.get(str(row.get("child_memory_id"))) or {}).get("dream_state") == "active"}
    candidates = []
    for memory_id, point in run.snapshot.points.items():
        if not _managed_atomic(point) or memory_id in run.snapshot.in_flight_ids:
            continue
        meta = _meta(point)
        categories = meta.get("categories") or []
        if isinstance(categories, str):
            categories = [categories]
        if (_asserted(point) or "decisions_and_constraints" in categories or "personal_profile" in categories
                or int(meta.get("encounter_count") or 1) == 2 or memory_id in cited or run.snapshot.access_counts.get(memory_id, 0)):
            continue
        last = meta.get("last_seen_at") or meta.get("session_start") or meta.get("created_at")
        parsed = _parse_time(last)
        if parsed is None:
            continue
        age = max(0.0, (now - parsed).total_seconds() / 86400)
        derivability = meta.get("derivability") or (run.snapshot.states.get(memory_id) or {}).get("derivability")
        encounters = int(meta.get("encounter_count") or 1)
        fields: dict = {}
        if derivability in ("git_derivable", "config_derivable"):
            if age >= float(dream.get("derivable_archive_days", 30)):
                fields = {"archived": True, "dream_state": "archived_derivable"}
            elif age >= float(dream.get("derivable_decay_days", 14)):
                fields = {"decay_factor": 0.5}
        elif age >= float(dream.get("decay_after_days", 90)):
            effective_age = age / 2 if encounters >= 3 else age
            fields = {"decay_factor": max(
                float(dream.get("decay_floor", 0.40)),
                (1 + effective_age / 90) ** -0.35,
            )}
            if (
                encounters == 1
                and age >= float(dream.get("stale_archive_days", 180))
                and float(meta.get("decay_factor") or 1.0) <= float(dream.get("decay_floor", 0.40))
            ):
                fields = {"archived": True, "dream_state": "archived"}
        if fields:
            candidates.append((parsed, str(memory_id), point, fields))

    floor = float(dream.get("decay_floor", 0.40))
    decay_cap = int(dream.get("max_decay_mutations_per_run", 500))
    score_only_count = 0
    for parsed, memory_id, point, fields in sorted(candidates, key=lambda item: (item[0], item[1])):
        if "decay_factor" in fields:
            current = float(_meta(point).get("decay_factor") or 1.0)
            quantized = max(floor, round(fields["decay_factor"] / 0.05) * 0.05)
            fields = {"decay_factor": round(quantized, 2)}
            if abs(current - fields["decay_factor"]) < 0.05 - 1e-9:
                continue
            if score_only_count >= decay_cap:
                continue
            score_only_count += 1
        action = "ARCHIVE" if fields.get("archived") else "LEDGER_ONLY"
        run.add(action, stage="8", target=memory_id, fields=fields,
                operations=[_patch(memory_id, fields, run.snapshot, {})])


def _wiki(run: _Runner) -> None:
    if not run.enabled("7C") or not (getattr(run.cfg, "dream", {}) or {}).get("wiki_enabled"):
        return
    from mem0_adapter.dream import wiki
    pages = wiki.plan_pages(run.cfg, list(run.snapshot.points.values()), run_id=run.run_id)
    run.wiki_pages = pages
    operations = wiki.page_operations(run.cfg, pages, run_id=run.run_id)
    page_targets = {f"wiki:{page['slug']}" for page in pages}
    for operation in operations:
        target = operation["target_memory_id"]
        if target in page_targets:
            page = next(page for page in pages if f"wiki:{page['slug']}" == target)
            source_ids = page.get("source_memory_ids") or []
        else:
            source_ids = operation.get("source_memory_ids") or []
        run.add("INDEX_WRITE", stage="7C", target=target, text=operation["content"],
                source_memory_ids=source_ids, operations=[operation])


def execute(cfg, snapshot, *, run_id: str, no_llm: bool = False, stages: str | None = None,
            started_at: float | None = None, llm_factory: Callable | None = None,
            memory_factory: Callable | None = None, log: Callable | None = None,
            orient_only: bool = False, qdrant=None) -> dict:
    selected = {value.strip() for value in stages.split(",") if value.strip()} if stages else None
    run = _Runner(cfg, snapshot, run_id, no_llm=no_llm, stages=selected,
                  started=time.monotonic() if started_at is None else started_at,
                  llm_factory=llm_factory, memory_factory=memory_factory, log=log)
    run.begin_cluster_tracking()
    if orient_only:
        _orientation(run, orient_only=True)
    else:
        _screen_deterministic(run)
        _refresh_stale(run)
        _verification(run)
        _recall_verification(run)
        handled = _duplicates(run)
        consolidation_clusters = _triage(run, handled)
        _consolidation(run, handled, consolidation_clusters)
        _reflection(run)
        _synthesis(run)
        _procedures(run)
        _categories(run)
        _orientation(run)
        _decay(run)
        _wiki(run)
    snapshot_dict = snapshot.as_dict()
    current_points_unavailable = False
    current_points = {}
    cited_ids = {
        str(value)
        for proposal in run.proposals
        for value in validator._cited_ids(proposal)
    }
    if orient_only:
        # Orient-only Stage 9 uses the reduced Stage 1 snapshot.  The final
        # publication re-check happens under the write lock in commit_core.
        current_points = snapshot.points
    else:
        try:
            from mem0_adapter import payload_ops
            ids = set(cited_ids)
            ids.update(
                str(point.get("id"))
                for point in snapshot.points.values()
                if point.get("id")
            )
            records = (qdrant or payload_ops._client(cfg)).retrieve(sorted(ids), with_vector=False) if ids else []
            current_points = {str(record["id"]): {"id": str(record["id"]), "payload": record.get("payload") or {}} for record in records}
        except Exception:
            current_points_unavailable = True
    if any(proposal.get("action_type") == "ORIENTATION" for proposal in run.proposals):
        if current_points_unavailable and cited_ids and not orient_only:
            for proposal in run.proposals:
                if proposal.get("action_type") == "ORIENTATION":
                    proposal["validation"] = {
                        "status": "REJECTED", "reject_rule": 10,
                        "reject_reason": "current-points-unavailable",
                    }
            run.partial = True
        elif not current_points_unavailable:
            for proposal in run.proposals:
                if proposal.get("action_type") == "ORIENTATION":
                    _filter_orientation_proposal(cfg, proposal, current_points)
    snapshot_dict["current_points"] = current_points
    snapshot_dict["current_points_unavailable"] = current_points_unavailable
    snapshot_dict["orient_only"] = orient_only
    validation = validator.validate_batch(cfg, run.proposals, snapshot=snapshot_dict,
                                          slices=run.slices, current_points=current_points)
    by_id = {str(item["proposal"].get("proposal_id")): item for item in validation["results"]}
    for proposal in run.proposals:
        item = by_id.get(str(proposal.get("proposal_id")))
        if item is None:
            continue
        previous = proposal.get("validation") or {}
        if previous.get("status") in ("REJECTED", "ABORTED_CAS"):
            continue
        proposal["validation"] = {key: value for key, value in item.items() if key != "proposal"}
    # A rejected member of an atomic proposal rejects the whole group.  This is
    # required for correction/consolidation insert-plus-archive atomicity.
    groups: dict[str, list[dict]] = {}
    for proposal in run.proposals:
        groups.setdefault(str(proposal.get("atomic_group") or proposal["proposal_id"]), []).append(proposal)
    for group in groups.values():
        if any(item.get("validation", {}).get("status") != "VALIDATED" for item in group):
            for item in group:
                previous = item.get("validation") or {}
                if len(group) == 1 and previous.get("status") in ("REJECTED", "ABORTED_CAS"):
                    continue
                item["validation"] = {
                    "status": "REJECTED", "reject_rule": 3,
                    "reject_reason": "atomic-group-rejected",
                    "original_status": previous.get("status"),
                    "original_reject_rule": previous.get("reject_rule"),
                    "original_reject_reason": previous.get("reject_reason"),
                }
    validated = [proposal for proposal in run.proposals if proposal.get("validation", {}).get("status") == "VALIDATED"]
    active_atomic = sum(
        len(_text(point)) for point in snapshot.points.values()
        if _managed_atomic(point)
    )
    active_artifacts = sum(len(_text(point)) for point in snapshot.points.values()
                           if _payload(point).get("origin") == "dream" and not _payload(point).get("archived"))
    new_wiki_bytes = sum(len(str(page.get("content") or "").encode("utf-8")) for page in run.wiki_pages)
    existing_wiki_bytes = 0
    if (getattr(cfg, "dream", {}) or {}).get("wiki_enabled"):
        from mem0_adapter.dream import wiki
        root = wiki._root(cfg, None)
        if root.is_dir():
            existing_wiki_bytes = sum(
                path.stat().st_size for path in root.glob("*.md") if path.is_file()
            )
    rejected = validator.enforce_antiborges(cfg, validated, active_atomic_chars=active_atomic,
                                            active_artifact_chars=active_artifacts, wiki_bytes=existing_wiki_bytes)
    for proposal in rejected:
        proposal["validation"] = {"status": "REJECTED", "reject_rule": 12, "reject_reason": "antiborges"}
    validated = [proposal for proposal in validated if proposal not in rejected]
    operations = []
    for proposal in validated:
        cited_ids = sorted(validator._cited_ids(proposal))
        for operation in proposal.get("operations") or []:
            needed = [
                operation.get("target_memory_id"),
                *(operation.get("parents") or []),
                *cited_ids,
            ]
            operations.append({
                **operation, "proposal_id": proposal["proposal_id"], "run_id": run_id,
                "stage": proposal["stage"], "atomic_group": proposal.get("atomic_group") or proposal["proposal_id"],
                "confidence": float(proposal.get("confidence") or 0.0),
                "cited_memory_ids": cited_ids,
                "expected_tokens": {
                    **_tokens_for(snapshot, needed),
                    **(operation.get("expected_tokens") or {}),
                },
                "cas_exempt": orient_only,
            })
    return {
        "proposals": run.proposals, "operations": operations, "validation": validation,
        "cluster_keys": dict(run.snapshot.cluster_keys), "clean_clusters": run.snapshot.clean_clusters,
        "errors": run.errors, "llm_calls": run.llm_calls,
        "cluster_progress": run.cluster_progress(),
        "partial": run.partial or bool(run.errors) or validation.get("circuit_breaker") is not None,
        "token_usage": run.budget.used, "telemetry": run.telemetry(),
        "warnings": config_mod.dream_config_warnings(cfg),
        "wiki_pages": run.wiki_pages,
        "antiborges": {"active_atomic_chars": active_atomic, "active_artifact_chars": active_artifacts,
                       "wiki_bytes": existing_wiki_bytes + new_wiki_bytes, "projected_ratio": validator.projected_antiborges_ratio(
                           active_atomic_chars=active_atomic, active_artifact_chars=active_artifacts,
                           new_artifact_chars=sum(len(str(p.get("text") or "")) for p in validated
                                                  if p.get("action_type") != "INDEX_WRITE"),
                           wiki_bytes=existing_wiki_bytes + new_wiki_bytes)},
    }


__all__ = ["execute"]
