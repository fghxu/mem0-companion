"""Pydantic schemas used by the Dream LLM stages.

The schemas are deliberately small and bounded.  They are imported lazily by the
pipeline so importing the adapter does not require the optional LLM SDKs.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


Verdict = Literal[
    "VERIFIED", "CONTRADICTED_CORRECTABLE", "CONTRADICTED_NO_FIX", "UNVERIFIABLE"
]

DomainCategory = Literal[
    "project_knowledge", "decisions_and_constraints", "workflows",
    "problems_and_fixes", "results", "personal_profile",
]


class TranscriptVerdict(BaseModel):
    memory_id: str
    verdict: Verdict
    evidence_quote: str | None = Field(default=None, max_length=300)
    corrected_text: str | None = Field(default=None, max_length=1600)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(max_length=400)


class RecallVerdict(BaseModel):
    memory_id: str
    session_id: str
    applied: bool
    evidence_quote: str | None = Field(default=None, max_length=300)
    confidence: float = Field(ge=0.0, le=1.0)


class ClusterFinding(BaseModel):
    type: Literal[
        "SEMANTIC_DUP", "FRAGMENTS", "CONTRADICTION_ERROR",
        "TEMPORAL_SUPERSESSION", "SCOPE_DIFFERENCE", "UNRESOLVED_CONFLICT", "DISTINCT",
    ]
    member_ids: list[str] = Field(min_length=1, max_length=8)
    winner_id: str | None = None
    older_id: str | None = None
    newer_id: str | None = None
    scope_qualifiers: dict[str, str] = Field(default_factory=dict)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(max_length=400)


class ClusterTriage(BaseModel):
    findings: list[ClusterFinding] = Field(max_length=10)


class ConsolidationProposal(BaseModel):
    outcome: Literal["WINNER", "MERGE", "NONE"]
    source_ids: list[str] = Field(min_length=2, max_length=8)
    winner_id: str | None = None
    text: str | None = Field(default=None, max_length=1600)
    archive_ids: list[str] = Field(default_factory=list)
    categories: list[DomainCategory] = Field(default_factory=list, max_length=2)
    tags: list[str] = Field(default_factory=list, max_length=8)


class ReflectionMemo(BaseModel):
    kind: Literal[
        "pattern", "preference", "recurring_problem", "trap",
        "project_trajectory",
    ]
    theme: str = Field(max_length=120)
    project_id: str | None = None
    statement: str = Field(max_length=600)
    supporting_ids: list[str] = Field(min_length=2, max_length=20)
    confidence: float = Field(ge=0.0, le=1.0)


class ReflectionBatch(BaseModel):
    memos: list[ReflectionMemo] = Field(max_length=5)


class SynthesisProposal(BaseModel):
    theme: str = Field(max_length=120)
    text: str = Field(min_length=15, max_length=1200)
    supporting_ids: list[str] = Field(min_length=2, max_length=20)
    domain_category: DomainCategory
    tags: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0.0, le=1.0)


class Trap(BaseModel):
    approach: str = Field(max_length=300)
    why_failed: str = Field(max_length=300)


class HowVerified(BaseModel):
    kind: Literal["transcript", "user_asserted"]
    memory_id: str
    session_id: str | None = None
    evidence_quote: str | None = Field(default=None, max_length=300)


class ProcedureProposal(BaseModel):
    title: str = Field(max_length=120)
    trigger_symptom: str = Field(max_length=400)
    steps: list[str] = Field(min_length=1, max_length=20)
    traps: list[Trap] = Field(default_factory=list, max_length=8)
    how_verified: HowVerified
    supporting_ids: list[str] = Field(min_length=1, max_length=12)
    domain_category: Literal["workflows", "problems_and_fixes"]
    tags: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_rendered_length(self):
        from mem0_adapter.dream import reflector

        text = reflector.procedure_artifact(None, self.model_dump()) or ""
        if not 15 <= len(text) <= 1600:
            raise ValueError("procedure text must be 15..1600 characters")
        return self


class CategoryAssignment(BaseModel):
    memory_id: str
    category: DomainCategory


class CategoryBatch(BaseModel):
    assignments: list[CategoryAssignment] = Field(max_length=20)


class OrientationBullet(BaseModel):
    text: str = Field(min_length=5, max_length=300)
    citations: list[str] = Field(min_length=1, max_length=5)


class ProjectSummary(BaseModel):
    project_id: str
    summary: str = Field(max_length=200)
    citations: list[str] = Field(default_factory=list, max_length=5)


class OrientationProposal(BaseModel):
    user_profile: list[OrientationBullet] = Field(default_factory=list, max_length=5)
    standing_constraints: list[OrientationBullet] = Field(default_factory=list, max_length=5)
    project_summaries: list[ProjectSummary] = Field(default_factory=list, max_length=5)
    topic_labels: dict[str, str] = Field(default_factory=dict)


__all__ = [
    "Verdict", "DomainCategory", "TranscriptVerdict", "RecallVerdict", "ClusterFinding", "ClusterTriage",
    "ConsolidationProposal", "ReflectionMemo", "ReflectionBatch", "SynthesisProposal",
    "Trap", "HowVerified", "ProcedureProposal", "CategoryAssignment", "CategoryBatch",
    "OrientationBullet", "ProjectSummary", "OrientationProposal",
]
