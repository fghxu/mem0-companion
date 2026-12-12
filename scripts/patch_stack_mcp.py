#!/usr/bin/env python3
"""F10: add the mem0-local audit decorator to the stack's mem0_mcp.py.

Usage:
    python scripts\\patch_stack_mcp.py [--stack-dir C:\\git\\ad-hoc\\mem0-install] [--dry-run]

What it does (idempotent):
1. Copies ``adapter/mem0_adapter/mcp_audit.py`` next to ``mem0_mcp.py``.
2. Inserts ``from mcp_audit import audit_tool`` and one
   ``@audit_tool("mem0-local", "<name>")`` line under each ``@mcp.tool()``.

Safety: a ``mem0_mcp.py.bak`` backup is written before the first real change;
if the file's shape differs from the expected ``@mcp.tool()`` + ``def <name>``
pattern, nothing is modified and a manual snippet is printed instead.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

MARKER = "# mem0-audit:patched (scripts/patch_stack_mcp.py)"
IMPORT_LINE = "from mcp_audit import audit_tool  # mem0-audit"
REPO_ROOT = Path(__file__).resolve().parents[1]
AUDIT_SRC = REPO_ROOT / "adapter" / "mem0_adapter" / "mcp_audit.py"
DEFAULT_STACK = Path(r"C:\git\ad-hoc\mem0-install")

# `@mcp.tool()` (possibly with args) followed by `def name(`
TOOL_RE = re.compile(r"^(\s*)@mcp\.tool\((?:[^)]*)\)\s*$", re.MULTILINE)


def patch_source(text: str) -> tuple[str, list[str], str]:
    """Return (new_text, tool_names, note). note == "" on success."""
    if MARKER in text:
        return text, [], "already-patched"

    lines = text.splitlines(keepends=True)
    out: list[str] = []
    names: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        match = TOOL_RE.match(line.rstrip("\r\n"))
        if match:
            # find the def line right after (skip decorator lines / blanks)
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or
                                      lines[j].lstrip().startswith("@")):
                j += 1
            def_match = (re.match(r"^(\s*)(?:async )?def (\w+)\(", lines[j])
                         if j < len(lines) else None)
            if not def_match:
                return text, [], "shape-mismatch"
            indent = match.group(1)
            names.append(def_match.group(2))
            out.append(line)
            for k in range(i + 1, j):  # any decorators between (e.g. none expected)
                out.append(lines[k])
            out.append(f'{indent}@audit_tool("mem0-local", "{def_match.group(2)}")\n')
            i = j
            continue
        out.append(line)
        i += 1

    if not names:
        return text, [], "shape-mismatch"

    new_text = "".join(out)
    # insert the import after the last top-level import block
    marker_pos = re.search(r"^(?:from|import) .*?(?:\r?\n)(?:(?:from|import) .*?\r?\n)+",
                           new_text, re.MULTILINE)
    if marker_pos:
        insert_at = marker_pos.end()
        new_text = (new_text[:insert_at] + IMPORT_LINE + "\n" +
                    new_text[insert_at:])
    else:
        new_text = IMPORT_LINE + "\n" + new_text
    new_text = new_text.rstrip("\n") + "\n\n" + MARKER + "\n"
    return new_text, names, ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="patch_stack_mcp")
    ap.add_argument("--stack-dir", default=str(DEFAULT_STACK),
                    help="directory containing mem0_mcp.py")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    stack = Path(args.stack_dir)
    target = stack / "mem0_mcp.py"
    if not target.is_file():
        print(f"ERROR: {target} not found", file=sys.stderr)
        return 2

    text = target.read_text(encoding="utf-8")
    new_text, names, note = patch_source(text)
    if note == "shape-mismatch":
        print(f"NOTE: {target} does not match the expected @mcp.tool() shape.\n"
              "Apply this manually:\n", sep="")
        print(f'  {IMPORT_LINE}\n')
        print('  @mcp.tool()')
        print('  @audit_tool("mem0-local", "<tool_name>")  # <- add under each @mcp.tool()')
        return 3
    if note == "already-patched":
        print(f"already patched: {target}")
    elif args.dry_run:
        print(f"dry-run: would patch {len(names)} tool(s): {', '.join(names)}")
    else:
        backup = target.with_suffix(".py.bak")
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
            print(f"backup written: {backup}")
        target.write_text(new_text, encoding="utf-8")
        print(f"patched {len(names)} tool(s): {', '.join(names)}")

    audit_copy = stack / "mcp_audit.py"
    src = AUDIT_SRC.read_text(encoding="utf-8")
    if args.dry_run:
        print(f"dry-run: would copy mcp_audit.py -> {audit_copy}")
    elif not audit_copy.is_file() or audit_copy.read_text(encoding="utf-8") != src:
        shutil.copyfile(AUDIT_SRC, audit_copy)
        print(f"copied: {audit_copy}")
    else:
        print(f"up to date: {audit_copy}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
