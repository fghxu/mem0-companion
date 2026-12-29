#!/usr/bin/env python3
"""Print Dream token usage for one run or for a date range.

Reads the Dream ledger read-only and (when available) the Dream JSONL log for
per-call ``llm_usage`` events written by the current pipeline. Older runs only
record run-level totals in the ledger and ``llm_call`` events without token
counts; for those the report prints the exact run totals and call counts by
stage and marks per-task tokens as unavailable.

Run one Dream run:
    python scripts/dream_token_usage.py dream-20261228T110958Z-ce074e

Date range (inclusive; default is today, local time):
    python scripts/dream_token_usage.py --last_n_dates 7
    python scripts/dream_token_usage.py --startDate 2026/12/01 --endDate 2026/12/29
    python scripts/dream_token_usage.py --startDate 2026/12/01 --outputfile out/tokens.txt

Date-range reports are written to scripts/output/token_usage_{start}_{end}.txt
unless --outputfile is given, and are also printed to the console.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any


DEFAULT_LEDGER = Path.home() / ".mem0" / "shared" / "memory-ledger.db"
DEFAULT_LOG = Path.home() / ".mem0" / "shared" / "dream" / "logs" / "dream.jsonl"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "output"

TASK_LABELS = {
    "2B.transcript": "2B transcript verification",
    "2B.recall": "2B recall verification",
    "2B.triage": "2B cluster triage",
    "2C.reask": "2C triage re-ask",
    "3.consolidate": "3 consolidation",
    "4.reflect": "4 reflection",
    "5.synthesis": "5 synthesis",
    "5.refresh": "5 stale refresh",
    "6.procedure": "6 procedure",
    "7A.categories": "7A categories",
    "7B.orientation": "7B orientation",
}

LEGACY_STAGE_LABELS = {
    "2B": "2B verification / recall / triage",
    "2C": "2C triage re-ask",
    "3": "3 consolidation",
    "4": "4 reflection",
    "5": "5 synthesis / refresh",
    "6": "6 procedure",
    "7A": "7A categories",
    "7B": "7B orientation",
}

TASK_ORDER = list(TASK_LABELS)
LEGACY_STAGE_ORDER = list(LEGACY_STAGE_LABELS)


def _parse_date(text: str) -> date:
    value = str(text or "").strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(
        f"invalid date {text!r}; expected YYYY/MM/DD (for example 2026/12/01) or YYYY-MM-DD"
    )


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("run_id", nargs="?", help="Dream run ID (for example dream-20261228T110958Z-ce074e)")
    parser.add_argument("--run-id", dest="run_id_option", help="Dream run ID")
    parser.add_argument(
        "-last_n_dates", "--last_n_dates", "--last-n-dates", dest="last_n_dates", type=int,
        help="Include the last N calendar days ending today (or --endDate when also given)",
    )
    parser.add_argument(
        "-startDate", "--startDate", "--start-date", dest="start_date", type=_parse_date,
        help="First date to include, inclusive (YYYY/MM/DD)",
    )
    parser.add_argument(
        "-endDate", "--endDate", "--end-date", "-end_date", "--end_date", dest="end_date", type=_parse_date,
        help="Last date to include, inclusive (YYYY/MM/DD); defaults to today",
    )
    parser.add_argument(
        "-outputfile", "--outputfile", "--output-file", dest="outputfile", type=Path,
        help="File path for the report; date-range default is scripts/output/token_usage_{start}_{end}.txt",
    )
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER, help="Path to memory-ledger.db")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG, help="Path to dream.jsonl")
    parser.add_argument("--json", action="store_true", help="Print a JSON object instead of a text report")
    args = parser.parse_args()
    args.run_id = args.run_id_option or args.run_id
    if args.run_id and (args.start_date or args.end_date or args.last_n_dates is not None):
        parser.error("a Dream run ID cannot be combined with --startDate, --endDate, or --last_n_dates")
    if args.start_date and args.last_n_dates is not None:
        parser.error("use either --startDate or --last_n_dates, not both")
    if args.last_n_dates is not None and args.last_n_dates < 1:
        parser.error("--last_n_dates must be a positive integer")
    if args.end_date and not args.start_date and args.last_n_dates is None:
        parser.error("--endDate requires --startDate or --last_n_dates")
    if not args.run_id:
        if args.start_date:
            start_date = args.start_date
            end_date = args.end_date or _local_today()
        elif args.last_n_dates is not None:
            end_date = args.end_date or _local_today()
            start_date = end_date - timedelta(days=args.last_n_dates - 1)
        else:
            start_date = args.end_date or _local_today()
            end_date = args.end_date or _local_today()
        if start_date > end_date:
            parser.error(f"start date {start_date.isoformat()} is after end date {end_date.isoformat()}")
        args.start_date = start_date
        args.end_date = end_date
    return args


def _local_today() -> date:
    return datetime.now().astimezone().date()


def _local_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().date()


def _start_time_local(value: Any) -> str:
    if not value:
        return "n/a"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise SystemExit(f"Dream ledger not found: {path}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _load_run(con: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    rows = con.execute("SELECT * FROM dream_runs WHERE run_id=?", (run_id,)).fetchall()
    if not rows:
        raise SystemExit(f"Dream run not found in ledger: {run_id}")
    if len(rows) > 1:
        raise SystemExit(f"Dream run ID is not unique in ledger: {run_id} ({len(rows)} rows)")
    return dict(rows[0])


def _load_runs_in_range(con: sqlite3.Connection, start_date: date, end_date: date) -> list[dict[str, Any]]:
    rows = con.execute("SELECT * FROM dream_runs ORDER BY started_at").fetchall()
    selected: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        local = _local_date(item.get("started_at"))
        if local is not None and start_date <= local <= end_date:
            selected.append(item)
    return selected


def _load_events(log_path: Path, run_ids: set[str]) -> dict[str, list[dict[str, Any]]]:
    events: dict[str, list[dict[str, Any]]] = {run_id: [] for run_id in run_ids}
    if not log_path.is_file() or not run_ids:
        return events
    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"run_id"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            run_id = str(row.get("run_id") or "")
            if run_id in events:
                events[run_id].append(row)
    return events


def _summary_json(run: dict[str, Any]) -> dict[str, Any]:
    raw = run.get("summary_json")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _task_sort_key(prompt_key: str, stage: str) -> tuple[int, str]:
    key = prompt_key or stage
    if key in TASK_ORDER:
        return (TASK_ORDER.index(key), key)
    if stage in LEGACY_STAGE_ORDER:
        return (LEGACY_STAGE_ORDER.index(stage), stage)
    return (len(TASK_ORDER), key)


def _fmt(value: int | None) -> str:
    return "n/a" if value is None else f"{value:,}"


def _share(value: int | None, total: int) -> str:
    if value is None or total <= 0:
        return "n/a"
    return f"{100.0 * value / total:.1f}%"


def _collect_usage(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Return (usage rows, call-only rows, exact_usage_available)."""
    usage_events = [event for event in events if event.get("event") == "llm_usage"]
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    if usage_events:
        for event in usage_events:
            stage = str(event.get("stage") or "")
            prompt_key = str(event.get("prompt_key") or "")
            tier = str(event.get("tier") or "")
            row = rows.setdefault(
                (stage, prompt_key, tier),
                {
                    "stage": stage,
                    "prompt_key": prompt_key,
                    "tier": tier,
                    "calls": 0,
                    "input": 0,
                    "output": 0,
                },
            )
            row["calls"] += 1
            row["input"] += _int(event.get("input_tokens"))
            row["output"] += _int(event.get("output_tokens"))
        return list(rows.values()), [], True

    call_events = [event for event in events if event.get("event") == "llm_call"]
    if call_events:
        calls: dict[tuple[str, str], dict[str, Any]] = {}
        for event in call_events:
            stage = str(event.get("stage") or "")
            tier = str(event.get("tier") or "")
            row = calls.setdefault(
                (stage, tier),
                {"stage": stage, "prompt_key": "", "tier": tier, "calls": 0},
            )
            row["calls"] += 1
        return [], list(calls.values()), False
    return [], [], False


