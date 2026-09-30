"""
Unit tests for LocalCodeIntelligence search and context retrieval.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from src.code_intelligence.local_search import LocalCodeIntelligence


def test_local_search_code():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "hello.py").write_text(
            "def greet(name):\n"
            "    print(f'Hello, {name}')\n",
            encoding="utf-8",
        )
        (tmp_path / "data.json").write_text(
            '{"message": "Hello world"}\n',
            encoding="utf-8",
        )

        local_ci = LocalCodeIntelligence(repo_root=tmpdir)
        results = local_ci.search_code("Hello", limit=10)
        assert len(results) == 2
        for r in results:
            assert r.source == "local"
            assert 0.0 <= r.relevance <= 1.0
            assert "Hello" in r.snippet


def test_local_search_empty_query():
    local_ci = LocalCodeIntelligence()
    assert local_ci.search_code("") == []


def test_local_search_file_pattern_filter():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "a.py").write_text("target_token = 1\n", encoding="utf-8")
        (tmp_path / "b.txt").write_text("target_token = 2\n", encoding="utf-8")

        local_ci = LocalCodeIntelligence(repo_root=tmpdir)
        results = local_ci.search_code("target_token", file_pattern="*.py")
        assert len(results) == 1
        assert results[0].file_path == "a.py"


def test_local_find_references():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "source.py").write_text(
            "class MyComponent:\n"
            "    pass\n\n"
            "comp = MyComponent()\n",
            encoding="utf-8",
        )

        local_ci = LocalCodeIntelligence(repo_root=tmpdir)
        refs = local_ci.find_references("MyComponent")
        assert len(refs) >= 1
        assert refs[0].source == "local"
        assert refs[0].symbol == "MyComponent"


def test_local_get_file_context():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        sample = tmp_path / "snippet.py"
        sample.write_text("line 1\nline 2\nline 3\nline 4\nline 5\n", encoding="utf-8")

        local_ci = LocalCodeIntelligence(repo_root=tmpdir)
        ctx = local_ci.get_file_context(str(sample), start_line=2, end_line=4)
        assert ctx == "line 2\nline 3\nline 4"

        # Nonexistent file returns empty string
        assert local_ci.get_file_context("missing.py") == ""
