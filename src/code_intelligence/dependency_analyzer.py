"""
Dependency Analyzer — extracts static import relationships from Python files
using the standard-library `ast` module.

IMPORTANT: This module analyses STATIC CODE dependencies only.
Runtime dependency relationships (e.g. which service calls which at runtime)
are a later-phase concern and are NOT inferred here.

The distinction is made explicit in the `relationship` field:
  "import"      — `import module`
  "from_import" — `from module import name`
  "dynamic"     — __import__() or importlib (not reliably detectable statically)

Confidence scoring:
  0.9 — explicit top-level import statement
  0.8 — from-import statement
  0.6 — relative import (within same package)
  0.4 — string-based / dynamic import detected
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Dict, List, Set

from src.code_intelligence.models import DependencyInfo
from src.code_intelligence.repository_analyzer import _SKIP_DIRS


class DependencyAnalyzer:
    """Extracts import-level dependencies from Python files."""

    def __init__(self, repo_root: str = "."):
        self.repo_root = str(Path(repo_root).resolve())
        self._graph: Dict[str, List[str]] | None = None  # file → [modules it imports]

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def analyze_file(self, file_path: str) -> List[DependencyInfo]:
        """Return all import dependencies for a single file."""
        path = Path(file_path)
        if not path.exists():
            return []
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError):
            return []

        rel_src = _rel(str(path), Path(self.repo_root))
        return self._extract_deps(tree, rel_src)

    def build_dependency_graph(self) -> Dict[str, List[str]]:
        """Walk the whole repository and return {file: [imported_modules]}."""
        if self._graph is not None:
            return self._graph

        graph: Dict[str, List[str]] = {}
        root = Path(self.repo_root)
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                fpath = str(Path(dirpath) / fn)
                deps = self.analyze_file(fpath)
                rel = _rel(fpath, root)
                graph[rel] = [d.target for d in deps]

        self._graph = graph
        return graph

    def get_dependents(self, module_name: str) -> List[str]:
        """Find all files that import the given module/symbol (reverse lookup)."""
        graph = self.build_dependency_graph()
        return [
            src_file
            for src_file, imports in graph.items()
            if any(module_name in imp for imp in imports)
        ]

    def get_transitive_dependents(self, module_name: str, max_depth: int = 4) -> List[str]:
        """BFS: files that transitively depend on module_name."""
        visited: Set[str] = set()
        frontier = {module_name, module_name.removesuffix(".py"), Path(module_name).stem}
        graph = self.build_dependency_graph()
        # Build reverse graph: module → files that import it
        reverse: Dict[str, List[str]] = {}
        for src_file, imports in graph.items():
            for imp in imports:
                reverse.setdefault(imp, []).append(src_file)

        for _ in range(max_depth):
            next_frontier: Set[str] = set()
            for node in frontier:
                candidates = [node, node.removesuffix(".py"), Path(node).stem]
                for cand in candidates:
                    for dep_file in reverse.get(cand, []):
                        if dep_file not in visited:
                            visited.add(dep_file)
                            next_frontier.add(dep_file)
            frontier = next_frontier
            if not frontier:
                break

        return sorted(visited)

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _extract_deps(self, tree: ast.AST, source_file: str) -> List[DependencyInfo]:
        deps: List[DependencyInfo] = []
        seen: Set[str] = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target = alias.name
                    if target not in seen:
                        seen.add(target)
                        deps.append(DependencyInfo(
                            source=source_file,
                            target=target,
                            relationship="import",
                            confidence=0.9,
                        ))

            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                level = node.level  # 0=absolute, 1=relative, 2=..., etc.
                target = ("." * level + module) if level else module
                if target and target not in seen:
                    seen.add(target)
                    deps.append(DependencyInfo(
                        source=source_file,
                        target=target,
                        relationship="from_import",
                        confidence=0.6 if level > 0 else 0.8,
                    ))

            elif isinstance(node, ast.Call):
                # Detect dynamic __import__("...") or importlib.import_module("...")
                func = node.func
                if (isinstance(func, ast.Name) and func.id == "__import__") or (
                    isinstance(func, ast.Attribute) and func.attr == "import_module"
                ):
                    if node.args and isinstance(node.args[0], ast.Constant):
                        target = str(node.args[0].value)
                        if target not in seen:
                            seen.add(target)
                            deps.append(DependencyInfo(
                                source=source_file,
                                target=target,
                                relationship="dynamic",
                                confidence=0.4,
                            ))

        return deps


def _rel(file_path: str, repo_root: Path) -> str:
    try:
        return str(Path(file_path).relative_to(repo_root)).replace("\\", "/")
    except ValueError:
        return file_path.replace("\\", "/")
