"""
Typed data models for the Code Intelligence subsystem.

All models use Pydantic v2, consistent with the rest of the project
(src/state/schemas.py).  Every model that is returned to external callers
carries a `source` field so consumers always know whether results came from
the local analyzer or Sourcegraph.
"""
from __future__ import annotations

from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Search / Symbol models
# ---------------------------------------------------------------------------

class CodeSearchResult(BaseModel):
    """A single result from a code search query."""

    repository: str = ""
    file_path: str
    line_start: int = 1
    line_end: int = 1
    symbol: Optional[str] = None
    snippet: str = ""
    relevance: float = Field(default=0.5, ge=0.0, le=1.0)
    source: Literal["local", "sourcegraph"] = "local"


class SymbolInfo(BaseModel):
    """Represents a discovered code symbol (class, function, method, etc.)."""

    name: str
    kind: Literal["class", "function", "method", "variable", "import", "module"]
    file_path: str
    line_start: int
    line_end: int
    signature: str = ""
    language: str = "python"
    docstring: Optional[str] = None
    parent: Optional[str] = None  # enclosing class name for methods
    source: Literal["local", "sourcegraph"] = "local"

    @property
    def line(self) -> int:
        """Compatibility property for consumers expecting `line` instead of `line_start`."""
        return self.line_start


class ReferenceInfo(BaseModel):
    """A reference to a symbol found in the repository."""

    symbol: str
    file_path: str
    line: int
    context: str = ""  # the line of code that contains the reference
    source: Literal["local", "sourcegraph"] = "local"


# ---------------------------------------------------------------------------
# Dependency / Impact models
# ---------------------------------------------------------------------------

class DependencyInfo(BaseModel):
    """Represents a static code dependency between two modules/files."""

    source: str       # file / module that imports
    target: str       # module / file being imported
    relationship: Literal["import", "from_import", "dynamic"] = "import"
    # Code-level only — runtime dependencies are a later-phase concern
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class ImpactAnalysis(BaseModel):
    """Result of change-impact analysis for a set of modified files."""

    changed_files: List[str] = Field(default_factory=list)
    changed_symbols: List[str] = Field(default_factory=list)
    affected_files: List[str] = Field(default_factory=list)
    affected_symbols: List[str] = Field(default_factory=list)
    # Services inferred from affected directories (e.g. src/agents/ → agents)
    affected_services: List[str] = Field(default_factory=list)
    dependencies: List[DependencyInfo] = Field(default_factory=list)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    evidence: List[str] = Field(default_factory=list)
    source: Literal["local", "sourcegraph"] = "local"


# ---------------------------------------------------------------------------
# Repository summary
# ---------------------------------------------------------------------------

class RepositorySummary(BaseModel):
    """High-level structural overview of the scanned repository."""

    repository_root: str
    languages: List[str] = Field(default_factory=list)
    source_directories: List[str] = Field(default_factory=list)
    test_directories: List[str] = Field(default_factory=list)
    configuration_files: List[str] = Field(default_factory=list)
    dependency_files: List[str] = Field(default_factory=list)
    total_files: int = 0
    total_source_files: int = 0
    python_files: int = 0
    services_detected: List[str] = Field(default_factory=list)
    top_level_packages: List[str] = Field(default_factory=list)
