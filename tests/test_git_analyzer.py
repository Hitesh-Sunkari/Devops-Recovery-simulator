"""
Unit tests for GitAnalyzer.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from src.code_intelligence.git_analyzer import GitAnalyzer


def test_git_analyzer_non_git_dir():
    with tempfile.TemporaryDirectory() as tmpdir:
        analyzer = GitAnalyzer(repo_root=tmpdir)
        assert analyzer.is_git_repo() is False
        assert analyzer.get_current_commit() is None
        assert analyzer.get_current_branch() is None
        assert analyzer.get_changed_files() == []
        assert analyzer.get_diff() == ""
        assert analyzer.get_changed_symbols() == []

        impact = analyzer.analyze_change_impact()
        assert impact.changed_files == []
        assert impact.confidence == 0.0
        assert impact.source == "local"


def test_git_analyzer_on_current_repo():
    analyzer = GitAnalyzer(repo_root=".")
    # We initialized git in current repo, so is_git_repo() should be True
    assert analyzer.is_git_repo() is True
    commit = analyzer.get_current_commit()
    assert commit is not None
    assert len(commit) >= 7

    branch = analyzer.get_current_branch()
    assert branch in ("develop", "master", "main")

    changed = analyzer.get_changed_files()
    assert isinstance(changed, list)

    impact = analyzer.analyze_change_impact()
    assert impact.source == "local"
    assert 0.0 <= impact.confidence <= 1.0
