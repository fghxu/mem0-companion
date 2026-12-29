#!/usr/bin/env python3
"""Read-only human review tool for mem0-companion Dream results.

This script never modifies the ledger, Qdrant, config, or orientation index.
It resolves Dream journal entries, artifacts, proposals, and lineage to the
actual memory text and parent memory text so a person can inspect the result.

Examples:
    python scripts/dream_review.py
    python scripts/dream_review.py --run dream-20261228T103213Z-e6e734
    python scripts/dream_review.py --target ca4ae943-5967-569c-8ea5-9d1f53665818
    python scripts/dream_review.py --html scratch/dream-review.html --open
    python scripts/dream_review.py --all-proposals --html scratch/dream-review.html
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sqlite3
import sys
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_DATA_DIR = Path.home() / ".mem0" / "vscode-copilot-plugin"
DEFAULT_QDRANT = "http://127.0.0.1:6333"
DEFAULT_COLLECTION = "mem0"


def _print(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("utf-8", "replace").decode("utf-8", "replace"))


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _short(value: Any, width: int = 100) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= width else text[: width - 3] + "..."


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _when(value: Any) -> str:
    return str(value or "")


def _discover_context(args: argparse.Namespace) -> dict[str, Any]:
    data_dir = Path(args.data_dir) if args.data_dir else DEFAULT_DATA_DIR
    config_path = data_dir / "config.json"
    cfg: dict[str, Any] = {}
    if config_path.is_file():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
    shared_raw = args.shared_dir or cfg.get("shared_dir") or ""
    shared_dir = Path(shared_raw) if shared_raw else data_dir.parent / "shared"
    user_id = args.user_id or cfg.get("user_id") or os.environ.get("USERNAME", "").lower()
    install = Path(cfg.get("mem0_install") or r"C:\git\ad-hoc\mem0-install")
    qdrant_base = args.qdrant or DEFAULT_QDRANT
    collection = args.collection or DEFAULT_COLLECTION
    stack_config = install / "config.json"
    if stack_config.is_file():
        try:
            raw = json.loads(stack_config.read_text(encoding="utf-8"))
            store = ((raw.get("vector_store") or {}).get("config") or {})
            host = store.get("host") or "127.0.0.1"
            port = store.get("port") or 6333
            qdrant_base = args.qdrant or f"http://{host}:{port}"
            collection = args.collection or store.get("collection_name") or DEFAULT_COLLECTION
        except (OSError, ValueError):
            pass
    return {
        "data_dir": data_dir,
        "config_path": config_path,
        "shared_dir": shared_dir,
        "ledger_path": shared_dir / "memory-ledger.db",
        "orientation_path": shared_dir / "dream" / f"dream-index.{user_id}.json",
        "user_id": user_id,
        "qdrant_base": qdrant_base.rstrip("/"),
        "collection": collection,
    }


def _connect(ledger_path: Path) -> sqlite3.Connection:
    if not ledger_path.is_file():
        raise SystemExit(f"Dream ledger not found: {ledger_path}")
    con = sqlite3.connect(f"file:{ledger_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(con: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in con.execute(sql, params).fetchall()]


def _fetch_point(ctx: dict[str, Any], memory_id: str) -> dict[str, Any] | None:
    url = (
        f"{ctx['qdrant_base']}/collections/{urllib.parse.quote(ctx['collection'])}"
        f"/points/{urllib.parse.quote(str(memory_id))}"
    )
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
        return (data.get("result") or {}).get("payload") or {}
    except Exception:
        return None


def _qdrant_count(ctx: dict[str, Any]) -> int | None:
    url = f"{ctx['qdrant_base']}/collections/{urllib.parse.quote(ctx['collection'])}"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
        return (data.get("result") or {}).get("points_count")
    except Exception:
        return None


def _memory_text(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    return str(payload.get("data") or payload.get("memory") or payload.get("text") or "")


def _memory_summary(memory_id: str, payload: dict[str, Any] | None, *, state: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = payload or {}
    state = state or {}
    return {
        "id": memory_id,
        "found": bool(payload),
        "text": _memory_text(payload),
        "origin": payload.get("origin"),
        "dream_kind": payload.get("dream_kind"),
        "epistemic_status": payload.get("epistemic_status") or state.get("epistemic_status"),
        "categories": payload.get("categories") or _json(state.get("categories_json")),
        "tags": payload.get("tags") or [],
        "created_at": payload.get("created_at"),
        "updated_at": payload.get("updated_at"),
        "archived": payload.get("archived"),
        "dream_state": payload.get("dream_state") or state.get("dream_state"),
        "confidence": payload.get("confidence"),
        "source_memory_ids": payload.get("source_memory_ids") or [],
        "proposal_id": payload.get("dream_proposal_id"),
        "run_id": payload.get("dream_run_id"),
        "raw": payload,
        "ledger_state": state or None,
    }


def _ledger_state(con: sqlite3.Connection, user_id: str, memory_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM memory_state WHERE user_id=? AND memory_id=?",
        (user_id, memory_id),
    ).fetchone()
    return dict(row) if row else None


def _proposal_view(con: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
    proposal = _json(row.get("proposal_json")) or {}
    if not isinstance(proposal, dict):
        proposal = {}
    ops = proposal.get("operations") or []
    return {
        "proposal_id": row.get("proposal_id"),
        "run_id": row.get("run_id"),
        "stage": row.get("stage"),
        "action_type": row.get("action_type"),
        "status": row.get("status"),
        "reject_rule": row.get("reject_rule"),
        "reject_reason": row.get("reject_reason"),
        "target_memory_id": row.get("target_memory_id") or proposal.get("target_memory_id"),
        "confidence": proposal.get("confidence"),
        "parents": proposal.get("parents") or [],
        "text": proposal.get("text") or proposal.get("reason") or "",
        "memo_kind": proposal.get("memo_kind"),
        "validation": proposal.get("validation") or {},
        "operations": ops,
        "raw_proposal": proposal,
    }


def _load_report(con: sqlite3.Connection, ctx: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    uid = ctx["user_id"]
    run_id = args.run
    focus_proposal = None
    if args.proposal:
        row = con.execute(
            "SELECT * FROM dream_proposals WHERE proposal_id=? AND user_id=?",
            (args.proposal, uid),
        ).fetchone()
        if not row:
            raise SystemExit(f"Proposal not found: {args.proposal}")
        focus_proposal = _proposal_view(con, dict(row))
        run_id = run_id or focus_proposal["run_id"]
    if args.target:
        target_rows = con.execute(
            "SELECT run_id FROM dream_proposals WHERE target_memory_id=? AND user_id=? ORDER BY created_at DESC LIMIT 1",
            (args.target, uid),
        ).fetchone()
        if not run_id and target_rows:
            run_id = target_rows["run_id"]
    if not run_id or run_id == "latest":
        row = con.execute(
            "SELECT run_id FROM dream_runs WHERE user_id=? ORDER BY started_at DESC LIMIT 1",
            (uid,),
        ).fetchone()
        run_id = row["run_id"] if row else None
    run = None
    if run_id:
        row = con.execute(
            "SELECT * FROM dream_runs WHERE run_id=? AND user_id=?",
            (run_id, uid),
        ).fetchone()
        run = dict(row) if row else None
        if run:
            run["summary"] = _json(run.get("summary_json")) or {}
    recent_runs = _rows(
        con,
        "SELECT run_id,trigger,mode,status,proposals_created,proposals_applied,proposals_rejected,"
        "started_at,completed_at FROM dream_runs WHERE user_id=? ORDER BY started_at DESC LIMIT ?",
        (uid, max(1, args.recent)),
    )
    if not run:
        return {
            "ctx": ctx,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "recent_runs": recent_runs,
            "run": None,
            "journal": [],
            "applied_proposals": [],
            "proposals": [],
            "artifacts": [],
            "orientation": None,
            "focus_proposal": focus_proposal,
            "focus_target": None,
            "qdrant_count": _qdrant_count(ctx),
        }

    journal = _rows(
        con,
        "SELECT * FROM dream_journal WHERE run_id=? AND user_id=? ORDER BY seq",
        (run_id, uid),
    )
    for row in journal:
        row["fields"] = _json(row.get("fields_json")) or {}
        row["ledger_before"] = _json(row.get("ledger_before_json")) or {}
        row["ledger_after"] = _json(row.get("ledger_after_json")) or {}
        row["insert_payload"] = _json(row.get("insert_payload_json")) or {}
        row["current"] = _fetch_point(ctx, row["target_memory_id"])

    proposal_rows = _rows(
        con,
        "SELECT * FROM dream_proposals WHERE run_id=? AND user_id=? ORDER BY "
        "CASE stage WHEN '2A' THEN 1 WHEN '2B' THEN 2 WHEN '2C' THEN 3 ELSE 10 END, rowid",
        (run_id, uid),
    )
    proposals = [_proposal_view(con, row) for row in proposal_rows]
    applied_proposals = [p for p in proposals if p.get("status") == "APPLIED"]

    artifact_rows = _rows(
        con,
        "SELECT * FROM dream_artifacts WHERE user_id=? AND dream_run_id=? ORDER BY created_at DESC",
        (uid, run_id),
    )
    artifacts = []
    for row in artifact_rows:
        mid = row["memory_id"]
        payload = _fetch_point(ctx, mid)
        lineage = _rows(
            con,
            "SELECT * FROM dream_lineage WHERE user_id=? AND child_memory_id=? ORDER BY parent_memory_id",
            (uid, mid),
        )
        parents = []
        for link in lineage:
            pid = link["parent_memory_id"]
            parent_payload = _fetch_point(ctx, pid)
            parents.append({
                "link": link,
                "memory": _memory_summary(pid, parent_payload, state=_ledger_state(con, uid, pid)),
            })
        artifacts.append({
            "row": row,
            "memory": _memory_summary(mid, payload, state=_ledger_state(con, uid, mid)),
            "parents": parents,
        })

    orientation = None
    opath = ctx["orientation_path"]
    if opath.is_file():
        try:
            orientation = {
                "path": str(opath),
                "index": json.loads(opath.read_text(encoding="utf-8")),
            }
        except (OSError, ValueError):
            orientation = {"path": str(opath), "index": None}

    focus_target = None
    target_id = args.target
    if args.proposal and focus_proposal and focus_proposal.get("target_memory_id"):
        target_id = target_id or focus_proposal["target_memory_id"]
    if target_id:
        payload = _fetch_point(ctx, target_id)
        state = _ledger_state(con, uid, target_id)
        lineage_down = _rows(
            con,
            "SELECT * FROM dream_lineage WHERE user_id=? AND child_memory_id=? ORDER BY parent_memory_id",
            (uid, target_id),
        )
        lineage_up = _rows(
            con,
            "SELECT * FROM dream_lineage WHERE user_id=? AND parent_memory_id=? ORDER BY child_memory_id",
            (uid, target_id),
        )
        parent_items = []
        for link in lineage_down:
            pid = link["parent_memory_id"]
            parent_items.append({
                "link": link,
                "memory": _memory_summary(pid, _fetch_point(ctx, pid), state=_ledger_state(con, uid, pid)),
            })
        child_items = []
        for link in lineage_up:
            cid = link["child_memory_id"]
            child_items.append({
                "link": link,
                "memory": _memory_summary(cid, _fetch_point(ctx, cid), state=_ledger_state(con, uid, cid)),
            })
        related_proposals = []
        for row in _rows(
            con,
            "SELECT * FROM dream_proposals WHERE user_id=? AND "
            "(target_memory_id=? OR proposal_json LIKE ?) ORDER BY created_at DESC LIMIT 30",
            (uid, target_id, f"%{target_id}%"),
        ):
            related_proposals.append(_proposal_view(con, row))
        focus_target = {
            "id": target_id,
            "memory": _memory_summary(target_id, payload, state=state),
            "parents": parent_items,
            "children": child_items,
            "proposals": related_proposals,
        }

    return {
        "ctx": ctx,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "recent_runs": recent_runs,
        "run": run,
        "journal": journal,
        "applied_proposals": applied_proposals,
        "proposals": proposals if args.all_proposals else applied_proposals,
        "all_proposals": proposals,
        "artifacts": artifacts,
        "orientation": orientation,
        "focus_proposal": focus_proposal,
        "focus_target": focus_target,
        "qdrant_count": _qdrant_count(ctx),
    }


# ------------------------------------------------------------------ text output


def _print_memory(memory: dict[str, Any], *, label: str = "Memory") -> None:
    _print(f"{label}: {memory['id']}")
    if not memory.get("found"):
        _print("  [not found in Qdrant]")
        return
    _print(f"  origin={memory.get('origin')} dream_kind={memory.get('dream_kind')} "
           f"epistemic={memory.get('epistemic_status')} dream_state={memory.get('dream_state')} "
           f"archived={memory.get('archived')}")
    _print(f"  categories={memory.get('categories')} tags={memory.get('tags')} "
           f"confidence={memory.get('confidence')}")
    _print(f"  created={memory.get('created_at')} updated={memory.get('updated_at')}")
    if memory.get("source_memory_ids"):
        _print(f"  source_memory_ids={memory['source_memory_ids']}")
    _print("  TEXT:")
    for line in str(memory.get("text") or "").splitlines() or [""]:
        _print(f"    {line}")


def _print_run(report: dict[str, Any], args: argparse.Namespace) -> None:
    ctx = report["ctx"]
    _print("=" * 88)
    _print("DREAM HUMAN REVIEW (read-only)")
    _print(f"Ledger:  {ctx['ledger_path']}")
    _print(f"Qdrant:  {ctx['qdrant_base']} collection={ctx['collection']} points={report.get('qdrant_count')}")
    _print(f"Generated: {report['generated_at']}")
    _print("=" * 88)
    _print("\nRECENT RUNS")
    for row in report["recent_runs"]:
        marker = "*" if report.get("run") and row["run_id"] == report["run"]["run_id"] else " "
        _print(f" {marker} {row['started_at']}  {row['run_id']}  trigger={row['trigger']} "
               f"mode={row['mode']} status={row['status']} "
               f"created={row['proposals_created']} applied={row['proposals_applied']} rejected={row['proposals_rejected']}")
    run = report.get("run")
    if not run:
        _print("\nNo Dream run found.")
        return
    _print(f"\nSELECTED RUN: {run['run_id']}")
    _print(f"  trigger={run.get('trigger')} mode={run.get('mode')} status={run.get('status')}")
    _print(f"  started={run.get('started_at')} completed={run.get('completed_at')}")
    _print(f"  scanned={run.get('scanned_count')} proposals_created={run.get('proposals_created')} "
           f"applied={run.get('proposals_applied')} rejected={run.get('proposals_rejected')}")
    _print(f"  snapshot={run.get('qdrant_snapshot_name')}")
    _print(f"  ledger_backup={run.get('ledger_backup_path')}")
    summary = run.get("summary") or {}
    errors = summary.get("errors") or []
    if errors:
        counts = Counter((e.get("stage"), e.get("error")) for e in errors if isinstance(e, dict))
        _print(f"  LLM errors={len(errors)}: " + ", ".join(f"stage {s}/{err}: {n}" for (s, err), n in counts.items()))
    if summary.get("token_usage"):
        _print(f"  token_usage={summary['token_usage']}")
    if summary.get("llm_calls") is not None:
        _print(f"  llm_calls={summary['llm_calls']}")

    _print("\nJOURNAL (what this run actually wrote)")
    if not report["journal"]:
        _print("  (none)")
    for row in report["journal"]:
        _print(f"  seq={row['seq']} op={row['op_type']} status={row['status']} target={row['target_memory_id']}")
        if row["op_type"] == "QDRANT_PATCH":
            _print(f"    fields={row.get('fields')}")
        elif row["op_type"] == "QDRANT_INSERT":
            _print(f"    inserted hash={(row.get('insert_payload') or {}).get('hash')} "
                   f"origin={(row.get('insert_payload') or {}).get('origin')} "
                   f"dream_kind={(row.get('insert_payload') or {}).get('dream_kind')}")
        elif row["op_type"] == "INDEX_WRITE":
            content = (row.get("fields") or {}).get("content")
            _print(f"    index path={(row.get('insert_payload') or {}).get('path')} content_changed={bool(content)}")
        if row.get("current") and row["op_type"] != "INDEX_WRITE":
            _print(f"    current text: {_short(_memory_text(row['current']), 400)}")

    _print("\nDREAM ARTIFACTS AND PARENTS")
    if not report["artifacts"]:
        _print("  (no Dream artifacts for this run)")
    for item in report["artifacts"]:
        row = item["row"]
        _print(f"\n  ARTIFACT {row['memory_id']} kind={row['dream_kind']} state={row['dream_state']} "
               f"confidence={row['confidence']} sources={row['source_memory_count']} "
               f"sessions={row['source_session_count']}")
        _print(f"    proposal={row['dream_proposal_id']} hash={row['text_hash']}")
        _print(f"    categories={row['categories_json']} epistemic={row['epistemic_status']}")
        _print("    RESULT TEXT:")
        for line in str(item["memory"]["text"]).splitlines():
            _print(f"      {line}")
        if not item["parents"]:
            _print("    PARENTS: (none found in dream_lineage)")
        for n, parent in enumerate(item["parents"], 1):
            link = parent["link"]
            _print(f"    --- PARENT {n}: relation={link['relation']} session={link['parent_session_id']} "
                   f"event_range={link['parent_event_start']}..{link['parent_event_end']} ---")
            _print_memory(parent["memory"])

    _print("\nAPPLIED PROPOSALS FOR SELECTED RUN")
    if not report["applied_proposals"]:
        _print("  (none)")
    for prop in report["applied_proposals"]:
        _print(f"  proposal={prop['proposal_id']} stage={prop['stage']} action={prop['action_type']} "
               f"status={prop['status']} target={prop['target_memory_id']}")
        if prop.get("text"):
            _print(f"    text: {prop['text']}")
        for op in prop.get("operations") or []:
            _print(f"    op={op.get('op_type')} target={op.get('target_memory_id')} fields={op.get('fields')}")
        target = prop.get("target_memory_id")
        if target and target != "orientation":
            payload = _fetch_point(ctx, target)
            if payload:
                _print(f"    CURRENT target text: {_short(_memory_text(payload), 500)}")
                _print(f"    CURRENT target metadata: origin={payload.get('origin')} "
                       f"categories={payload.get('categories')} epistemic={payload.get('epistemic_status')} "
                       f"archived={payload.get('archived')}")

    if args.all_proposals:
        _print("\nALL PROPOSALS FOR SELECTED RUN")
        for prop in report["proposals"]:
            _print(f"  {prop['stage']:>3} {prop['action_type']:<14} {prop['status']:<10} "
                   f"target={prop['target_memory_id']} reject={prop['reject_reason'] or ''}")
            if prop.get("text"):
                _print(f"      text: {_short(prop['text'], 500)}")
            if prop.get("memo_kind"):
                _print(f"      memo_kind={prop['memo_kind']}")

    if report.get("focus_proposal"):
        prop = report["focus_proposal"]
        _print("\nFOCUS PROPOSAL")
        _print(_pretty(prop))

    if report.get("focus_target"):
        target = report["focus_target"]
        _print("\nFOCUS TARGET")
        _print_memory(target["memory"], label="TARGET")
        _print(f"  ledger_state={_pretty(target['memory'].get('ledger_state'))}")
        if target["parents"]:
            _print("  PARENTS (this memory was derived from):")
            for item in target["parents"]:
                _print_memory(item["memory"], label="  PARENT")
        if target["children"]:
            _print("  CHILDREN (memories derived from this one):")
            for item in target["children"]:
                _print_memory(item["memory"], label="  CHILD")
        if target["proposals"]:
            _print("  PROPOSALS TOUCHING THIS TARGET:")
            for prop in target["proposals"]:
                _print(f"    {prop['stage']} {prop['action_type']} {prop['status']} run={prop['run_id']} "
                       f"reject={prop['reject_reason'] or ''} text={_short(prop.get('text'), 200)}")

    orientation = report.get("orientation")
    if orientation:
        _print("\nORIENTATION INDEX")
        _print(f"  path={orientation['path']}")
        idx = orientation.get("index") or {}
        _print(f"  generator={idx.get('generator')} generated_at={idx.get('generated_at')} run={idx.get('dream_run_id')}")
        _print(f"  user_profile={_pretty(idx.get('user_profile'))}")
        _print(f"  standing_constraints={_pretty(idx.get('standing_constraints'))}")
        _print(f"  topics={_pretty(idx.get('topic_triggers'))}")
        _print(f"  active_projects={_pretty([{'project_id': p.get('project_id'), 'summary': p.get('summary'), 'last_session_at': p.get('last_session_at')} for p in (idx.get('active_projects') or [])])}")


# ------------------------------------------------------------------ HTML output


def _memory_card(memory: dict[str, Any], *, title: str) -> str:
    raw = _esc(_pretty(memory.get("raw") or {}))
    state = _esc(_pretty(memory.get("ledger_state") or {}))
    tags = ", ".join(str(x) for x in (memory.get("tags") or []))
    cats = ", ".join(str(x) for x in (memory.get("categories") or [])) if isinstance(memory.get("categories"), list) else str(memory.get("categories") or "")
    return f"""
    <div class="memory-card">
      <div class="memory-head"><strong>{_esc(title)}</strong> <code>{_esc(memory['id'])}</code></div>
      <div class="meta">
        <span>origin: <b>{_esc(memory.get('origin'))}</b></span>
        <span>dream_kind: <b>{_esc(memory.get('dream_kind'))}</b></span>
        <span>epistemic: <b>{_esc(memory.get('epistemic_status'))}</b></span>
        <span>archived: <b>{_esc(memory.get('archived'))}</b></span>
        <span>confidence: <b>{_esc(memory.get('confidence'))}</b></span>
      </div>
      <div class="meta"><span>categories: <b>{_esc(cats)}</b></span><span>tags: <b>{_esc(tags)}</b></span></div>
      <div class="meta"><span>created: {_esc(memory.get('created_at'))}</span><span>updated: {_esc(memory.get('updated_at'))}</span></div>
      <div class="text-block">{_esc(memory.get('text') or '[not found in Qdrant]')}</div>
      <details><summary>Raw ledger memory_state</summary><pre>{state}</pre></details>
      <details><summary>Raw Qdrant payload</summary><pre>{raw}</pre></details>
    </div>"""


def _proposal_card(prop: dict[str, Any]) -> str:
    ops = _esc(_pretty(prop.get("operations") or []))
    raw = _esc(_pretty(prop.get("raw_proposal") or {}))
    return f"""
    <div class="proposal-card">
      <div class="memory-head"><strong>{_esc(prop['stage'])} / {_esc(prop['action_type'])}</strong>
        <code>{_esc(prop['proposal_id'])}</code></div>
      <div class="meta"><span>status: <b>{_esc(prop['status'])}</b></span>
        <span>target: <code>{_esc(prop.get('target_memory_id'))}</code></span>
        <span>confidence: <b>{_esc(prop.get('confidence'))}</b></span>
        <span>run: {_esc(prop.get('run_id'))}</span></div>
      {f'<div class="meta"><span>reject: {_esc(prop.get("reject_rule"))} / {_esc(prop.get("reject_reason"))}</span></div>' if prop.get('reject_reason') else ''}
      <div class="text-block">{_esc(prop.get('text') or '')}</div>
      <details><summary>Operations ({len(prop.get('operations') or [])})</summary><pre>{ops}</pre></details>
      <details><summary>Raw proposal JSON</summary><pre>{raw}</pre></details>
    </div>"""


def _write_html(report: dict[str, Any], args: argparse.Namespace, output: Path) -> None:
    ctx = report["ctx"]
    run = report.get("run")
    parts: list[str] = []
    parts.append("""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dream Human Review</title>
