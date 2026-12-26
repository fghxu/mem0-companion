"""TC-NET-01 — static no-cloud audit of every .py under adapter\\ (DESIGN §4 step 5).

Runs the audit as a library call AND as `sync_core.py --audit` so the conformance
runner has a one-command entry.
"""
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SYNC = REPO / "scripts" / "sync_core.py"

URL_RE = re.compile(r"""https?://([A-Za-z0-9._-]+)""")
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def test_net_01_audit_reports_no_violations():
    sys.path.insert(0, str(REPO / "scripts"))
    import sync_core

    violations = sync_core.audit_no_cloud(REPO / "adapter")
    assert violations == [], "\n".join(violations)


def test_net_01_audit_catches_a_bad_url(tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    import sync_core

    bad = tmp_path / "evil.py"
    bad.write_text('URL = "https://api.mem0.ai/v1"\n', encoding="utf-8")
    out = sync_core.audit_no_cloud(tmp_path)
    assert any("api.mem0.ai" in v for v in out)


def test_net_01_audit_allows_loopback(tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    import sync_core

    ok = tmp_path / "fine.py"
    ok.write_text('A = "http://127.0.0.1:6333"\nB = "http://localhost:3030/v1"\n', encoding="utf-8")
    assert sync_core.audit_no_cloud(tmp_path) == []


def test_fix_f4_audit_allows_only_task_scheduler_namespace(tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    import sync_core

    allowed = tmp_path / "allowed.py"
    allowed.write_text(
        'TASK = "http://schemas.microsoft.com/windows/2004/02/mit/task"\n',
        encoding="utf-8",
    )
    assert sync_core.audit_no_cloud(tmp_path) == []
    allowed.unlink()
    for index, uri in enumerate((
        "http://schemas.microsoft.com/other",
        "https://example.com",
    )):
        bad = tmp_path / f"bad-{index}.py"
        bad.write_text(f'URL = "{uri}"\n', encoding="utf-8")
        assert sync_core.audit_no_cloud(tmp_path), uri
        bad.unlink()


def test_net_01_api_mem0_ai_absent_outside_comments():
    hits = []
    for path in (REPO / "adapter").rglob("*.py"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "api.mem0.ai" in line and not line.strip().startswith("#"):
                hits.append(f"{path}:{n}: {line.strip()}")
    assert hits == [], "\n".join(hits)


def test_net_01_cli_audit_entry_point():
    r = subprocess.run(
        [sys.executable, str(SYNC), "--audit"], capture_output=True, text=True, cwd=str(REPO)
    )
    assert r.returncode == 0, r.stdout + r.stderr
