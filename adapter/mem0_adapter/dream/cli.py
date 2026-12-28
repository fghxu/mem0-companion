"""Command-line interface for the Dream worker and recovery commands."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def _config(data_dir: str | None):
    from mem0_adapter import config

    if data_dir is None:
        return config.load_config()
    data_dir_keys = {prefix + "DATA_DIR" for prefix in config.ENV_PREFIXES}
    env = {
        key: value for key, value in os.environ.items()
        if key.upper() not in data_dir_keys
    }
    env["MEM0_CODE_DATA_DIR"] = data_dir
    return config.load_config(data_dir=data_dir, env=env)


def _print(value, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(value, ensure_ascii=False, default=str))
    elif isinstance(value, str):
        print(value)
    else:
        print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    # mem0 reads this flag when it is first imported, before configure_sdk runs.
    os.environ["MEM0_TELEMETRY"] = "false"
    parser = argparse.ArgumentParser(prog="mem0_adapter dream")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "run", "status", "inspect", "rollback", "restore", "gc", "schedule", "audit-instructions"):
        command = sub.add_parser(name)
        command.add_argument("--data-dir")
        command.add_argument("--json", action="store_true")
        if name in ("run", "plan"):
            command.add_argument("--trigger", choices=("cli", "scheduled", "idle"), default="cli")
            command.add_argument("--force", action="store_true")
            command.add_argument("--orient-only", action="store_true")
            command.add_argument("--no-llm", action="store_true")
            command.add_argument("--stages")
            command.add_argument("--delay", type=float, default=0)
            command.add_argument("--limit-clusters", type=int)
        if name in ("inspect", "rollback"):
            command.add_argument("run_id")
        if name == "rollback":
            command.add_argument("--cascade", action="store_true")
            command.add_argument("--dry-run", action="store_true")
        if name == "restore":
            command.add_argument("memory_id")
        if name == "gc":
            command.add_argument("--older-than-days", type=int)
            command.add_argument("--dry-run", action="store_true")
        if name == "schedule":
            command.add_argument("--install", action="store_true")
            command.add_argument("--uninstall", action="store_true")
            command.add_argument("--status", action="store_true")
    ns = parser.parse_args(argv)
    try:
        cfg = _config(ns.data_dir)
        if ns.command in ("plan", "run"):
            if ns.delay:
                time.sleep(ns.delay)
            from mem0_adapter.dream import runctl

            result = runctl.run(
                cfg, trigger=ns.trigger, force=ns.force, orient_only=ns.orient_only,
                no_llm=ns.no_llm, stages=ns.stages, mode="plan" if ns.command == "plan" else None,
                limit_clusters=ns.limit_clusters,
            )
            _print(result, ns.json)
            return 1 if result.get("status") == "FAILED" else 0
        if ns.command == "status":
            from mem0_adapter import status
            from mem0_adapter.dream import scheduler

            report = status.status_report(
                data_dir=cfg.data_dir, schedule_status=scheduler.status(cfg),
            )
            _print({
                "ledger": report.get("ledger"),
                "dream": report.get("dream"),
                "auto_recall": report.get("auto_recall"),
            }, ns.json)
            return 0
        if ns.command == "inspect":
            from mem0_adapter import ledger

            led = ledger.open_ledger(cfg)
            try:
                run = led.con.execute("SELECT * FROM dream_runs WHERE run_id=? AND user_id=?", (ns.run_id, cfg.user_id)).fetchone()
                proposals = led.con.execute("SELECT * FROM dream_proposals WHERE run_id=? AND user_id=?", (ns.run_id, cfg.user_id)).fetchall()
                journal = led.con.execute("SELECT * FROM dream_journal WHERE run_id=? AND user_id=? ORDER BY seq", (ns.run_id, cfg.user_id)).fetchall()
                _print({"run": run, "proposals": proposals, "journal": journal}, ns.json)
            finally:
                led.close()
            return 0
        if ns.command == "rollback":
            from mem0_adapter import ledger
            from mem0_adapter.dream import committer

            led = ledger.open_ledger(cfg)
            try:
                _print(committer.rollback_run(cfg, led, ns.run_id, cascade=ns.cascade, dry_run=ns.dry_run), ns.json)
            finally:
                led.close()
            return 0
        if ns.command == "restore":
            from mem0_adapter import ledger
            from mem0_adapter.dream import committer

            led = ledger.open_ledger(cfg)
            try:
                result = committer.restore_point(cfg, ns.memory_id, led=led)
            finally:
                led.close()
            if result is not None:
                _print(result, ns.json)
                return 1
            return 0
        if ns.command == "gc":
            from mem0_adapter.dream import gc

            _print(gc.run_gc(cfg, older_than_days=ns.older_than_days, dry_run=ns.dry_run), ns.json)
            return 0
        if ns.command == "schedule":
            from mem0_adapter.dream import scheduler

            action = "install" if ns.install else "uninstall" if ns.uninstall else "status"
            result = getattr(scheduler, action)(cfg)
            _print(result, ns.json)
            return 1 if isinstance(result, dict) and result.get("status") == "error" else 0
        if ns.command == "audit-instructions":
            from mem0_adapter import ledger

            led = ledger.open_ledger(cfg)
            try:
                rows = led.con.execute(
                    "SELECT memory_id,dream_kind,epistemic_status,encounter_count,categories_json FROM dream_artifacts "
                    "WHERE user_id=? AND dream_state='active' AND (dream_kind='verified_procedure' OR "
                    "(categories_json LIKE '%decisions_and_constraints%' AND encounter_count>=3)) ORDER BY memory_id",
                    (cfg.user_id,),
                ).fetchall()
                lines = ["# Dream instruction audit", ""]
                for memory_id, kind, epistemic, encounters, categories in rows:
                    lines.append(f"## {memory_id} ({kind}; {epistemic}; encounters={encounters})")
                    lines.append("")
                    lines.append("Read-only report; no instruction files were changed.")
                    lines.append("")
                _print("\n".join(lines), ns.json)
            finally:
                led.close()
            return 0
    except Exception as exc:
        from mem0_adapter import platforms

        platforms.log_stderr(f"dream: {exc}")
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
