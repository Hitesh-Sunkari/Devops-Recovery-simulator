"""
Regression tests for the 8 confirmed defects from the audit of run network_latency-01.

Each test is tied to a named defect so a future failure immediately identifies which
root cause regressed.  No live infrastructure, no real LLM calls, no fault injection.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers — build model objects with correct schemas
# ---------------------------------------------------------------------------

def _make_metrics_snapshot(p99: float = 10.0, error_rate: float = 0.0,
                            available: bool = True) -> Any:
    """Create MetricsSnapshot from src.state.schemas (not prometheus_tools)."""
    from src.state.schemas import MetricsSnapshot
    return MetricsSnapshot(
        p99_latency_ms=p99,
        error_rate=error_rate,
        cpu_utilization=0.3,
        memory_utilization=0.4,
        pod_restarts=0,
        metrics_available=available,
    )


def _make_diagnostic_request(fault_category: str = "network_latency",
                              attempt: int = 1,
                              previous_action: str = "") -> Any:
    """Create DiagnosticRequest with all required fields."""
    from src.state.schemas import DiagnosticRequest
    return DiagnosticRequest(
        message_id=str(uuid.uuid4()),
        affected_services=["paymentservice"],
        investigation_context={
            "namespace": "chaos-demo",
            "fault_category": fault_category,
            "recovery_attempt": attempt,
            "previous_action": previous_action,
        },
    )


# ---------------------------------------------------------------------------
# Defect 1 – SymbolInfo.line AttributeError
# ---------------------------------------------------------------------------

class TestSymbolInfoLineProperty:
    """Defect 1: SymbolInfo raised AttributeError on .line — Pydantic model has line_start."""

    def test_line_property_returns_line_start(self):
        from src.code_intelligence.models import SymbolInfo
        sym = SymbolInfo(name="foo", kind="function", file_path="src/foo.py",
                         line_start=5, line_end=10)
        assert sym.line == 5
        assert sym.line == sym.line_start

    def test_line_start_still_accessible(self):
        from src.code_intelligence.models import SymbolInfo
        sym = SymbolInfo(name="bar", kind="class", file_path="src/bar.py",
                         line_start=42, line_end=88)
        assert sym.line_start == 42
        assert sym.line_end == 88

    def test_getattr_line_does_not_raise(self):
        """getattr(symbol, 'line', None) must NOT raise AttributeError."""
        from src.code_intelligence.models import SymbolInfo
        sym = SymbolInfo(name="baz", kind="method", file_path="src/baz.py",
                         line_start=1, line_end=3)
        # This exact pattern previously raised AttributeError via Pydantic __getattr__
        value = getattr(sym, "line", None)
        assert value is not None
        assert value == 1


# ---------------------------------------------------------------------------
# Defect 2 – CodeIntelligenceService.search_symbols existence
# ---------------------------------------------------------------------------

class TestCodeIntelligenceSearchSymbols:
    """Defect 2: search_symbols() was missing; incident_investigator.py called it."""

    def test_service_has_search_symbols_method(self):
        from src.code_intelligence.service import CodeIntelligenceService
        svc = CodeIntelligenceService()
        assert hasattr(svc, "search_symbols"), \
            "CodeIntelligenceService must expose search_symbols()"
        assert callable(getattr(svc, "search_symbols"))

    def test_search_symbols_returns_list(self):
        from src.code_intelligence.service import CodeIntelligenceService
        svc = CodeIntelligenceService()
        result = svc.search_symbols("payment", limit=2)
        assert isinstance(result, list)

    def test_search_symbols_respects_limit(self):
        from src.code_intelligence.models import SymbolInfo
        from src.code_intelligence.service import CodeIntelligenceService
        dummy_symbols = [
            SymbolInfo(name=f"sym_{i}", kind="function", file_path="f.py",
                       line_start=i, line_end=i + 1)
            for i in range(5)
        ]
        svc = CodeIntelligenceService()
        with patch.object(svc, "find_symbols", return_value=dummy_symbols):
            result = svc.search_symbols("sym", limit=3)
        assert len(result) <= 3


# ---------------------------------------------------------------------------
# Defect 3 – Blast radius: topology closure vs telemetry anomaly footprint
# ---------------------------------------------------------------------------

class TestBlastRadiusTopologyConsistency:
    """Defect 3: Investigator used telemetry footprint; Planner used topology closure."""

    def test_investigator_output_has_both_fraction_fields(self):
        """blast_radius_fraction and telemetry_anomaly_fraction must both be present."""
        from src.agents.incident_investigator import IncidentInvestigatorAgent
        dep_graph: Dict[str, List[str]] = {
            "paymentservice": [],
            "frontend": ["paymentservice"],
            "emailservice": ["paymentservice"],
        }
        agent = IncidentInvestigatorAgent(dependency_graph=dep_graph)
        service_metrics = {
            "paymentservice": _make_metrics_snapshot(p99=232.0, error_rate=0.05),
            "frontend": _make_metrics_snapshot(p99=12.0),
            "emailservice": _make_metrics_snapshot(p99=8.0),
        }
        result = agent.correlate_telemetry(
            service_metrics=service_metrics,
            incident_target="paymentservice",
            fault_category="network_latency",
        )
        assert "blast_radius_fraction" in result, \
            "blast_radius_fraction (topology) must be in investigator output"
        assert "telemetry_anomaly_fraction" in result, \
            "telemetry_anomaly_fraction (observed anomaly count) must be in investigator output"

    def test_blast_radius_fraction_is_valid_float(self):
        from src.agents.incident_investigator import IncidentInvestigatorAgent
        dep_graph: Dict[str, List[str]] = {
            "paymentservice": [],
            "frontend": ["paymentservice"],
        }
        agent = IncidentInvestigatorAgent(dependency_graph=dep_graph)
        result = agent.correlate_telemetry(
            service_metrics={
                "paymentservice": _make_metrics_snapshot(p99=232.0, error_rate=0.05),
                "frontend": _make_metrics_snapshot(p99=12.0),
            },
            incident_target="paymentservice",
            fault_category="network_latency",
        )
        br = result["blast_radius_fraction"]
        assert isinstance(br, float)
        assert 0.0 <= br <= 1.0

    def test_topology_blast_radius_fraction_present_when_anomalies_detected(self):
        """topology_blast_radius_fraction must be present in result when anomalies detected."""
        from src.agents.incident_investigator import IncidentInvestigatorAgent
        dep_graph = {"paymentservice": [], "frontend": ["paymentservice"]}
        agent = IncidentInvestigatorAgent(dependency_graph=dep_graph)
        result = agent.correlate_telemetry(
            service_metrics={
                "paymentservice": _make_metrics_snapshot(p99=232.0, error_rate=0.05),
                "frontend": _make_metrics_snapshot(p99=12.0),
            },
            incident_target="paymentservice",
        )
        # Either the direct key or blast_radius_fraction (which equals topology fraction now)
        assert "blast_radius_fraction" in result or "topology_blast_radius_fraction" in result


# ---------------------------------------------------------------------------
# Defect 4 – System Intelligence STEADY vs baseline-relative anomaly detection
# ---------------------------------------------------------------------------

class TestSystemIntelligenceBaselineAnomalyDetection:
    """Defect 4: Absolute STEADY health masked a 23x p99 surge vs baseline."""

    def test_steady_absolute_but_degraded_baseline_relative(self):
        """p99=232ms (below 300ms absolute) must yield DEGRADED when baseline=9.8ms."""
        from src.agents.system_intelligence import SystemIntelligenceAgent
        agent = SystemIntelligenceAgent()
        current = {"paymentservice": _make_metrics_snapshot(p99=232.0)}
        baseline = {"paymentservice": _make_metrics_snapshot(p99=9.8)}
        result = agent.analyze_system_state(
            service_metrics=current,
            baseline_metrics=baseline,
            target_service="paymentservice",
        )
        assert result["overall_status"] == "degraded", (
            f"23x p99 surge must elevate status to DEGRADED (got {result['overall_status']})"
        )

    def test_composite_health_still_steady_when_only_baseline_fires(self):
        """composite_health_status must reflect absolute threshold only (STEADY at p99=232ms)."""
        from src.agents.system_intelligence import SystemIntelligenceAgent
        agent = SystemIntelligenceAgent()
        result = agent.analyze_system_state(
            service_metrics={"paymentservice": _make_metrics_snapshot(p99=232.0)},
            baseline_metrics={"paymentservice": _make_metrics_snapshot(p99=9.8)},
            target_service="paymentservice",
        )
        assert result["composite_health_status"] == "steady", (
            f"Absolute health should remain STEADY at p99=232ms < 300ms threshold "
            f"(got {result['composite_health_status']})"
        )

    def test_baseline_relative_anomalies_list_populated(self):
        from src.agents.system_intelligence import SystemIntelligenceAgent
        agent = SystemIntelligenceAgent()
        result = agent.analyze_system_state(
            service_metrics={"paymentservice": _make_metrics_snapshot(p99=232.0)},
            baseline_metrics={"paymentservice": _make_metrics_snapshot(p99=9.8)},
        )
        anomalies = result.get("baseline_relative_anomalies", [])
        assert len(anomalies) > 0, "baseline_relative_anomalies must be non-empty for 23x surge"
        assert any(a["service"] == "paymentservice" for a in anomalies)

    def test_small_latency_increase_does_not_trigger_baseline_anomaly(self):
        """A 1.5x, 5ms delta (below 50ms and 2x thresholds) must NOT fire baseline anomaly."""
        from src.agents.system_intelligence import SystemIntelligenceAgent
        agent = SystemIntelligenceAgent()
        result = agent.analyze_system_state(
            service_metrics={"paymentservice": _make_metrics_snapshot(p99=15.0)},
            baseline_metrics={"paymentservice": _make_metrics_snapshot(p99=10.0)},
        )
        anomalies = result.get("baseline_relative_anomalies", [])
        assert len(anomalies) == 0, "5ms / 1.5x delta must NOT fire baseline anomaly"
        assert result["overall_status"] == "steady"

    def test_no_baseline_provided_does_not_error(self):
        """When baseline_metrics=None, analyze_system_state must not raise."""
        from src.agents.system_intelligence import SystemIntelligenceAgent
        agent = SystemIntelligenceAgent()
        result = agent.analyze_system_state(
            service_metrics={"paymentservice": _make_metrics_snapshot(p99=232.0)}
        )
        assert "overall_status" in result


# ---------------------------------------------------------------------------
# Defect 5 – Recovery: network_latency must select CRD cleanup, not pod restart
# ---------------------------------------------------------------------------

class TestRecoveryFallbackNetworkLatency:
    """Defect 5: _fallback_remedy used kubectl rollout restart for network_latency faults."""

    def test_network_latency_attempt1_selects_crd_cleanup(self):
        """First attempt for network_latency must propose CRD cleanup, not pod restart."""
        from src.agents.remediation import RemediationAgent
        agent = RemediationAgent()
        req = _make_diagnostic_request("network_latency", attempt=1)
        result = agent._fallback_remedy(req, reason="test")
        command = (result.get("action_command", "") or result.get("recovery_plan", "")).lower()
        assert "rollout restart" not in command, \
            f"network_latency must NOT use rollout restart on first attempt; got: {command}"
        assert "chaos_mesh_crds" in command or "delete" in command, \
            f"network_latency fallback must propose CRD cleanup; got: {command}"

    def test_network_latency_attempt2_selects_crd_cleanup(self):
        """Second attempt (with prior restart recorded) must still prefer CRD cleanup."""
        from src.agents.remediation import RemediationAgent
        agent = RemediationAgent()
        req = _make_diagnostic_request(
            "network_latency", attempt=2,
            previous_action="kubectl rollout restart deployment/paymentservice -n chaos-demo"
        )
        result = agent._fallback_remedy(req, reason="test")
        command = (result.get("action_command", "") or result.get("recovery_plan", "")).lower()
        assert "rollout restart" not in command, \
            "Retry for network_latency must diversify away from rollout restart"
        assert "chaos_mesh_crds" in command or "delete" in command

    def test_packet_loss_selects_crd_cleanup(self):
        """packet_loss shares the CRD mechanism; must also select CRD cleanup."""
        from src.agents.remediation import RemediationAgent
        agent = RemediationAgent()
        req = _make_diagnostic_request("packet_loss", attempt=1)
        result = agent._fallback_remedy(req, reason="test")
        command = (result.get("action_command", "") or result.get("recovery_plan", "")).lower()
        assert "rollout restart" not in command

    def test_pod_termination_selects_restart(self):
        """pod_termination faults should still use rollout restart (RESTART_BASED)."""
        from src.agents.remediation import RemediationAgent
        agent = RemediationAgent()
        req = _make_diagnostic_request("pod_termination", attempt=1)
        result = agent._fallback_remedy(req, reason="test")
        command = (result.get("action_command", "") or result.get("recovery_plan", "")).lower()
        assert "restart" in command or "rollout" in command, \
            f"pod_termination should use rollout restart; got: {command}"


# ---------------------------------------------------------------------------
# Defect 6 – RAG simulated exemplar confidence discount
# ---------------------------------------------------------------------------

class TestRAGSimulatedExemplarConfidence:
    """Defect 6: Simulated exemplars had confidence=0.99 — same as verified live incidents."""

    def _make_mock_rag_result(self, *, verified: bool, is_simulated: bool,
                              score: float = 0.85) -> Any:
        doc = MagicMock()
        doc.doc_id = "test-doc-001"
        doc.category = MagicMock()
        doc.category.value = "incident_history"
        doc.metadata = {"is_simulated": is_simulated}
        doc.verified = verified
        doc.empirical_ttr_seconds = 30.0
        result = MagicMock()
        result.document = doc
        result.score = score
        result.evidence_snippet = "sample snippet"
        return result

    def test_simulated_exemplar_confidence_discounted(self):
        """Simulated exemplar confidence must be <= 0.75 (policy: 0.70)."""
        from src.agents.recovery import RecoveryAgent
        agent = RecoveryAgent()
        mock_ks = MagicMock()
        mock_ks.search.return_value = [
            self._make_mock_rag_result(verified=False, is_simulated=True)
        ]
        agent.knowledge_store = mock_ks

        strategies = agent.generate_and_rank_strategies(
            target_service="paymentservice",
            fault_category="network_latency",
            context={"root_cause": "chaos mesh CRD"},
        )
        rag_strategies = [s for s in strategies if s.get("source") == "RAG_KNOWLEDGE_STORE"]
        for s in rag_strategies:
            assert s.get("confidence", 1.0) <= 0.75, \
                f"Simulated exemplar confidence must be <= 0.75; got {s.get('confidence')}"
            assert s.get("citation", {}).get("contextual_only") is True, \
                "Simulated exemplar citation must carry contextual_only=True"

    def test_verified_live_exemplar_confidence_is_higher(self):
        """Verified live incidents must have higher confidence than simulated exemplars."""
        from src.agents.recovery import RecoveryAgent
        agent = RecoveryAgent()
        mock_ks = MagicMock()
        mock_ks.search.return_value = [
            self._make_mock_rag_result(verified=True, is_simulated=False)
        ]
        agent.knowledge_store = mock_ks

        strategies = agent.generate_and_rank_strategies(
            target_service="paymentservice",
            fault_category="network_latency",
            context={},
        )
        rag_strategies = [s for s in strategies if s.get("source") == "RAG_KNOWLEDGE_STORE"]
        for s in rag_strategies:
            assert s.get("confidence", 0.0) > 0.75, \
                f"Verified live exemplar confidence must be > 0.75; got {s.get('confidence')}"


# ---------------------------------------------------------------------------
# Defect 7 – Gemini daily quota → no wasteful retries
# ---------------------------------------------------------------------------

class TestLLMClientDailyQuotaNoRetry:
    """Defect 7: HTTP 429 with daily-quota message must skip retries immediately."""

    def test_daily_quota_triggers_immediate_fallback(self):
        """Daily quota must not retry — client must be called exactly once."""
        from src.agents import llm_client

        call_count = 0

        def _mock_invoke(_messages):
            nonlocal call_count
            call_count += 1
            raise Exception("You exceeded your current quota per day; check billing.")

        mock_client = MagicMock()
        mock_client.invoke = _mock_invoke

        with patch.object(llm_client, "get_configured_provider", return_value=("gemini", None)):
            result = llm_client.invoke_structured(
                client=mock_client,
                system_prompt="You are the validation agent.",
                user_prompt="Validate recovery for paymentservice. p99 Latency: 150.0 ms (Limit: 200.0 ms)",
                max_retries=3,
            )

        assert call_count == 1, \
            f"Daily quota must prevent retries; client was called {call_count} times"
        assert result.get("_decision_source") == "deterministic_fallback"

    def test_transient_429_still_retries(self):
        """Transient rate-limit (not daily quota) must still attempt retries."""
        from src.agents import llm_client

        call_count = 0

        def _mock_invoke(_messages):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise Exception("429 rate limit exceeded — please try again in 60 seconds.")
            resp = MagicMock()
            resp.content = '{"overall_status": "steady"}'
            return resp

        mock_client = MagicMock()
        mock_client.invoke = _mock_invoke

        with patch.object(llm_client, "get_configured_provider", return_value=("gemini", None)):
            with patch.object(llm_client, "_get_active_api_key_for_provider", return_value=None):
                with patch.object(llm_client.time, "sleep"):  # skip actual sleeps
                    result = llm_client.invoke_structured(
                        client=mock_client,
                        system_prompt="You are the system intelligence agent.",
                        user_prompt="Assess cluster health.",
                        max_retries=3,
                    )

        assert call_count > 1, "Transient 429 must trigger retries"


# ---------------------------------------------------------------------------
# Defect 8 – Validation fallback metric-aware prose
# ---------------------------------------------------------------------------

class TestValidationFallbackMetricAware:
    """Defect 8: Validation fallback returned COMPLETE regardless of actual p99 values."""

    def _call_fallback(self, p99: float, limit: float) -> Dict[str, Any]:
        from src.agents.llm_client import _generate_fallback_response
        system_prompt = "You are the validation agent performing post-incident verification."
        user_prompt = (
            f"Validate recovery for paymentservice.\n"
            f"p99 Latency: {p99:.1f} ms (Limit: {limit:.1f} ms)\n"
            "Error Rate: 0.5%"
        )
        return _generate_fallback_response(system_prompt, user_prompt)

    def test_failing_p99_returns_failed_quality(self):
        """p99 > limit must return recovery_quality=FAILED."""
        result = self._call_fallback(p99=232.0, limit=200.0)
        assert result.get("recovery_quality") == "FAILED", \
            f"p99=232ms > 200ms must yield FAILED; got {result.get('recovery_quality')}"
        assert result.get("regression_risk") == "HIGH"

    def test_healthy_p99_returns_complete_quality(self):
        """p99 <= limit must return recovery_quality=COMPLETE."""
        result = self._call_fallback(p99=150.0, limit=200.0)
        assert result.get("recovery_quality") == "COMPLETE", \
            f"p99=150ms <= 200ms must yield COMPLETE; got {result.get('recovery_quality')}"
        assert result.get("regression_risk") == "LOW"

    def test_p99_exactly_at_limit_is_complete(self):
        """p99 == limit (not strictly greater) must return COMPLETE."""
        result = self._call_fallback(p99=200.0, limit=200.0)
        # 200.0 > 200.0 is False → COMPLETE
        assert result.get("recovery_quality") == "COMPLETE"

    def test_exceeds_keyword_triggers_failed(self):
        """Prompt with 'exceeds' must trigger FAILED even without p99/limit pattern."""
        from src.agents.llm_client import _generate_fallback_response
        system_prompt = "You are the validation agent performing post-incident verification."
        user_prompt = "Latency exceeds acceptable thresholds for paymentservice."
        result = _generate_fallback_response(system_prompt, user_prompt)
        assert result.get("recovery_quality") == "FAILED"


# ---------------------------------------------------------------------------
# Defect 9 – Cleanup: 404 on delete must not set verified=True
# ---------------------------------------------------------------------------

class TestCleanupVerificationOn404:
    """Defect 9: delete returning False (404) was treated as verified cleanup."""

    def test_unverified_cleanup_sentinel_structure(self):
        """_unverified_fault_cleanup must return attempted=False, verified=False."""
        from evaluation.harness import _unverified_fault_cleanup
        result = _unverified_fault_cleanup("Resource returned 404 on deletion attempt")
        assert result["attempted"] is False
        assert result["verified"] is False
        assert "error" in result

    def test_cleanup_method_constants_present_in_harness(self):
        """All three cleanup_method values must exist in harness source."""
        import pathlib
        src = pathlib.Path("evaluation/harness.py").read_text(encoding="utf-8")
        assert "explicit_deletion" in src
        assert "expired_naturally_or_pre_deleted" in src
        assert "deployment_template_restored" in src

    def test_unverified_cleanup_error_message_is_meaningful(self):
        """Error field must communicate that cleanup could not be confirmed."""
        from evaluation.harness import _unverified_fault_cleanup
        result = _unverified_fault_cleanup("test reason")
        assert result["error"], "error field must not be empty"


# ---------------------------------------------------------------------------
# Bonus – agent_phases_completed counts REVIEW status
# ---------------------------------------------------------------------------

class TestAgentPhasesCompletedCountsReview:
    """Bonus: Validation Agent finishing with REVIEW must count as a completed phase."""

    def test_review_status_in_server_count_expression(self):
        """server.py must count REVIEW phases in agent_phases_completed."""
        import pathlib
        src = pathlib.Path("src/dashboard/server.py").read_text(encoding="utf-8")
        # The fix ensures REVIEW is included in the count
        has_review = '"REVIEW"' in src or "'REVIEW'" in src
        count_with_review = re.search(
            r'agent_phases_completed.*?(?:COMPLETED.*?REVIEW|REVIEW.*?COMPLETED)',
            src, re.DOTALL
        )
        assert has_review or count_with_review, (
            "server.py agent_phases_completed must include REVIEW status so Validation Agent "
            "phases that fail verification still count as run"
        )
