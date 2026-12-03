"""
Data models for the Retrieval-Augmented Generation (RAG) and Closed-Loop Memory subsystem.

Defines knowledge documents, categories, citations, and search result structures.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class KnowledgeCategory(str, Enum):
    RUNBOOK = "runbook"
    POLICY = "policy"
    INCIDENT_HISTORY = "incident_history"
    ARCHITECTURE_CONFIG = "architecture_config"


@dataclass
class KnowledgeDocument:
    """Document stored in RAG knowledge base for grounding agentic diagnosis and recovery."""
    doc_id: str
    title: str
    category: KnowledgeCategory
    content: str
    source_repo: Optional[str] = None
    target_service: Optional[str] = None
    applicable_services: Optional[List[str]] = None
    fault_category: Optional[str] = None
    applicable_faults: Optional[List[str]] = None
    recommended_remediation: Optional[str] = None
    verified: bool = True
    empirical_ttr_seconds: Optional[float] = None
    tags: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_iso_now)

    def to_dict(self) -> Dict[str, Any]:
        services = self.applicable_services or ([self.target_service] if self.target_service else [])
        faults = self.applicable_faults or ([self.fault_category] if self.fault_category else [])
        return {
            "doc_id": self.doc_id,
            "title": self.title,
            "category": self.category.value if hasattr(self.category, "value") else str(self.category),
            "content": self.content,
            "source_repo": self.source_repo,
            "target_service": self.target_service,
            "applicable_services": services,
            "fault_category": self.fault_category,
            "applicable_faults": faults,
            "recommended_remediation": self.recommended_remediation,
            "verified": self.verified,
            "empirical_ttr_seconds": self.empirical_ttr_seconds,
            "tags": self.tags,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }


    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> KnowledgeDocument:
        cat_str = data.get("category", "runbook")
        try:
            category = KnowledgeCategory(cat_str)
        except ValueError:
            category = KnowledgeCategory.RUNBOOK

        return cls(
            doc_id=data.get("doc_id", ""),
            title=data.get("title", ""),
            category=category,
            content=data.get("content", ""),
            source_repo=data.get("source_repo"),
            target_service=data.get("target_service"),
            fault_category=data.get("fault_category"),
            recommended_remediation=data.get("recommended_remediation"),
            verified=bool(data.get("verified", True)),
            empirical_ttr_seconds=data.get("empirical_ttr_seconds"),
            metadata=data.get("metadata", {}),
            created_at=data.get("created_at", _iso_now()),
        )


@dataclass
class RetrievalResult:
    """Structured search result with relevance score and evidence snippet."""
    document: KnowledgeDocument
    score: float
    matched_terms: List[str] = field(default_factory=list)
    evidence_snippet: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "doc_id": self.document.doc_id,
            "title": self.document.title,
            "category": self.document.category.value,
            "score": round(self.score, 3),
            "matched_terms": self.matched_terms,
            "evidence_snippet": self.evidence_snippet,
            "recommended_remediation": self.document.recommended_remediation,
            "verified": self.document.verified,
            "empirical_ttr_seconds": self.document.empirical_ttr_seconds,
            "source_repo": self.document.source_repo,
            "target_service": self.document.target_service,
            "fault_category": self.document.fault_category,
        }
