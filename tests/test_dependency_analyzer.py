"""
Unit tests for DependencyAnalyzer.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from src.code_intelligence.dependency_analyzer import DependencyAnalyzer


def test_dependency_analyzer_single_file():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        py_file = tmp_path / "foo.py"
        py_file.write_text(
            "import os\n"
            "import sys\n"
            "from math import sqrt, floor\n"
            "from .submodule import helper\n",
            encoding="utf-8",
        )

        analyzer = DependencyAnalyzer(repo_root=tmpdir)
        deps = analyzer.analyze_file(str(py_file))
        assert len(deps) >= 3

        targets = {d.target for d in deps}
        assert "os" in targets
        assert "sys" in targets
        assert "math" in targets
        assert ".submodule" in targets

        for d in deps:
            assert 0.0 <= d.confidence <= 1.0
            assert d.relationship in ("import", "from_import", "dynamic")


def test_dependency_analyzer_nonexistent_file():
    analyzer = DependencyAnalyzer()
    deps = analyzer.analyze_file("nonexistent_file_path_12345.py")
    assert deps == []


def test_dependency_graph_and_reverse_lookup():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "mod_a.py").write_text("import mod_b\n", encoding="utf-8")
        (tmp_path / "mod_b.py").write_text("import mod_c\n", encoding="utf-8")
        (tmp_path / "mod_c.py").write_text("x = 10\n", encoding="utf-8")

        analyzer = DependencyAnalyzer(repo_root=tmpdir)
        graph = analyzer.build_dependency_graph()
        assert "mod_a.py" in graph
        assert "mod_b" in graph["mod_a.py"]

        # Reverse lookup: who depends on mod_c?
        dependents = analyzer.get_dependents("mod_c")
        assert "mod_b.py" in dependents

        # Transitive dependents: mod_a transitively depends on mod_c
        transitive = analyzer.get_transitive_dependents("mod_c")
        assert "mod_b.py" in transitive
        assert "mod_a.py" in transitive