<style>
body{font-family:Segoe UI,Roboto,Arial,sans-serif;margin:24px auto;max-width:1500px;padding:0 20px;color:#1f2937;background:#f8fafc;line-height:1.45}
h1{color:#0f172a;border-bottom:3px solid #2563eb;padding-bottom:10px}
h2{margin-top:32px;color:#1e3a8a;border-bottom:1px solid #cbd5e1;padding-bottom:6px}
h3{margin-top:24px;color:#334155}
table{border-collapse:collapse;width:100%;background:#fff;margin:10px 0;font-size:0.9em}
th,td{border:1px solid #cbd5e1;padding:7px 9px;text-align:left;vertical-align:top}
th{background:#e2e8f0}
code{background:#eef2ff;padding:1px 4px;border-radius:3px;font-size:0.9em;word-break:break-all}
pre{white-space:pre-wrap;word-break:break-word;background:#f1f5f9;border:1px solid #cbd5e1;border-radius:6px;padding:12px;overflow:auto;font-size:0.88em}
.memory-card,.proposal-card,.panel{background:#fff;border:1px solid #cbd5e1;border-left:5px solid #2563eb;border-radius:8px;padding:14px 16px;margin:14px 0;box-shadow:0 1px 2px rgba(0,0,0,.04)}
.memory-card.artifact{border-left-color:#7c3aed}.memory-card.parent{border-left-color:#059669}
.memory-head{display:flex;gap:10px;flex-wrap:wrap;align-items:baseline;margin-bottom:8px}
.meta{display:flex;gap:14px;flex-wrap:wrap;color:#475569;font-size:0.88em;margin:4px 0}
.text-block{white-space:pre-wrap;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:12px;margin:10px 0;font-size:0.98em}
details{margin-top:8px} summary{cursor:pointer;color:#1d4ed8;font-size:0.9em}
.small{color:#64748b;font-size:0.88em}.badge{display:inline-block;background:#dbeafe;color:#1e40af;border-radius:999px;padding:1px 9px;font-size:0.8em;margin-right:4px}
.warn{background:#fef3c7;border-color:#f59e0b}
</style></head><body>
<h1>Dream Human Review</h1>""")
    parts.append(f"""<div class="panel"><div class="meta"><span><b>Ledger:</b> <code>{_esc(ctx['ledger_path'])}</code></span></div>
<div class="meta"><span><b>Qdrant:</b> <code>{_esc(ctx['qdrant_base'])}</code> / collection <code>{_esc(ctx['collection'])}</code> / points <b>{_esc(report.get('qdrant_count'))}</b></span></div>
<div class="meta"><span><b>Generated:</b> {_esc(report['generated_at'])}</span></div></div>""")

    parts.append("<h2>Recent runs</h2><table><tr><th></th><th>Run</th><th>Started</th><th>Trigger</th><th>Mode</th><th>Status</th><th>Created</th><th>Applied</th><th>Rejected</th><th>Completed</th></tr>")
    for row in report["recent_runs"]:
        marker = "★" if run and row["run_id"] == run["run_id"] else ""
        parts.append(
            f"<tr><td>{marker}</td><td><code>{_esc(row['run_id'])}</code></td><td>{_esc(row['started_at'])}</td>"
            f"<td>{_esc(row['trigger'])}</td><td>{_esc(row['mode'])}</td><td>{_esc(row['status'])}</td>"
            f"<td>{_esc(row['proposals_created'])}</td><td>{_esc(row['proposals_applied'])}</td>"
            f"<td>{_esc(row['proposals_rejected'])}</td><td>{_esc(row['completed_at'])}</td></tr>"
        )
    parts.append("</table>")
    if not run:
        parts.append("<p>No Dream run found.</p></body></html>")
        output.write_text("".join(parts), encoding="utf-8")
        return

    summary = run.get("summary") or {}
    errors = summary.get("errors") or []
    err_counts = Counter((e.get("stage"), e.get("error")) for e in errors if isinstance(e, dict))
    parts.append(f"""<h2>Selected run: <code>{_esc(run['run_id'])}</code></h2><div class="panel">
<div class="meta"><span>trigger=<b>{_esc(run.get('trigger'))}</b></span><span>mode=<b>{_esc(run.get('mode'))}</b></span>
<span>status=<b>{_esc(run.get('status'))}</b></span><span>started={_esc(run.get('started_at'))}</span>
<span>completed={_esc(run.get('completed_at'))}</span></div>
<div class="meta"><span>scanned={_esc(run.get('scanned_count'))}</span><span>proposals_created={_esc(run.get('proposals_created'))}</span>
<span>applied={_esc(run.get('proposals_applied'))}</span><span>rejected={_esc(run.get('proposals_rejected'))}</span>
<span>llm_calls={_esc(summary.get('llm_calls'))}</span></div>
<div class="meta"><span><b>Snapshot:</b> <code>{_esc(run.get('qdrant_snapshot_name'))}</code></span></div>
<div class="meta"><span><b>Ledger backup:</b> <code>{_esc(run.get('ledger_backup_path'))}</code></span></div>
<div class="meta"><span><b>Token usage:</b> <code>{_esc(_pretty(summary.get('token_usage') or {}))}</code></span></div>
{('<details open><summary><b>Token-budget / LLM errors (' + str(len(errors)) + ')</b></summary><pre>' + _esc(_pretty([{'stage': s, 'error': er, 'count': n} for (s, er), n in err_counts.items()])) + '</pre></details>') if errors else ''}
</div>""")

    parts.append("<h2>What this run wrote (journal)</h2>")
    if not report["journal"]:
        parts.append("<p>(none)</p>")
    for row in report["journal"]:
        fields = row.get("fields") or {}
        payload = row.get("current") or {}
        insert_payload = row.get("insert_payload") or {}
        current_text = _memory_text(payload) if payload else ""
        current_block = (
            '<div class="text-block"><b>Current target text:</b><br>'
            + _esc(current_text) + '</div>'
        ) if current_text else ''
        fields_block = (
            '<div class="meta"><span><b>Patch fields:</b> <code>'
            + _esc(_pretty(fields)) + '</code></span></div>'
        ) if fields and row['op_type'] != 'INDEX_WRITE' else ''
        insert_block = (
            '<div class="meta"><span><b>Inserted:</b> origin=' + _esc(insert_payload.get('origin'))
            + ' dream_kind=' + _esc(insert_payload.get('dream_kind'))
            + ' hash=' + _esc(insert_payload.get('hash')) + '</span></div>'
        ) if row['op_type'] == 'QDRANT_INSERT' else ''
        index_block = (
            '<div class="meta"><span><b>Index path:</b> <code>'
            + _esc(insert_payload.get('path')) + '</code></span></div>'
        ) if row['op_type'] == 'INDEX_WRITE' else ''
        parts.append(f"""<div class="panel"><div class="memory-head"><strong>seq {_esc(row['seq'])} / {_esc(row['op_type'])}</strong>
          <span class="badge">{_esc(row['status'])}</span><code>{_esc(row['target_memory_id'])}</code></div>
          <div class="meta"><span>proposal: <code>{_esc(row.get('proposal_id'))}</code></span><span>applied: {_esc(row.get('applied_at'))}</span></div>
          {current_block}
          {fields_block}
          {insert_block}
          {index_block}
          <details><summary>Raw journal row (before/after)</summary><pre>{_esc(_pretty(row))}</pre></details>
        </div>""")

    parts.append("<h2>Dream artifacts and their parents</h2>")
    if not report["artifacts"]:
        parts.append("<p><em>No Dream artifacts were committed by this run.</em></p>")
    for item in report["artifacts"]:
        row = item["row"]
        parts.append("<h3>Artifact</h3>")
        parts.append(f"""<div class="panel"><div class="meta"><span>kind=<b>{_esc(row['dream_kind'])}</b></span>
          <span>state=<b>{_esc(row['dream_state'])}</b></span><span>confidence=<b>{_esc(row['confidence'])}</b></span>
          <span>source_memory_count=<b>{_esc(row['source_memory_count'])}</b></span>
          <span>source_session_count=<b>{_esc(row['source_session_count'])}</b></span>
          <span>char_count=<b>{_esc(row['char_count'])}</b></span></div>
          <div class="meta"><span>proposal=<code>{_esc(row['dream_proposal_id'])}</code></span><span>hash=<code>{_esc(row['text_hash'])}</code></span></div>
          <details><summary>Raw dream_artifacts row</summary><pre>{_esc(_pretty(row))}</pre></details></div>""")
        parts.append(_memory_card(item["memory"], title="ARTIFACT RESULT").replace("memory-card", "memory-card artifact"))
        parts.append(f"<h3>Parents feeding this artifact ({len(item['parents'])})</h3>")
        if not item["parents"]:
            parts.append("<p><em>No lineage rows found for this artifact.</em></p>")
        for n, parent in enumerate(item["parents"], 1):
            link = parent["link"]
            parts.append(f"""<div class="panel small"><b>Parent {n}</b> · relation=<b>{_esc(link['relation'])}</b>
              · session=<code>{_esc(link['parent_session_id'])}</code>
              · event_range=<code>{_esc(link['parent_event_start'])}..{_esc(link['parent_event_end'])}</code>
              · machine=<code>{_esc(link['parent_owner_machine_id'])}</code></div>""")
            parts.append(_memory_card(parent["memory"], title=f"PARENT {n}").replace("memory-card", "memory-card parent"))

    parts.append("<h2>Applied proposals for selected run</h2>")
    if not report["applied_proposals"]:
        parts.append("<p>(none)</p>")
    for prop in report["applied_proposals"]:
        parts.append(_proposal_card(prop))

    if args.all_proposals:
        parts.append("<h2>All proposals for selected run</h2>")
        for prop in report["proposals"]:
            parts.append(_proposal_card(prop))

    if report.get("focus_proposal"):
        parts.append("<h2>Focus proposal</h2>")
        parts.append(_proposal_card(report["focus_proposal"]))

    if report.get("focus_target"):
        target = report["focus_target"]
        parts.append(f"<h2>Focus target: <code>{_esc(target['id'])}</code></h2>")
        parts.append(_memory_card(target["memory"], title="TARGET"))
        for n, item in enumerate(target["parents"], 1):
            parts.append(_memory_card(item["memory"], title=f"PARENT {n}").replace("memory-card", "memory-card parent"))
        for n, item in enumerate(target["children"], 1):
            parts.append(_memory_card(item["memory"], title=f"CHILD {n}").replace("memory-card", "memory-card artifact"))
        if target["proposals"]:
            parts.append("<h3>Proposals touching this target</h3>")
            for prop in target["proposals"]:
                parts.append(_proposal_card(prop))

    orientation = report.get("orientation")
    if orientation:
        idx = orientation.get("index") or {}
        parts.append(f"<h2>Orientation index</h2><div class=\"panel\"><div class=\"meta\"><span>path=<code>{_esc(orientation['path'])}</code></span></div>")
        parts.append(f"<div class=\"meta\"><span>generator=<b>{_esc(idx.get('generator'))}</b></span><span>generated_at={_esc(idx.get('generated_at'))}</span><span>run=<code>{_esc(idx.get('dream_run_id'))}</code></span></div>")
        parts.append(f"<details open><summary>Raw orientation JSON</summary><pre>{_esc(_pretty(idx))}</pre></details>")
        parts.append("</div>")

    parts.append("</body></html>")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("".join(parts), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only human review of Dream results")
    parser.add_argument("--data-dir", default=None, help="Adapter data dir (default ~/.mem0/vscode-copilot-plugin)")
    parser.add_argument("--shared-dir", default=None, help="Shared dir (default <data-dir>/../shared)")
    parser.add_argument("--user-id", default=None)
    parser.add_argument("--qdrant", default=None, help="Qdrant base URL")
    parser.add_argument("--collection", default=None, help="Qdrant collection")
    parser.add_argument("--run", default=None, help="Run ID (default: latest)")
    parser.add_argument("--target", default=None, help="Show one memory ID with its parents/children/proposals")
    parser.add_argument("--proposal", default=None, help="Show one proposal ID")
    parser.add_argument("--all-proposals", action="store_true", help="Include every proposal in the selected run")
    parser.add_argument("--recent", type=int, default=10)
    parser.add_argument("--html", default=None, help="Also write a self-contained HTML report")
    parser.add_argument("--open", action="store_true", help="Open --html in the default browser")
    args = parser.parse_args(argv)
    ctx = _discover_context(args)
    con = _connect(ctx["ledger_path"])
    try:
        report = _load_report(con, ctx, args)
    finally:
        con.close()
    _print_run(report, args)
    if args.html:
        output = Path(args.html)
        if not output.is_absolute():
            output = Path.cwd() / output
        _write_html(report, args, output)
        _print(f"\nHTML report written: {output}")
        if args.open:
            webbrowser.open(output.as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
