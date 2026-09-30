"""
Unit tests for ImpactAnalyzer.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from src.code_intelligence.dependency_analyzer import DependencyAnalyzer
from src.code_intelligence.impact_analyzer import ImpactAnalyzer
from src.code_intelligence.symbol_index import SymbolIndex


def test_impact_analyzer_empty_input():
    analyzer = ImpactAnalyzer()
    res = analyzer.analyze_impact([])
    assert res.changed_files == []
    assert res.confidence == 1.0
    assert res.source == "local"


def test_impact_analyzer_with_dependencies():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "agents").mkdir()

        core_file = tmp_path / "src" / "core.py"
        core_file.write_text(
            "class Engine:\n"
            "    def run(self):\n"
            "        pass\n",
            encoding="utf-8",
        )

        agent_file = tmp_path / "src" / "agents" / "worker.py"
        agent_file.write_text(
            "from src.core import Engine\n\n"
            "def do_work():\n"
            "    Engine().run()\n",
            encoding="utf-8",
        )

        dep_analyzer = DependencyAnalyzer(repo_root=tmpdir)
        dep_analyzer.build_dependency_graph()

        sym_index = SymbolIndex()
        sym_index.build(tmpdir)

        impact_analyzer = ImpactAnalyzer(repo_root=tmpdir)
        res = impact_analyzer.analyze_impact(
            changed_files=["src/core.py"],
            symbol_index=sym_index,
            dep_analyzer=dep_analyzer,
        )

        assert "src/core.py" in res.changed_files
        assert "Engine" in res.changed_symbols
        assert "src/agents/worker.py" in res.affected_files
        assert "agents" in res.affected_services
        assert 0.0 <= res.confidence <= 1.0
        assert res.source == "local"
