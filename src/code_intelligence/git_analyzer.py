"""
Git Analyzer — analyzes Git history and change information for the repository.

Uses subprocess calls to the `git` binary (shell=False for security).
Does NOT require GitPython or any external library.

Graceful handling:
  - Non-Git directories        → returns safe empty results, no exception
  - Shallow repositories       → best-effort, no crash
  - No previous commit         → graceful fallback
  - Uncommitted changes        → detected via `git diff --name-only HEAD`
  - Invalid refs               → caught and reported cleanly

The purpose (Phase 2) is to understand which CODE was changed.
Runtime correlation (which services were affected at runtime) is a later phase.
"""
from __future__ import annotations

import re
import subprocess
import logging
from pathlib import Path
from typing import Dict, List, Optional

from src.code_intelligence.models import ImpactAnalysis

logger = logging.getLogger(__name__)


class GitAnalyzer:
    """Analyzes a Git repository for change information."""

    def __init__(self, repo_root: str = "."):
        self.repo_root = str(Path(repo_root).resolve())
        self._is_git: Optional[bool] = None

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def is_git_repo(self) -> bool:
        """Return True if repo_root itself is a Git repository root or worktree."""
        if self._is_git is not None:
            return self._is_git
        git_dir = Path(self.repo_root) / ".git"
        if git_dir.exists():
            self._is_git = True
            return True
        result = self._run(["git", "rev-parse", "--show-toplevel"])
        if result:
            top_level = Path(result.strip()).resolve()
            if top_level == Path(self.repo_root).resolve():
                self._is_git = True
                return True
        self._is_git = False
        return False

    def get_current_commit(self) -> Optional[str]:
        """Return the current HEAD commit SHA, or None if unavailable."""
        if not self.is_git_repo():
            return None
        result = self._run(["git", "rev-parse", "HEAD"])
        return result.strip() if result else None

    def get_current_branch(self) -> Optional[str]:
        """Return the current branch name, or None."""
        if not self.is_git_repo():
            return None
        result = self._run(["git", "rev-parse", "--abbrev-ref", "HEAD"])
        return result.strip() if result else None

    def get_changed_files(self, base_ref: Optional[str] = None) -> List[str]:
        """
        Return files changed since base_ref (defaults to HEAD~1).

        Also includes uncommitted changes (working tree + staged).
        """
        if not self.is_git_repo():
            return []

        files: set[str] = set()

        # Committed changes since base_ref
        ref = base_ref or self._safe_base_ref()
        if ref:
            result = self._run(
                ["git", "diff", "--name-only", ref, "HEAD"]
            )
            if result:
                files.update(f for f in result.strip().splitlines() if f)

        # Staged + unstaged changes (working tree)
        for args in (
            ["git", "diff", "--name-only", "--cached"],
            ["git", "diff", "--name-only"],
        ):
            result = self._run(args)
            if result:
                files.update(f for f in result.strip().splitlines() if f)

        return sorted(files)

    def get_diff(self, base_ref: Optional[str] = None) -> str:
        """Return the unified diff since base_ref."""
        if not self.is_git_repo():
            return ""
        ref = base_ref or self._safe_base_ref()
        if not ref:
            return ""
        result = self._run(["git", "diff", ref, "HEAD"])
        return result or ""

    def get_changed_symbols(self, base_ref: Optional[str] = None) -> List[str]:
        """
        Extract Python symbol names (classes/functions) mentioned in the diff.

        Uses regex on the diff output — not a full AST diff.
        Returns a list of symbol names that appear in added/changed lines.
        """
        diff = self.get_diff(base_ref)
        if not diff:
            return []

        symbols: set[str] = set()
        # Match: +def foo(...) or +class Bar(...)
        for match in re.finditer(
            r"^\+\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)",
            diff,
            re.MULTILINE,
        ):
            symbols.add(match.group(1))
        return sorted(symbols)

    def map_changes_to_dependencies(
        self,
        changed_files: List[str],
        dep_analyzer=None,
    ) -> Dict[str, List[str]]:
        """
        Return {changed_file: [files that depend on it]}.

        Requires a DependencyAnalyzer; imports lazily to avoid circular deps.
        """
        if dep_analyzer is None:
            from src.code_intelligence.dependency_analyzer import DependencyAnalyzer
            dep_analyzer = DependencyAnalyzer(self.repo_root)

        graph: Dict[str, List[str]] = {}
        for cf in changed_files:
            module_candidates = [
                cf.removesuffix(".py").replace("/", "."),
                Path(cf).stem,
            ]
            dependents: set[str] = set()
            for mod in module_candidates:
                dependents.update(dep_analyzer.get_dependents(mod))
            graph[cf] = sorted(dependents - {cf})
        return graph

    def analyze_change_impact(self, base_ref: Optional[str] = None) -> ImpactAnalysis:
        """Run full change-impact pipeline: git diff → symbols → dependents."""
        if not self.is_git_repo():
            return ImpactAnalysis(
                changed_files=[],
                evidence=["Repository is not a Git repo — no change data available"],
                confidence=0.0,
                source="local",
            )

        changed = self.get_changed_files(base_ref)
        changed_syms = self.get_changed_symbols(base_ref)

        from src.code_intelligence.impact_analyzer import ImpactAnalyzer
        from src.code_intelligence.symbol_index import SymbolIndex

        impact_a = ImpactAnalyzer(self.repo_root)
        sym_index = SymbolIndex()
        try:
            sym_index.build(self.repo_root)
        except Exception as e:
            logger.warning("Symbol index build failed during git impact: %s", e)

        impact = impact_a.analyze_impact(
            changed_files=changed,
            symbol_index=sym_index,
        )
        # Merge git-discovered changed symbols
        all_syms = sorted(set(impact.changed_symbols) | set(changed_syms))
        return impact.model_copy(
            update={
                "changed_symbols": all_syms,
                "evidence": impact.evidence + [
                    f"Git base ref: {base_ref or self._safe_base_ref() or 'HEAD~1'}",
                    f"Changed symbols from diff: {changed_syms}",
                ],
            }
        )

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _run(self, args: List[str]) -> Optional[str]:
        """Run a git command. Returns stdout or None on error."""
        try:
            result = subprocess.run(
                args,
                cwd=self.repo_root,
                capture_output=True,
                text=True,
                timeout=15,
                shell=False,  # security: never use shell=True
            )
            if result.returncode == 0:
                return result.stdout
            return None
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            logger.debug("Git command failed (%s): %s", args, e)
            return None

    def _safe_base_ref(self) -> Optional[str]:
        """Return HEAD~1 if it exists, else None (for repos with one commit)."""
        result = self._run(["git", "rev-parse", "--verify", "HEAD~1"])
        return "HEAD~1" if result else None
