"""
Impact Analyzer — calculates the blast radius of code changes.

Given a set of changed files, this module:
  1. Identifies which symbols were defined in those files (via SymbolIndex)
  2. Finds which other files import those files (via DependencyAnalyzer)
  3. Transitively expands to find all affected files
  4. Infers which logical services are affected
  5. Returns a structured ImpactAnalysis

Confidence:
  0.9 — directly changed file
  0.8 — direct dependent (imports changed file)
  0.6 — transitive dependent (2nd-order)

Limitations (Phase 2 — code side only):
  - Runtime impact is NOT modelled here
  - Service-to-service call graphs are NOT analysed
  - Only Python import dependencies are considered
  - Later phases will correlate with Prometheus / runtime traces
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Set

from src.code_intelligence.dependency_analyzer import DependencyAnalyzer
from src.code_intelligence.models import DependencyInfo, ImpactAnalysis
from src.code_intelligence.symbol_index import SymbolIndex


# Map of directory prefixes → logical service/component names
_DIR_TO_SERVICE = {
    "src/agents": "agents",
    "src/orchestration": "orchestration",
    "src/safety": "safety",
    "src/tools": "tools",
    "src/dashboard": "dashboard",
    "src/state": "state",
    "src/code_intelligence": "code_intelligence",
    "evaluation": "evaluation",
    "tests": "tests",
    "scripts": "scripts",
}


class ImpactAnalyzer:
    """Calculates blast radius of code changes through the import dependency graph."""

    def __init__(self, repo_root: str = "."):
        self.repo_root = str(Path(repo_root).resolve())

    def analyze_impact(
        self,
        changed_files: List[str],
        symbol_index: Optional[SymbolIndex] = None,
        dep_analyzer: Optional[DependencyAnalyzer] = None,
    ) -> ImpactAnalysis:
        """Return a full ImpactAnalysis for the given changed files."""
        if not changed_files:
            return ImpactAnalysis(
                changed_files=[],
                evidence=["No files provided for impact analysis"],
                confidence=1.0,
                source="local",
            )

        if dep_analyzer is None:
            dep_analyzer = DependencyAnalyzer(self.repo_root)
        if symbol_index is None:
            symbol_index = SymbolIndex()
            symbol_index.build(self.repo_root)

        evidence: List[str] = []
        changed_syms: List[str] = []
        all_deps: List[DependencyInfo] = []
        affected_files: Set[str] = set()

        # Normalise changed file paths to repo-relative
        norm_changed = [_normalize(f, self.repo_root) for f in changed_files]
        evidence.append(f"Changed files analysed: {norm_changed}")

        # Step 1: Collect symbols defined in changed files
        for cf in norm_changed:
            syms = symbol_index.get_file_symbols(cf)
            for s in syms:
                if s.kind in ("class", "function", "method"):
                    changed_syms.append(s.name)
            if syms:
                evidence.append(f"{cf}: {len(syms)} symbols indexed")

        # Step 2: Find direct dependents
        direct_deps: Set[str] = set()
        for cf in norm_changed:
            # Module name: strip .py and replace / with .
            module_candidates = [
                cf.removesuffix(".py").replace("/", "."),
                cf.removesuffix(".py").replace("/", ".").lstrip("."),
                Path(cf).stem,
            ]
            for module in module_candidates:
                dependents = dep_analyzer.get_dependents(module)
                for d in dependents:
                    if d not in norm_changed:
                        direct_deps.add(d)
                        affected_files.add(d)
                        all_deps.append(DependencyInfo(
                            source=d,
                            target=cf,
                            relationship="from_import",
                            confidence=0.8,
                        ))

        if direct_deps:
            evidence.append(f"Direct dependents found: {sorted(direct_deps)}")

        # Step 3: Transitive dependents (1 more hop)
        transitive_deps: Set[str] = set()
        for dd in list(direct_deps):
            module_candidates = [
                dd.removesuffix(".py").replace("/", "."),
                Path(dd).stem,
            ]
            for module in module_candidates:
                for td in dep_analyzer.get_dependents(module):
                    if td not in norm_changed and td not in direct_deps:
                        transitive_deps.add(td)
                        affected_files.add(td)
                        all_deps.append(DependencyInfo(
                            source=td,
                            target=dd,
                            relationship="import",
                            confidence=0.6,
                        ))

        if transitive_deps:
            evidence.append(f"Transitive dependents: {sorted(transitive_deps)}")

        # Step 4: Infer affected services
        affected_services = _infer_services(list(affected_files) + norm_changed)

        # Step 5: Confidence
        has_direct = bool(direct_deps)
        has_symbols = bool(changed_syms)
        confidence = 0.85 if has_direct and has_symbols else (0.7 if has_direct else 0.5)

        return ImpactAnalysis(
            changed_files=norm_changed,
            changed_symbols=sorted(set(changed_syms)),
            affected_files=sorted(affected_files),
            affected_symbols=[],  # symbol-level cross-file tracing: future phase
            affected_services=sorted(affected_services),
            dependencies=all_deps,
            confidence=confidence,
            evidence=evidence,
            source="local",
        )


def _normalize(file_path: str, repo_root: str) -> str:
    """Return a repo-relative forward-slash path."""
    try:
        rel = str(Path(file_path).resolve().relative_to(Path(repo_root).resolve()))
        return rel.replace("\\", "/")
    except ValueError:
        return file_path.replace("\\", "/")


def _infer_services(files: List[str]) -> Set[str]:
    """Map file paths to logical service/component labels."""
    services: Set[str] = set()
    for fpath in files:
        fp = fpath.replace("\\", "/")
        for prefix, service in _DIR_TO_SERVICE.items():
            if fp.startswith(prefix + "/") or fp == prefix:
                services.add(service)
                break
    return services
