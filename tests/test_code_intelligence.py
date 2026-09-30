"""
Integration tests for CodeIntelligenceService facade.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch
import pytest

from src.code_intelligence.config import CodeIntelligenceConfig
from src.code_intelligence.service import CodeIntelligenceService
from src.code_intelligence.models import CodeSearchResult, ReferenceInfo


def test_service_initialization_local():
    service = CodeIntelligenceService()
    assert service.backend == "local"
    assert service.symbol_index is not None
    assert service.dependency_analyzer is not None
    assert service.git_analyzer is not None
    assert service.repository_analyzer is not None


def test_service_search_code():
    service = CodeIntelligenceService()
    results = service.search_code("SentinelAgent", limit=5)
    assert len(results) > 0
    for r in results:
        assert r.source == "local"
        assert 0.0 <= r.relevance <= 1.0


def test_service_find_symbol():
    service = CodeIntelligenceService()
    syms = service.find_symbol("SentinelAgent")
    assert len(syms) >= 1
    # Check at least one class definition found
    kinds = {s.kind for s in syms}
    assert "class" in kinds or "import" in kinds


def test_service_find_references():
    service = CodeIntelligenceService()
    refs = service.find_references("SentinelAgent")
    assert len(refs) > 0
    for r in refs:
        assert r.symbol == "SentinelAgent"
        assert r.source == "local"


def test_service_analyze_dependencies():
    service = CodeIntelligenceService()
    deps = service.analyze_dependencies("src/agents/sentinel.py")
    assert len(deps) >= 3
    targets = {d.target for d in deps}
    assert any("src.state.schemas" in t or "schemas" in t for t in targets)


def test_service_analyze_repository():
    service = CodeIntelligenceService()
    summary = service.analyze_repository()
    assert summary.total_files > 0
    assert summary.python_files > 0
    assert "python" in summary.languages
    assert any("agent" in s for s in summary.services_detected)


def test_service_fallback_when_sourcegraph_errors():
    config = CodeIntelligenceConfig(
        sourcegraph_enabled=True,
        sourcegraph_url="https://sourcegraph.mock.local",
        sourcegraph_token="sgp_fake",
    )
    service = CodeIntelligenceService(config=config)

    # Force is_available to True initially to test runtime failure
    with patch.object(service._sg, "is_available", return_value=True):
        with patch.object(service._sg, "search", side_effect=Exception("API failure")):
            results = service.search_code("SentinelAgent", limit=5)
            # Should fall back cleanly to local results
            assert len(results) > 0
            assert all(r.source == "local" for r in results)
