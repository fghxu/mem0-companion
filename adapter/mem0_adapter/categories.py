"""Memory category names shared by MCP and recall (DESIGN-DREAM-003 §11.1)."""
from __future__ import annotations

PRIMARY = (
    "project_knowledge",
    "decisions_and_constraints",
    "workflows",
    "problems_and_fixes",
    "results",
)
USER_WRITABLE = PRIMARY + ("personal_profile",)
SEARCHABLE = USER_WRITABLE + ("synthesized_knowledge",)
RESERVED = ("synthesized_knowledge",)

__all__ = ["PRIMARY", "USER_WRITABLE", "SEARCHABLE", "RESERVED"]
