"""
Symbol Index — in-memory registry of all code symbols discovered by AST walking.

Provides O(1) symbol lookup instead of re-walking files on every query.
Built by SymbolIndex.build() at service startup (or on-demand).

The index is designed to allow a future persistent/incremental implementation
(e.g. SQLite or a proper LSP-backed index) without changing its public API.

Limitations (Phase 2):
- Python only (AST-based)
- No incremental update — call build() again after file changes
- No cross-file type resolution
"""
from __future__ import annotations

import ast
import os
import time
from pathlib import Path
from typing import Dict, List, Optional, Set

from src.code_intelligence.models import SymbolInfo
from src.code_intelligence.repository_analyzer import _SKIP_DIRS


class SymbolIndex:
    """In-memory repository symbol index built from Python AST walks."""

    def __init__(self) -> None:
        # name → list[SymbolInfo] (multiple files may define the same name)
        self._by_name: Dict[str, List[SymbolInfo]] = {}
        # file_path → list[SymbolInfo]
        self._by_file: Dict[str, List[SymbolInfo]] = {}
        self._built = False
        self._build_time: Optional[float] = None
        self._file_mtimes: Dict[str, float] = {}

    # ------------------------------------------------------------------ #
    # Build
    # ------------------------------------------------------------------ #

    def build(self, repo_root: str, max_file_size_kb: int = 512) -> None:
        """Walk repo_root and index all Python symbols via AST parsing."""
        self._by_name.clear()
        self._by_file.clear()
        self._file_mtimes.clear()

        root = Path(repo_root).resolve()
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                fpath = Path(dirpath) / fn
                try:
                    if fpath.stat().st_size > max_file_size_kb * 1024:
                        continue
                    self._index_file(str(fpath), root)
                    self._file_mtimes[str(fpath)] = fpath.stat().st_mtime
                except (OSError, SyntaxError, UnicodeDecodeError):
                    # Gracefully skip unreadable / unparseable files
                    continue

        self._built = True
        self._build_time = time.time()

    def _index_file(self, file_path: str, repo_root: Path) -> None:
        """Parse a single Python file and index its symbols."""
        source = Path(file_path).read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source, filename=file_path)
        except SyntaxError:
            return

        symbols: List[SymbolInfo] = []
        rel_path = _rel(file_path, repo_root)

        for node in ast.walk(tree):
            sym: Optional[SymbolInfo] = None

            if isinstance(node, ast.ClassDef):
                sym = SymbolInfo(
                    name=node.name,
                    kind="class",
                    file_path=rel_path,
                    line_start=node.lineno,
                    line_end=node.end_lineno or node.lineno,
                    signature=f"class {node.name}",
                    docstring=ast.get_docstring(node),
                    source="local",
                )

            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parent = _find_parent_class(tree, node)
                kind: str = "method" if parent else "function"
                args = _format_args(node.args)
                sig = f"{'async ' if isinstance(node, ast.AsyncFunctionDef) else ''}def {node.name}({args})"
                sym = SymbolInfo(
                    name=node.name,
                    kind=kind,
                    file_path=rel_path,
                    line_start=node.lineno,
                    line_end=node.end_lineno or node.lineno,
                    signature=sig,
                    docstring=ast.get_docstring(node),
                    parent=parent,
                    source="local",
                )

            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        sym = SymbolInfo(
                            name=alias.asname or alias.name,
                            kind="import",
                            file_path=rel_path,
                            line_start=node.lineno,
                            line_end=node.lineno,
                            signature=f"import {alias.name}",
                            source="local",
                        )
                        symbols.append(sym)
                        self._register(sym)
                else:
                    mod = node.module or ""
                    for alias in node.names:
                        sym = SymbolInfo(
                            name=alias.asname or alias.name,
                            kind="import",
                            file_path=rel_path,
                            line_start=node.lineno,
                            line_end=node.lineno,
                            signature=f"from {mod} import {alias.name}",
                            source="local",
                        )
                        symbols.append(sym)
                        self._register(sym)
                continue  # already handled

            if sym is not None:
                symbols.append(sym)
                self._register(sym)

        self._by_file[rel_path] = symbols

    def _register(self, sym: SymbolInfo) -> None:
        self._by_name.setdefault(sym.name, []).append(sym)
        self._by_file.setdefault(sym.file_path, []).append(sym)

    # ------------------------------------------------------------------ #
    # Lookup
    # ------------------------------------------------------------------ #

    def find_symbol(self, name: str) -> List[SymbolInfo]:
        """Exact name lookup."""
        return list(self._by_name.get(name, []))

    def find_symbols(self, query: str, kind: Optional[str] = None) -> List[SymbolInfo]:
        """Case-insensitive substring match across all indexed names."""
        q = query.lower()
        results = []
        for name, syms in self._by_name.items():
            if q in name.lower():
                for s in syms:
                    if kind is None or s.kind == kind:
                        results.append(s)
        return results

    def get_file_symbols(self, file_path: str) -> List[SymbolInfo]:
        """All symbols in a specific file (relative path)."""
        return list(self._by_file.get(file_path, []))

    def all_symbols(self) -> Dict[str, List[SymbolInfo]]:
        return dict(self._by_name)

    # ------------------------------------------------------------------ #
    # Staleness
    # ------------------------------------------------------------------ #

    def is_stale(self, file_path: str) -> bool:
        """Return True if the file has been modified since last indexing."""
        try:
            current_mtime = Path(file_path).stat().st_mtime
            return current_mtime != self._file_mtimes.get(file_path)
        except OSError:
            return True

    def invalidate(self, file_path: str) -> None:
        """Remove a file's symbols from the index (call after file deletion/move)."""
        syms = self._by_file.pop(file_path, [])
        for sym in syms:
            lst = self._by_name.get(sym.name, [])
            self._by_name[sym.name] = [s for s in lst if s.file_path != file_path]

    @property
    def is_built(self) -> bool:
        return self._built

    @property
    def symbol_count(self) -> int:
        return sum(len(v) for v in self._by_name.values())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _rel(file_path: str, repo_root: Path) -> str:
    """Return a path relative to repo_root, using forward slashes."""
    try:
        return str(Path(file_path).relative_to(repo_root)).replace("\\", "/")
    except ValueError:
        return file_path.replace("\\", "/")


def _find_parent_class(tree: ast.AST, target: ast.FunctionDef) -> Optional[str]:
    """Return the name of the enclosing class, if any."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for child in ast.walk(node):
                if child is target:
                    return node.name
    return None


def _format_args(args: ast.arguments) -> str:
    """Format function argument names as a comma-separated string."""
    parts = [a.arg for a in args.posonlyargs + args.args]
    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    if args.kwonlyargs:
        parts.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)
