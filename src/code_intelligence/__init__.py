"""
Code Intelligence package for the DevOps Recovery Simulator.

This package provides a production-quality Code Intelligence subsystem that
allows the DevOps Recovery Simulator to understand the application repository,
locate relevant code, identify symbols/references, analyse dependencies, and
support change-impact analysis.

It is designed to be consumed by future RAG and agent layers without requiring
those callers to depend on Sourcegraph implementation details.

Architecture:
    service.py             → Unified CodeIntelligenceService (single entry point)
    config.py              → CodeIntelligenceConfig (follows project config pattern)
    models.py              → Typed Pydantic data models
    local_search.py        → Local AST-based backend
    symbol_index.py        → In-memory repository symbol index
    repository_analyzer.py → Repository structure discovery
    dependency_analyzer.py → Import/dependency graph extraction
    impact_analyzer.py     → Change-impact calculator
    git_analyzer.py        → Git history and diff analysis
    sourcegraph_client.py  → Sourcegraph adapter (optional external backend)
"""
from __future__ import annotations

from src.code_intelligence.service import CodeIntelligenceService
from src.code_intelligence.config import CodeIntelligenceConfig, CODE_INTEL
from src.code_intelligence.models import (
    CodeSearchResult,
    SymbolInfo,
    ReferenceInfo,
    DependencyInfo,
    ImpactAnalysis,
    RepositorySummary,
)

__all__ = [
    "CodeIntelligenceService",
    "CodeIntelligenceConfig",
    "CODE_INTEL",
    "CodeSearchResult",
    "SymbolInfo",
    "ReferenceInfo",
    "DependencyInfo",
    "ImpactAnalysis",
    "RepositorySummary",
]
