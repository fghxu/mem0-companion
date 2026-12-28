# Mem0 VS Code Copilot Adapter

Automatic capture + recall of Copilot sessions into a **local-only** Mem0 stack.

- **End-user + support guide: [docs/design-and-specs/User-Manual.md](docs/design-and-specs/User-Manual.md)**
- **Provenance integrity (current work): [docs/design-and-specs/PROVENANCE-INTEGRITY-SPEC.md](docs/design-and-specs/PROVENANCE-INTEGRITY-SPEC.md) · [docs/design-and-specs/PROVENANCE-INTEGRITY-DESIGN.md](docs/design-and-specs/PROVENANCE-INTEGRITY-DESIGN.md)**
- **Universal memory (foundation): [docs/design-and-specs/UNIVERSAL-MEMORY-SPEC.md](docs/design-and-specs/UNIVERSAL-MEMORY-SPEC.md) · [docs/design-and-specs/UNIVERSAL-MEMORY-DESIGN.md](docs/design-and-specs/UNIVERSAL-MEMORY-DESIGN.md)**
- **Design reviews + revision-3 response: [docs/design-and-specs/DESIGN-REVIEWS-2026-12-12.md](docs/design-and-specs/DESIGN-REVIEWS-2026-12-12.md) · [docs/design-and-specs/UNIVERSAL-MEMORY-REVIEW-RESPONSE.md](docs/design-and-specs/UNIVERSAL-MEMORY-REVIEW-RESPONSE.md)**
- Install / uninstall: [docs/design-and-specs/Installation.md](docs/design-and-specs/Installation.md)
- Requirements & decisions: [docs/design-and-specs/SPEC.md](docs/design-and-specs/SPEC.md)
- Architecture: [docs/design-and-specs/DESIGN.md](docs/design-and-specs/DESIGN.md)
- Test plan (197 TC-* cases): [docs/design-and-specs/TEST-PLAN.md](docs/design-and-specs/TEST-PLAN.md)
- Agent entry point: [docs/design-and-specs/KICKOFF.md](docs/design-and-specs/KICKOFF.md) · live state: [PROGRESS.md](PROGRESS.md)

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
