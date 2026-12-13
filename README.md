# Mem0 VS Code Copilot Adapter

Automatic capture + recall of Copilot sessions into a **local-only** Mem0 stack.

- **End-user + support guide: [docs/User-Manual.md](docs/User-Manual.md)**
- **Provenance integrity (current work): [docs/PROVENANCE-INTEGRITY-SPEC.md](docs/PROVENANCE-INTEGRITY-SPEC.md) · [docs/PROVENANCE-INTEGRITY-DESIGN.md](docs/PROVENANCE-INTEGRITY-DESIGN.md)**
- **Universal memory (foundation): [docs/UNIVERSAL-MEMORY-SPEC.md](docs/UNIVERSAL-MEMORY-SPEC.md) · [docs/UNIVERSAL-MEMORY-DESIGN.md](docs/UNIVERSAL-MEMORY-DESIGN.md)**
- **Design reviews + revision-3 response: [docs/DESIGN-REVIEWS-2026-12-12.md](docs/DESIGN-REVIEWS-2026-12-12.md) · [docs/UNIVERSAL-MEMORY-REVIEW-RESPONSE.md](docs/UNIVERSAL-MEMORY-REVIEW-RESPONSE.md)**
- Install / uninstall: [docs/Installation.md](docs/Installation.md)
- Requirements & decisions: [docs/SPEC.md](docs/SPEC.md)
- Architecture: [docs/DESIGN.md](docs/DESIGN.md)
- Test plan (197 TC-* cases): [docs/TEST-PLAN.md](docs/TEST-PLAN.md)
- Agent entry point: [docs/KICKOFF.md](docs/KICKOFF.md) · live state: [PROGRESS.md](PROGRESS.md)

## Layout

```
adapter/            the product
  core/             vendored from mem0-oss agent-plugin-core/python (scripts/sync_core.py)
  mem0_adapter/     our package (pure additions)
  hooks/            dispatcher.py + hooks.json.template
scripts/            sync_core.py, install.ps1, uninstall.ps1, run_conformance.py
tests/              unit / integration / fault / fixtures / eval
```

## Development

Runtime under test is the existing local stack venv
(`C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe`, Python 3.11, mem0ai 2.2.1).
It has no pytest, so the repo carries its own test venv:

```powershell
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe pytest
.\.venv\Scripts\python.exe -m pytest tests\unit -q --tb=short -x
```

No cloud endpoints are ever contacted (SPEC §4, TC-NET-*).
