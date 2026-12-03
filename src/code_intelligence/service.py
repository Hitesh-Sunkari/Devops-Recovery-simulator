"""
Code Intelligence Service — unified facade for the Code Intelligence subsystem.

Single interface for external callers (and future RAG / agent layers).
Automatically selects the Sourcegraph backend if enabled and available,
otherwise cleanly falls back to the local AST/text-based intelligence engine.

Callers do NOT need to know which backend is active; all results carry
source="local" or source="sourcegraph" metadata for full transparency.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

from src.code_intelligence.config import CodeIntelligenceConfig, CODE_INTEL
from src.code_intelligence.dependency_analyzer import DependencyAnalyzer
from src.code_intelligence.git_analyzer import GitAnalyzer
from src.code_intelligence.impact_analyzer import ImpactAnalyzer
from src.code_intelligence.local_search import LocalCodeIntelligence
from src.code_intelligence.models import (
    CodeSearchResult,
    DependencyInfo,
    ImpactAnalysis,
    ReferenceInfo,
    RepositorySummary,
    SymbolInfo,
)
from src.code_intelligence.repository_analyzer import RepositoryAnalyzer
from src.code_intelligence.sourcegraph_client import SourcegraphClient
from src.code_intelligence.symbol_index import SymbolIndex

logger = logging.getLogger(__name__)


class CodeIntelligenceService:
    """Unified service interface for repository code intelligence.

    Acts as the single entry point for code search, symbol lookup, reference
    discovery, dependency analysis, change-impact calculation, and Git diff inspection.
    """

    def __init__(self, config: Optional[CodeIntelligenceConfig] = None) -> None:
        self.config = config or CODE_INTEL
        self._local = LocalCodeIntelligence(
            repo_root=self.config.repo_root,
            max_file_size_kb=self.config.max_file_size_kb,
        )
        self._symbol_index = SymbolIndex()
        self._dep_analyzer = DependencyAnalyzer(repo_root=self.config.repo_root)
        self._impact_analyzer = ImpactAnalyzer(repo_root=self.config.repo_root)
        self._git_analyzer = GitAnalyzer(repo_root=self.config.repo_root)
        self._repo_analyzer = RepositoryAnalyzer(
            repo_root=self.config.repo_root,
            max_file_size_kb=self.config.max_file_size_kb,
        )

        if self.config.sourcegraph_enabled:
            self._sg: Optional[SourcegraphClient] = SourcegraphClient(self.config)
        else:
            self._sg = None

        if self.config.index_on_startup:
            try:
                self._symbol_index.build(
                    self.config.repo_root,
                    max_file_size_kb=self.config.max_file_size_kb,
                )
            except Exception as e:
                logger.warning("Failed to build symbol index on startup: %s", e)

    # ------------------------------------------------------------------ #
    # Backend selection & components
    # ------------------------------------------------------------------ #

    @property
    def backend(self) -> str:
        """Return 'sourcegraph' if active and reachable, else 'local'."""
        if self._sg is not None and self._sg.is_available():
            return "sourcegraph"
        return "local"

    @property
    def symbol_index(self) -> SymbolIndex:
        """Return the underlying SymbolIndex."""
        return self._symbol_index

    @property
    def dependency_analyzer(self) -> DependencyAnalyzer:
        """Return the underlying DependencyAnalyzer."""
        return self._dep_analyzer

    @property
    def impact_analyzer(self) -> ImpactAnalyzer:
        """Return the underlying ImpactAnalyzer."""
        return self._impact_analyzer

    @property
    def git_analyzer(self) -> GitAnalyzer:
        """Return the underlying GitAnalyzer."""
        return self._git_analyzer

    @property
    def repository_analyzer(self) -> RepositoryAnalyzer:
        """Return the underlying RepositoryAnalyzer."""
        return self._repo_analyzer

    # ------------------------------------------------------------------ #
    # Search & Symbol operations
    # ------------------------------------------------------------------ #

    def search_code(
        self,
        query: str,
        file_pattern: Optional[str] = None,
        limit: int = 20,
    ) -> List[CodeSearchResult]:
        """Search code in repository.

        Attempts Sourcegraph query first if enabled and reachable;
        falls back seamlessly to local search.
        """
        if not query:
            return []

        if self.backend == "sourcegraph" and self._sg is not None:
            try:
                results = self._sg.search(query, limit=limit)
                if results:
                    return results
            except Exception as e:
                logger.warning("Sourcegraph search failed, falling back to local: %s", e)

        return self._local.search_code(query=query, file_pattern=file_pattern, limit=limit)

    def find_symbol(self, name: str) -> List[SymbolInfo]:
        """Look up a code symbol by exact name."""
        if not name:
            return []
        # Local AST symbol index provides typed definitions
        results = self._symbol_index.find_symbol(name)
        if not results and not self._symbol_index.is_built:
            self._symbol_index.build(self.config.repo_root)
            results = self._symbol_index.find_symbol(name)
        return results

    def find_symbols(self, query: str, kind: Optional[str] = None) -> List[SymbolInfo]:
        """Search code symbols matching substring query, optionally filtered by kind."""
        if not query:
            return []
        if not self._symbol_index.is_built:
            self._symbol_index.build(self.config.repo_root)
        return self._symbol_index.find_symbols(query, kind=kind)

    def search_symbols(self, query: str, limit: Optional[int] = None) -> List[SymbolInfo]:
        """Search code symbols matching query, with optional limit."""
        results = self.find_symbols(query)
        if limit is not None and isinstance(limit, int):
            return results[:limit]
        return results

    def find_references(self, symbol_name: str) -> List[ReferenceInfo]:
        """Find occurrences/references of a symbol across the repository."""
        if not symbol_name:
            return []

        if self.backend == "sourcegraph" and self._sg is not None:
            try:
                refs = self._sg.find_references(symbol_name)
                if refs:
                    return refs
            except Exception as e:
                logger.warning("Sourcegraph references failed, falling back to local: %s", e)

        return self._local.find_references(symbol_name)

    def get_file_context(
        self,
        file_path: str,
        start_line: int = 1,
        end_line: Optional[int] = None,
    ) -> str:
        """Return lines from file_path between start_line and end_line."""
        return self._local.get_file_context(file_path, start_line, end_line)

    def get_file(self, file_path: str) -> str:
        """Return the entire file content."""
        if self.backend == "sourcegraph" and self._sg is not None:
            try:
                content = self._sg.get_file(file_path)
                if content:
                    return content
            except Exception as e:
                logger.warning("Sourcegraph get_file failed, falling back to local: %s", e)

        return self._local.get_file_context(file_path, start_line=1, end_line=None)

    # ------------------------------------------------------------------ #
    # Dependency & Impact operations
    # ------------------------------------------------------------------ #

    def analyze_dependencies(self, file_path: str) -> List[DependencyInfo]:
        """Extract static import dependencies for a specific file."""
        return self._dep_analyzer.analyze_file(file_path)

    def build_dependency_graph(self) -> Dict[str, List[str]]:
        """Return the full static dependency graph {file: [imported_modules]}."""
        return self._dep_analyzer.build_dependency_graph()

    def analyze_change_impact(
        self,
        changed_files: Optional[List[str]] = None,
        base_ref: Optional[str] = None,
    ) -> ImpactAnalysis:
        """Analyze blast radius of code changes.

        If changed_files is provided, analyzes impact on those specific files.
        If changed_files is omitted, determines changed files from Git diff.
        """
        if changed_files is not None:
            return self._impact_analyzer.analyze_impact(
                changed_files=changed_files,
                symbol_index=self._symbol_index,
                dep_analyzer=self._dep_analyzer,
            )

        # Fallback to Git change analysis
        return self._git_analyzer.analyze_change_impact(base_ref=base_ref)

    # ------------------------------------------------------------------ #
    # Repository summary
    # ------------------------------------------------------------------ #

    def analyze_repository(self) -> RepositorySummary:
        """Analyze repository structure and return a RepositorySummary."""
        return self._repo_analyzer.analyze()