def _telemetry_calls(summary: dict[str, Any]) -> list[dict[str, Any]]:
    telemetry = summary.get("telemetry") if isinstance(summary, dict) else None
    if not isinstance(telemetry, dict):
        return []
    prompt_calls = telemetry.get("prompt_calls")
    if isinstance(prompt_calls, dict) and prompt_calls:
        rows = []
        for prompt_key, count in prompt_calls.items():
            key = str(prompt_key)
            stage = key.split(".", 1)[0]
            rows.append({"stage": stage, "prompt_key": key, "tier": "", "calls": _int(count)})
        return rows
    stage_calls = telemetry.get("stage_calls")
    if isinstance(stage_calls, dict) and stage_calls:
        return [
            {"stage": str(stage), "prompt_key": "", "tier": "", "calls": _int(count)}
            for stage, count in stage_calls.items()
        ]
    return []


def _event_counts(events: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(str(event.get("event") or "") for event in events)
    return {
        "llm_usage": int(counts.get("llm_usage", 0)),
        "llm_call": int(counts.get("llm_call", 0)),
        "token-budget": int(counts.get("token-budget", 0)),
        "llm_error": int(counts.get("llm_error", 0)),
        "llm_output_over_cap": int(counts.get("llm_output_over_cap", 0)),
        "llm_tier_disabled": int(counts.get("llm_tier_disabled", 0)),
    }


def _build_report(run: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    summary = _summary_json(run)
    token_usage = summary.get("token_usage") if isinstance(summary.get("token_usage"), dict) else {}
    row_fast_in = _int(run.get("fast_input_tokens"))
    row_fast_out = _int(run.get("fast_output_tokens"))
    row_smart_in = _int(run.get("smart_input_tokens"))
    row_smart_out = _int(run.get("smart_output_tokens"))

    ledger_in = _int(token_usage.get("input")) or (row_fast_in + row_smart_in)
    ledger_out = _int(token_usage.get("output")) or (row_fast_out + row_smart_out)
    smart_input_known = (
        "smart_input" in token_usage
        or row_smart_in > 0
        or _int(token_usage.get("smart_input")) > 0
    )
    ledger_smart_in = _int(token_usage.get("smart_input")) or row_smart_in

    usage_rows, call_rows, exact = _collect_usage(events)
    event_counts = _event_counts(events)
    event_in = sum(row["input"] for row in usage_rows) if exact else 0
    event_out = sum(row["output"] for row in usage_rows) if exact else 0

    if ledger_in or ledger_out:
        total_in, total_out = ledger_in, ledger_out
        source = "ledger"
    elif exact:
        total_in, total_out = event_in, event_out
        source = "dream.jsonl llm_usage events (run has no ledger summary yet)"
    else:
        total_in, total_out = 0, 0
        source = "none"
    total = total_in + total_out

    if exact:
        tasks = []
        for row in sorted(
            usage_rows,
            key=lambda item: (*_task_sort_key(item.get("prompt_key") or "", item.get("stage") or ""), item.get("tier") or ""),
        ):
            row_total = row["input"] + row["output"]
            key = row.get("prompt_key") or row.get("stage") or ""
            stage = row.get("stage") or ""
            label = TASK_LABELS.get(key) or LEGACY_STAGE_LABELS.get(stage, key or "unknown")
            tasks.append({
                "task": key,
                "label": label,
                "stage": stage,
                "prompt_key": row.get("prompt_key") or "",
                "tier": row.get("tier") or "",
                "calls": row["calls"],
                "input": row["input"],
                "output": row["output"],
                "total": row_total,
                "share": (row_total / total) if total else None,
            })
    else:
        if not call_rows:
            call_rows = _telemetry_calls(summary)
        total_calls = sum(row["calls"] for row in call_rows)
        tasks = []
        for row in sorted(
            call_rows,
            key=lambda item: (*_task_sort_key(item.get("prompt_key") or "", item.get("stage") or ""), item.get("tier") or ""),
        ):
            stage = row.get("stage") or ""
            key = row.get("prompt_key") or stage
            label = TASK_LABELS.get(key) or LEGACY_STAGE_LABELS.get(stage, key or "unknown")
            tasks.append({
                "task": key,
                "label": label,
                "stage": stage,
                "prompt_key": row.get("prompt_key") or "",
                "tier": row.get("tier") or "",
                "calls": row["calls"],
                "input": None,
                "output": None,
                "total": None,
                "call_share": (row["calls"] / total_calls) if total_calls else None,
            })

    tiers: list[dict[str, Any]] = []
    if exact:
        tier_map: dict[str, dict[str, int]] = {}
        for row in usage_rows:
            tier = row.get("tier") or "unknown"
            item = tier_map.setdefault(tier, {"calls": 0, "input": 0, "output": 0})
            item["calls"] += row["calls"]
            item["input"] += row["input"]
            item["output"] += row["output"]
        for tier in sorted(tier_map):
            item = tier_map[tier]
            tiers.append({
                "tier": tier,
                "calls": item["calls"],
                "input": item["input"],
                "output": item["output"],
                "total": item["input"] + item["output"],
            })
    else:
        tier_calls = Counter(str(event.get("tier") or "") for event in events if event.get("event") == "llm_call")
        derived_fast_in = (
            max(0, ledger_in - ledger_smart_in)
            if ledger_in and smart_input_known
            else None
        )
        row_has_output = bool(row_fast_out or row_smart_out)
        tiers = [
            {
                "tier": "fast",
                "calls": int(tier_calls.get("fast", 0)),
                "input": derived_fast_in,
                "output": row_fast_out if row_has_output else None,
                "total": None,
            },
            {
                "tier": "smart",
                "calls": int(tier_calls.get("smart", 0)),
                "input": ledger_smart_in if (ledger_in and smart_input_known) else None,
                "output": row_smart_out if row_has_output else None,
                "total": None,
            },
        ]

    if exact and not ledger_in:
        fast_in = sum(row["input"] for row in usage_rows if row.get("tier") == "fast")
        smart_in = sum(row["input"] for row in usage_rows if row.get("tier") == "smart")
        fast_input = fast_in if fast_in else None
        smart_input = smart_in if smart_in else None
    elif ledger_in and smart_input_known:
        smart_input = ledger_smart_in
        fast_input = max(0, ledger_in - ledger_smart_in)
    else:
        fast_input = None
        smart_input = None

    return {
        "run_id": run.get("run_id"),
        "status": run.get("status"),
        "mode": run.get("mode"),
        "trigger": run.get("trigger"),
        "pipeline_version": run.get("pipeline_version"),
        "prompt_version": run.get("prompt_version"),
        "fast_model": run.get("fast_model") or "",
        "smart_model": run.get("smart_model") or "",
        "started_at": run.get("started_at"),
        "started_local": _start_time_local(run.get("started_at")),
        "completed_at": run.get("completed_at"),
        "llm_calls": int(sum(row["calls"] for row in usage_rows)) if exact else (
            sum(row["calls"] for row in tasks) if tasks else _int(summary.get("llm_calls"))
        ),
        "input_tokens": total_in,
        "output_tokens": total_out,
        "total_tokens": total,
        "smart_input_tokens": smart_input,
        "fast_input_tokens": fast_input,
        "ledger_input_tokens": ledger_in or None,
        "ledger_output_tokens": ledger_out or None,
        "event_input_tokens": event_in if exact else None,
        "event_output_tokens": event_out if exact else None,
        "source": source,
        "exact_per_task": exact,
        "tiers": tiers,
        "tasks": tasks,
        "events": event_counts,
        "log_note": (
            "per-call llm_usage events found; task tokens are exact provider usage"
            if exact
            else "legacy run: per-call token usage was not logged; only run totals and call counts are available"
        ),
    }


def _render_single_text(
    report: dict[str, Any], ledger: Path, log: Path, *,
    include_title: bool = True, include_notes: bool = True,
) -> str:
    lines: list[str] = []
    if include_title:
        lines.append(f"Dream token usage: {report['run_id']}")
        lines.append("=" * (18 + len(str(report["run_id"]))))
    lines.append(f"Status     : {report['status']}   Mode: {report['mode']}   Trigger: {report['trigger']}")
    lines.append(
        f"Pipeline   : {report['pipeline_version']}   Prompt: {report['prompt_version']}   "
        f"Models: fast={report['fast_model'] or 'n/a'} smart={report['smart_model'] or 'n/a'}"
    )
    lines.append(
        f"Start time : {report.get('started_local') or 'n/a'} (local)   "
        f"UTC: {report['started_at'] or 'n/a'}   Completed: {report['completed_at'] or 'n/a'}"
    )
    lines.append("")
    lines.append("Summary")
    lines.append("-------")
    lines.append(f"LLM calls         : {_fmt(report['llm_calls'])}")
    lines.append(f"Input tokens      : {_fmt(report['input_tokens'])}")
    lines.append(f"Output tokens     : {_fmt(report['output_tokens'])}")
    lines.append(f"Total (in + out)  : {_fmt(report['total_tokens'])}")
    if report["total_tokens"]:
        lines.append(f"Input share       : {_share(report['input_tokens'], report['total_tokens'])}")
        lines.append(f"Output share      : {_share(report['output_tokens'], report['total_tokens'])}")
    if report["fast_input_tokens"] is not None:
        lines.append(f"Fast-tier input   : {_fmt(report['fast_input_tokens'])}")
    if report["smart_input_tokens"] is not None:
        lines.append(f"Smart-tier input  : {_fmt(report['smart_input_tokens'])}")
    lines.append(f"Data source       : {report['source']}")
    lines.append(
        "Task detail       : "
        + ("exact per-call usage" if report["exact_per_task"] else "legacy call counts only (per-call tokens not logged)")
    )
    if report["event_input_tokens"] is not None and report["ledger_input_tokens"] is not None:
        if (
            report["event_input_tokens"] != report["ledger_input_tokens"]
            or report["event_output_tokens"] != report["ledger_output_tokens"]
        ):
            lines.append(
                "Event total        : "
                f"{_fmt(report['event_input_tokens'])} in / {_fmt(report['event_output_tokens'])} out "
                "(differs from ledger; retries or failed attempts may not emit llm_usage)"
            )
    lines.append("")
    lines.append("By tier")
    lines.append("-------")
    if report["tiers"]:
        header = f"{'Tier':<8} {'Calls':>8} {'Input':>14} {'Output':>14} {'Total':>14}"
        lines.append(header)
        lines.append("-" * len(header))
        for item in report["tiers"]:
            lines.append(
                f"{item['tier']:<8} {_fmt(item['calls']):>8} {_fmt(item['input']):>14} "
                f"{_fmt(item['output']):>14} {_fmt(item['total']):>14}"
            )
    else:
        lines.append("No per-tier token data available.")

    lines.append("")
    lines.append("By task")
    lines.append("-------")
    if report["exact_per_task"] and report["tasks"]:
        header = (
            f"{'Task':<44} {'Tier':<6} {'Calls':>7} {'Input':>14} "
            f"{'Output':>14} {'Total':>14} {'Share':>7}"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for item in report["tasks"]:
            lines.append(
                f"{item['label']:<44} {item['tier']:<6} {_fmt(item['calls']):>7} "
                f"{_fmt(item['input']):>14} {_fmt(item['output']):>14} "
                f"{_fmt(item['total']):>14} {_share(item['total'], report['total_tokens']):>7}"
            )
        lines.append("-" * len(header))
        task_total = sum(item["total"] for item in report["tasks"])
        lines.append(
            f"{'TOTAL':<44} {'':<6} {_fmt(sum(i['calls'] for i in report['tasks'])):>7} "
            f"{_fmt(sum(i['input'] for i in report['tasks'])):>14} "
            f"{_fmt(sum(i['output'] for i in report['tasks'])):>14} "
            f"{_fmt(task_total):>14} {_share(task_total, report['total_tokens']):>7}"
        )
    elif report["tasks"]:
        header = f"{'Task':<44} {'Tier':<6} {'Calls':>8} {'Call share':>10}"
        lines.append(header)
        lines.append("-" * len(header))
        total_calls = sum(item["calls"] for item in report["tasks"])
        for item in report["tasks"]:
            call_share = item.get("call_share")
            text = f"{100.0 * call_share:.1f}%" if call_share is not None else "n/a"
            lines.append(f"{item['label']:<44} {item['tier']:<6} {_fmt(item['calls']):>8} {text:>10}")
        lines.append("-" * len(header))
        lines.append(f"{'TOTAL':<44} {'':<6} {_fmt(total_calls):>8} {'100.0%':>10}")
    else:
        lines.append("No LLM call events found for this run.")

    if include_notes:
        lines.append("")
        lines.append("Notes")
        lines.append("-----")
        lines.append(f"- {report['log_note']}")
        counts = report["events"]
        lines.append(
            f"- Log events: llm_usage={counts['llm_usage']} llm_call={counts['llm_call']} "
            f"token-budget={counts['token-budget']} llm_error={counts['llm_error']} "
            f"llm_output_over_cap={counts['llm_output_over_cap']}"
        )
        lines.append(f"- Ledger: {ledger}")
        lines.append(f"- Log:    {log}")
        if report["status"] == "RUNNING":
            lines.append("- Run is still RUNNING; totals reflect what has been recorded so far.")
    return "\n".join(lines)


def _aggregate_exact_tasks(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for report in reports:
        for item in report.get("tasks") or []:
            if item.get("input") is None:
                continue
            key = (
                str(item.get("stage") or ""),
                str(item.get("task") or ""),
                str(item.get("tier") or ""),
            )
            row = rows.get(key)
            if row is None:
                row = {
                    "task": str(item.get("task") or ""),
                    "label": str(item.get("label") or ""),
                    "stage": str(item.get("stage") or ""),
                    "prompt_key": str(item.get("prompt_key") or ""),
                    "tier": str(item.get("tier") or ""),
                    "calls": 0,
                    "input": 0,
                    "output": 0,
                    "total": 0,
                }
                rows[key] = row
            row["calls"] += int(item.get("calls") or 0)
            row["input"] += int(item.get("input") or 0)
            row["output"] += int(item.get("output") or 0)
            row["total"] += int(item.get("total") or 0)
    return sorted(
        rows.values(),
        key=lambda item: (*_task_sort_key(item.get("prompt_key") or "", item.get("stage") or ""), item.get("tier") or ""),
    )


def _aggregate_legacy_tasks(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for report in reports:
        for item in report.get("tasks") or []:
            key = (
                str(item.get("stage") or ""),
                str(item.get("prompt_key") or ""),
                str(item.get("tier") or ""),
            )
            row = rows.get(key)
            if row is None:
                row = {
                    "task": str(item.get("task") or ""),
                    "label": str(item.get("label") or ""),
                    "stage": str(item.get("stage") or ""),
                    "prompt_key": str(item.get("prompt_key") or ""),
                    "tier": str(item.get("tier") or ""),
                    "calls": 0,
                }
                rows[key] = row
            row["calls"] += int(item.get("calls") or 0)
    ordered = sorted(
        rows.values(),
        key=lambda item: (*_task_sort_key(item.get("prompt_key") or "", item.get("stage") or ""), item.get("tier") or ""),
    )
    total_calls = sum(item["calls"] for item in ordered)
    for item in ordered:
        item["call_share"] = (item["calls"] / total_calls) if total_calls else None
    return ordered


def _build_range_report(
    runs: list[dict[str, Any]],
    events_by_run: dict[str, list[dict[str, Any]]],
    start_date: date,
    end_date: date,
) -> dict[str, Any]:
    reports = [
        _build_report(run, events_by_run.get(str(run.get("run_id")), []))
        for run in runs
    ]
    by_date: dict[date, list[dict[str, Any]]] = {}
    for run, report in zip(runs, reports):
        local = _local_date(run.get("started_at"))
        if local is not None:
            by_date.setdefault(local, []).append(report)

    dates: list[dict[str, Any]] = []
    for day in sorted(by_date):
        day_reports = by_date[day]
        exact_reports = [item for item in day_reports if item["exact_per_task"]]
        legacy_reports = [item for item in day_reports if not item["exact_per_task"]]
        summary = {
            "runs": len(day_reports),
            "llm_calls": sum(item["llm_calls"] for item in day_reports),
            "input_tokens": sum(item["input_tokens"] for item in day_reports),
            "output_tokens": sum(item["output_tokens"] for item in day_reports),
            "total_tokens": sum(item["total_tokens"] for item in day_reports),
        }
        dates.append({
            "date": day.isoformat(),
            "summary": summary,
            "runs": [
                {
                    "run_id": item["run_id"],
                    "status": item["status"],
                    "mode": item["mode"],
                    "trigger": item["trigger"],
                    "started_at": item["started_at"],
                    "started_local": item.get("started_local") or "n/a",
                    "completed_at": item["completed_at"],
                    "llm_calls": item["llm_calls"],
                    "input_tokens": item["input_tokens"],
                    "output_tokens": item["output_tokens"],
                    "total_tokens": item["total_tokens"],
                    "exact_per_task": item["exact_per_task"],
                    "source": item["source"],
                }
                for item in day_reports
            ],
            "exact_run_count": len(exact_reports),
            "legacy_run_count": len(legacy_reports),
            "exact_tasks": _aggregate_exact_tasks(exact_reports),
            "legacy_tasks": _aggregate_legacy_tasks(legacy_reports),
        })

    totals = {
        "runs": len(reports),
        "llm_calls": sum(item["llm_calls"] for item in reports),
        "input_tokens": sum(item["input_tokens"] for item in reports),
        "output_tokens": sum(item["output_tokens"] for item in reports),
        "total_tokens": sum(item["total_tokens"] for item in reports),
    }
    return {
        "mode": "range",
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "summary": totals,
        "dates": dates,
        "run_reports": reports,
    }


def _render_range_text(report: dict[str, Any], ledger: Path, log: Path, output_path: Path) -> str:
    lines: list[str] = []
    lines.append("Dream token usage report")
    lines.append("========================")
    lines.append(
        f"Range          : {report['start_date']} to {report['end_date']} "
        "(local dates; runs grouped by started_at date)"
    )
    lines.append("")
    lines.append("Summary")
    lines.append("-------")
    summary = report["summary"]
    lines.append(f"Runs              : {_fmt(summary['runs'])}")
    lines.append(f"LLM calls         : {_fmt(summary['llm_calls'])}")
    lines.append(f"Input tokens      : {_fmt(summary['input_tokens'])}")
    lines.append(f"Output tokens     : {_fmt(summary['output_tokens'])}")
    lines.append(f"Total (in + out)  : {_fmt(summary['total_tokens'])}")
    if summary["total_tokens"]:
        lines.append(f"Input share       : {_share(summary['input_tokens'], summary['total_tokens'])}")
        lines.append(f"Output share      : {_share(summary['output_tokens'], summary['total_tokens'])}")
    lines.append("")
    lines.append("By date")
    lines.append("-------")
    if report["dates"]:
        header = (
            f"{'Date':<12} {'Runs':>5} {'LLM calls':>10} {'Input':>14} "
            f"{'Output':>14} {'Total':>14} {'Share':>7}"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for item in report["dates"]:
            day = item["summary"]
            lines.append(
                f"{item['date']:<12} {_fmt(day['runs']):>5} {_fmt(day['llm_calls']):>10} "
                f"{_fmt(day['input_tokens']):>14} {_fmt(day['output_tokens']):>14} "
                f"{_fmt(day['total_tokens']):>14} {_share(day['total_tokens'], summary['total_tokens']):>7}"
            )
        lines.append("-" * len(header))
        lines.append(
            f"{'TOTAL':<12} {_fmt(summary['runs']):>5} {_fmt(summary['llm_calls']):>10} "
            f"{_fmt(summary['input_tokens']):>14} {_fmt(summary['output_tokens']):>14} "
            f"{_fmt(summary['total_tokens']):>14} {_share(summary['total_tokens'], summary['total_tokens']):>7}"
        )
    else:
        lines.append(f"No Dream runs found between {report['start_date']} and {report['end_date']}.")

    for item in report["dates"]:
        lines.append("")
        lines.append(item["date"])
        lines.append("=" * len(item["date"]))
        day = item["summary"]
        lines.append(
            f"Runs: {_fmt(day['runs'])}   LLM calls: {_fmt(day['llm_calls'])}   "
            f"Input: {_fmt(day['input_tokens'])}   Output: {_fmt(day['output_tokens'])}   "
            f"Total: {_fmt(day['total_tokens'])}"
        )
        lines.append("")
        lines.append("Runs")
        lines.append("----")
        header = (
            f"{'Run ID':<32} {'Start (local)':<19} {'Status':<10} {'Mode':<7} {'Calls':>7} "
            f"{'Input':>14} {'Output':>14} {'Total':>14}  Task data"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for run in item["runs"]:
            task_data = "exact" if run["exact_per_task"] else "totals only"
            lines.append(
                f"{str(run['run_id']):<32} {str(run.get('started_local') or 'n/a'):<19} "
                f"{str(run['status'] or ''):<10} {str(run['mode'] or ''):<7} "
                f"{_fmt(run['llm_calls']):>7} {_fmt(run['input_tokens']):>14} "
                f"{_fmt(run['output_tokens']):>14} {_fmt(run['total_tokens']):>14}  {task_data}"
            )

        if item["exact_tasks"]:
            lines.append("")
            title = (
                f"By task (exact per-call usage; {item['exact_run_count']} of "
                f"{day['runs']} run(s) on this date)"
            )
            lines.append(title)
            lines.append("-" * len(title))
            header = (
                f"{'Task':<44} {'Tier':<6} {'Calls':>7} {'Input':>14} "
                f"{'Output':>14} {'Total':>14} {'Share':>7}"
            )
            lines.append(header)
            lines.append("-" * len(header))
            for row in item["exact_tasks"]:
                lines.append(
                    f"{row['label']:<44} {row['tier']:<6} {_fmt(row['calls']):>7} "
                    f"{_fmt(row['input']):>14} {_fmt(row['output']):>14} "
                    f"{_fmt(row['total']):>14} {_share(row['total'], day['total_tokens']):>7}"
                )
            lines.append("-" * len(header))
            exact_total = sum(row["total"] for row in item["exact_tasks"])
            lines.append(
                f"{'TOTAL':<44} {'':<6} {_fmt(sum(row['calls'] for row in item['exact_tasks'])):>7} "
                f"{_fmt(sum(row['input'] for row in item['exact_tasks'])):>14} "
                f"{_fmt(sum(row['output'] for row in item['exact_tasks'])):>14} "
                f"{_fmt(exact_total):>14} {_share(exact_total, day['total_tokens']):>7}"
            )
            if item["legacy_run_count"]:
                lines.append(
                    f"Note: {item['legacy_run_count']} legacy run(s) on this date have run totals only "
                    "and are not included in the exact per-task table."
                )

        if item["legacy_tasks"]:
            lines.append("")
            title = (
                f"Legacy call counts by stage ({item['legacy_run_count']} run(s); "
                "per-call tokens not logged)"
            )
            lines.append(title)
            lines.append("-" * len(title))
            header = f"{'Task':<44} {'Tier':<6} {'Calls':>8} {'Call share':>10}"
            lines.append(header)
            lines.append("-" * len(header))
            total_calls = sum(row["calls"] for row in item["legacy_tasks"])
            for row in item["legacy_tasks"]:
                call_share = row.get("call_share")
                text = f"{100.0 * call_share:.1f}%" if call_share is not None else "n/a"
                lines.append(f"{row['label']:<44} {row['tier']:<6} {_fmt(row['calls']):>8} {text:>10}")
            lines.append("-" * len(header))
            lines.append(f"{'TOTAL':<44} {'':<6} {_fmt(total_calls):>8} {'100.0%':>10}")

    run_reports = report.get("run_reports") or []
    if run_reports:
        lines.append("")
        lines.append("Per-run token usage")
        lines.append("====================")
        lines.append("Each run is broken down below in chronological order so runs can be compared.")
        for run_report in run_reports:
            lines.append("")
            title = (
                f"Run {run_report['run_id']}  "
                f"start {run_report.get('started_local') or 'n/a'}"
            )
            lines.append(title)
            lines.append("-" * len(title))
            detail = _render_single_text(
                run_report, ledger, log, include_title=False, include_notes=False,
            )
            lines.extend(detail.splitlines())

    lines.append("")
    lines.append("Notes")
    lines.append("-----")
    lines.append("- Dates use the local timezone; each run is grouped by the local date of dream_runs.started_at.")
    lines.append("- Legacy runs have run-level totals only; per-call llm_usage events are required for per-task tokens.")
    lines.append(f"- Ledger: {ledger}")
    lines.append(f"- Log:    {log}")
    if output_path is not None:
        lines.append(f"- Output file: {output_path}")
    return "\n".join(lines)


def _default_output_path(start_date: date, end_date: date) -> Path:
    name = f"token_usage_{start_date.isoformat()}_{end_date.isoformat()}.txt"
    return DEFAULT_OUTPUT_DIR / name


def _write_output(path: Path, text: str) -> Path:
    target = path.expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return target


def main() -> int:
    args = _args()
    con = _connect(args.ledger)
    try:
        if args.run_id:
            run = _load_run(con, args.run_id)
            runs: list[dict[str, Any]] = []
        else:
            runs = _load_runs_in_range(con, args.start_date, args.end_date)
            run = {}
    finally:
        con.close()

    if args.run_id:
        events_by_run = _load_events(args.log, {args.run_id})
        report = _build_report(run, events_by_run.get(args.run_id, []))
        text = (
            json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n"
            if args.json
            else _render_single_text(report, args.ledger, args.log) + "\n"
        )
        written: Path | None = None
        if args.outputfile:
            written = _write_output(args.outputfile, text)
        print(text.rstrip())
        if written is not None:
            print(f"Report written to: {written}")
        return 0

    run_ids = {str(run.get("run_id")) for run in runs}
    events_by_run = _load_events(args.log, run_ids)
    report = _build_range_report(runs, events_by_run, args.start_date, args.end_date)
    output_path = args.outputfile or _default_output_path(args.start_date, args.end_date)
    text = (
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n"
        if args.json
        else _render_range_text(report, args.ledger, args.log, output_path) + "\n"
    )
    written = _write_output(output_path, text)
    print(text.rstrip())
    print(f"Report written to: {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
