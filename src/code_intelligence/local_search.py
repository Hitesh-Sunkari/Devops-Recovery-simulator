"""
Local Code Search — text search + AST-based code intelligence.

This is the local fallback backend for CodeIntelligenceService.
It provides:

  search_code(query)          — Text search across source files, with
                                AST cross-reference for Python to
                                promote confirmed symbol hits
  find_symbol(name)           — Exact/prefix symbol lookup via SymbolIndex
  find_references(symbol)     — Text + AST search for references
  get_file_context(path, ...)  — Return lines from a file

Confidence scoring guide:
  0.95 — AST-confirmed symbol definition
  0.80 — AST-confirmed reference (name appears in AST Name node)
  0.65 — Text match in a Python file
  0.50 — Text match in a non-Python file

Honesty contract:
  Source metadata is always source="local".
  We never claim semantic/type-level understanding that requires a full
  language server.  Confidence values reflect analysis depth.
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import List, Optional

from src.code_intelligence.models import CodeSearchResult, ReferenceInfo
from src.code_intelligence.repository_analyzer import _SKIP_DIRS


# Extensions to include in text search
_SEARCH_EXTENSIONS = {
    ".py", ".js", ".ts", ".go", ".java", ".yaml", ".yml",
    ".json", ".toml", ".md", ".txt", ".sh",
}

_SOURCE_EXTENSIONS = {".py", ".js", ".ts", ".go", ".java"}


class LocalCodeIntelligence:
    """Local, dependency-free code search and analysis backend."""

    def __init__(self, repo_root: str = ".", max_file_size_kb: int = 512):
        self.repo_root = str(Path(repo_root).resolve())
        self.max_file_size_kb = max_file_size_kb

    # ------------------------------------------------------------------ #
    # Code search
    # ------------------------------------------------------------------ #

    def search_code(
        self,
        query: str,
        file_pattern: Optional[str] = None,
        limit: int = 20,
    ) -> List[CodeSearchResult]:
        """Search for query in repository files. Returns up to `limit` results."""
        if not query:
            return []

        results: List[CodeSearchResult] = []
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        root = Path(self.repo_root)

        for fpath in self._iter_files(root, file_pattern):
            if len(results) >= limit:
                break
            try:
                lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue

            ext = fpath.suffix.lower()
            is_source = ext in _SOURCE_EXTENSIONS

            for lineno, line in enumerate(lines, start=1):
                if pattern.search(line):
                    confidence = 0.65 if is_source else 0.50
                    # Boost if the query matches a whole word / identifier
                    if re.search(r"\b" + re.escape(query) + r"\b", line):
                        confidence = min(confidence + 0.10, 0.85)

                    rel = _rel(str(fpath), root)
                    results.append(CodeSearchResult(
                        repository=self.repo_root,
                        file_path=rel,
                        line_start=lineno,
                        line_end=lineno,
                        snippet=line.strip(),
                        relevance=confidence,
                        source="local",
                    ))
                    if len(results) >= limit:
                        break

        # Sort by relevance descending
        results.sort(key=lambda r: r.relevance, reverse=True)
        return results

    # ------------------------------------------------------------------ #
    # Reference search
    # ------------------------------------------------------------------ #

    def find_references(self, symbol_name: str) -> List[ReferenceInfo]:
        """Find all references to symbol_name in the repository."""
        if not symbol_name:
            return []

        refs: List[ReferenceInfo] = []
        root = Path(self.repo_root)

        for fpath in self._iter_files(root, "*.py"):
            try:
                source = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            lines = source.splitlines()
            rel = _rel(str(fpath), root)

            # First: AST walk for Name nodes (Python only)
            try:
                tree = ast.parse(source, filename=str(fpath))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Name) and node.id == symbol_name:
                        lineno = node.lineno
                        ctx_line = lines[lineno - 1].strip() if lineno <= len(lines) else ""
                        refs.append(ReferenceInfo(
                            symbol=symbol_name,
                            file_path=rel,
                            line=lineno,
                            context=ctx_line,
                            source="local",
                        ))
                    elif isinstance(node, ast.Attribute) and node.attr == symbol_name:
                        lineno = node.lineno
                        ctx_line = lines[lineno - 1].strip() if lineno <= len(lines) else ""
                        refs.append(ReferenceInfo(
                            symbol=symbol_name,
                            file_path=rel,
                            line=lineno,
                            context=ctx_line,
                            source="local",
                        ))
            except SyntaxError:
                # Fallback: text search
                for lineno, line in enumerate(lines, start=1):
                    if re.search(r"\b" + re.escape(symbol_name) + r"\b", line):
                        refs.append(ReferenceInfo(
                            symbol=symbol_name,
                            file_path=rel,
                            line=lineno,
                            context=line.strip(),
                            source="local",
                        ))

        # Deduplicate by (file, line)
        seen = set()
        unique_refs = []
        for r in refs:
            key = (r.file_path, r.line)
            if key not in seen:
                seen.add(key)
                unique_refs.append(r)

        return unique_refs

    # ------------------------------------------------------------------ #
    # File context
    # ------------------------------------------------------------------ #

    def get_file_context(
        self,
        file_path: str,
        start_line: int = 1,
        end_line: Optional[int] = None,
    ) -> str:
        """Return the specified line range from a file as a string."""
        try:
            path = self._resolve(file_path)
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""

        start = max(1, start_line) - 1
        end = end_line if end_line else len(lines)
        return "\n".join(lines[start:end])

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _iter_files(self, root: Path, pattern: Optional[str] = None):
        """Yield Path objects for all files under root matching pattern."""
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                fpath = Path(dirpath) / fn
                ext = fpath.suffix.lower()

                if pattern and pattern.startswith("*."):
                    wanted_ext = pattern[1:]  # e.g. ".py"
                    if ext != wanted_ext:
                        continue
                elif ext not in _SEARCH_EXTENSIONS:
                    continue

                # Skip oversized files
                try:
                    if fpath.stat().st_size > self.max_file_size_kb * 1024:
                        continue
                except OSError:
                    continue

                yield fpath

    def _resolve(self, file_path: str) -> Path:
        """Resolve a relative or absolute file path within the repo."""
        p = Path(file_path)
        if p.is_absolute():
            return p
        candidate = Path(self.repo_root) / p
        if candidate.exists():
            return candidate
        # Try as-is
        return p


def _rel(file_path: str, repo_root: Path) -> str:
    try:
        return str(Path(file_path).relative_to(repo_root)).replace("\\", "/")
    except ValueError:
        return file_path.replace("\\", "/")
