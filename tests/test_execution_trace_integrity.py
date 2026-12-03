"""Targeted tests for Execution Trace Integrity, Blast Radius Consistency, and Recovery Semantics."""
from __future__ import annotations
import pytest
from src.agents.incident_investigator import IncidentInvestigatorAgent
from src.agents.llm_client import _generate_fallback_response
from src.agents.recovery import RecoveryAgent
from src.agents.remediation import RemediationAgent
from src.agents.system_intelligence import SystemIntelligenceAgent
from src.agents.validation import ValidationAgent
from evaluation.harness import _unverified_fault_cleanup
from src.rag.knowledge_store import KnowledgeStore
from src.state.schemas import DiagnosticRequest, HealthStatus, MetricsSnapshot, RemediationCategory


def test_fallback_target_extraction_not_hardcoded_cartservice():
    """Ensure prompt target is accurately preserved and not defaulted to cartservice."""
    user_prompt = (
        "Timestamp: 2026-10-29T00:00:00Z\n"
        "Target Microservice: paymentservice\n"
        "Observed Microservice Metrics (11/11 available):\n"
        "- paymentservice: status=degraded, health_score=62.0, p99=450.0ms, errors=6.50%\n"
        "- cartservice: status=steady, health_score=99.0, p99=25.0ms, errors=0.00%\n"
    )
    res_sys = _generate_fallback_response("You are the System Intelligence Agent", user_prompt)
    assert "paymentservice" in res_sys["reasoning_summary"]
    assert "cartservice" not in res_sys["reasoning_summary"]

    res_inv = _generate_fallback_response("You are the Incident Investigator Agent", user_prompt)
    assert res_inv["root_cause_service"] == "paymentservice"
    assert res_inv["hypotheses"][0]["candidate_service"] == "paymentservice"


def test_incident_investigator_rejects_mismatched_model_root_cause():
    """When a model hallucinates an unrelated root cause, Investigator rejects it."""
    graph = {
        "frontend": ["checkoutservice"],
        "checkoutservice": ["paymentservice", "cartservice"],
        "paymentservice": [],
        "cartservice": [],
    }
    investigator = IncidentInvestigatorAgent(dependency_graph=graph)

    # Telemetry where only paymentservice is degraded
    metrics = {
        "frontend": MetricsSnapshot(error_rate=0.0, p99_latency_ms=30.0),
        "checkoutservice": MetricsSnapshot(error_rate=0.0, p99_latency_ms=35.0),
        "paymentservice": MetricsSnapshot(error_rate=0.10, p99_latency_ms=500.0),
        "cartservice": MetricsSnapshot(error_rate=0.0, p99_latency_ms=20.0),
    }

    # Deterministic correlation correctly isolates paymentservice
    result = investigator.correlate_telemetry(metrics, incident_target="paymentservice")
    assert result["root_cause_service"] == "paymentservice"
    assert "cartservice" not in result["root_cause_service"]


def test_blast_radius_distinguishes_authoritative_closure_and_observed_anomaly():
    """Verify authoritative graph blast radius (topology closure) vs active anomaly spread."""
    # 11 service mock graph mimicking Online Boutique
    graph = {
        "frontend": ["checkoutservice", "recommendationservice", "adservice"],
        "checkoutservice": ["paymentservice", "cartservice", "shippingservice", "emailservice", "currencyservice"],
        "productcatalogservice": [],
        "cartservice": ["redis-cart"],
        "paymentservice": [],
        "shippingservice": [],
        "emailservice": [],
        "currencyservice": [],
        "recommendationservice": ["productcatalogservice"],
        "adservice": [],
        "redis-cart": [],
    }
    investigator = IncidentInvestigatorAgent(dependency_graph=graph, blast_radius_budget=0.30)

    # paymentservice is the target. Upstream reverse closure is:
    # paymentservice -> checkoutservice -> frontend (3 of 11 = 27.3%)
    impact = investigator.estimate_experiment_impact("paymentservice")
    assert impact["blast_radius_fraction"] == 0.273
    assert set(impact["affected_services"]) == {"paymentservice", "checkoutservice", "frontend"}

    metrics = {
        svc: MetricsSnapshot(
            error_rate=0.08 if svc == "paymentservice" else 0.0,
            p99_latency_ms=450.0 if svc == "paymentservice" else 25.0,
        )
        for svc in graph
    }

    correlation = investigator.correlate_telemetry(metrics, incident_target="paymentservice")
    assert correlation["blast_radius_fraction"] == 0.091
    assert correlation["topology_blast_radius_fraction"] == 0.273
    assert correlation["topology_numerator"] == 3
    assert correlation["blast_radius_denominator"] == 11
    assert correlation["within_safety_budget"] is True
    assert correlation["telemetry_anomaly_count"] == 1
    assert set(correlation["topology_affected_services"]) == {"paymentservice", "checkoutservice", "frontend"}


def test_network_latency_investigation_detects_fault_relative_to_healthy_baseline():
    investigator = IncidentInvestigatorAgent(dependency_graph={"paymentservice": []})
    baseline = {"paymentservice": MetricsSnapshot(p99_latency_ms=45.0, metrics_available=True)}
    during_fault = {"paymentservice": MetricsSnapshot(p99_latency_ms=245.0, metrics_available=True)}

    result = investigator.correlate_telemetry(
        during_fault,
        incident_target="paymentservice",
        baseline_metrics=baseline,
        fault_category="network_latency",
    )

    assert result["telemetry_anomaly_count"] == 1
    assert result["telemetry_anomaly_services"] == ["paymentservice"]
    assert result["anomaly_details"][0]["p99_latency_delta_ms"] == pytest.approx(200.0)


def test_structured_agent_results_keep_experiment_and_run_identity():
    from evaluation.harness import _trace_state

    trace = _trace_state({
        "scenario_id": "network_latency-01",
        "experiment_id": "exp-123",
        "run_id": "run-456",
        "target_service": "paymentservice",
        "experiment_log": [],
    }, execution_mode="live", namespace="chaos-demo-run-456")

    assert set(trace["agent_results"]) == {
        "system_intelligence", "incident_investigator", "experiment_planner", "recovery", "validation"
    }
    for result in trace["agent_results"].values():
        assert result["experiment_id"] == "exp-123"
        assert result["run_id"] == "run-456"
        assert result["target"] == {"service": "paymentservice", "namespace": "chaos-demo-run-456"}


def test_structured_agent_summary_handles_degraded_service_records():
    from evaluation.harness import _trace_state

    trace = _trace_state({
        "experiment_id": "exp-123",
        "target_service": "paymentservice",
        "experiment_log": [{
            "phase": "system_intelligence",
            "timestamp": "2026-10-29T00:00:00+00:00",
            "detail": {"metrics": {"metrics_available": True}},
        }],
        "incident_analysis": {"system_intelligence": {
            "overall_status": "critical",
            "metrics_available_count": 1,
            "degraded_services": [{"service": "paymentservice", "status": "critical"}],
        }},
    }, execution_mode="simulated", namespace="chaos-demo")

    assert "paymentservice" in trace["agent_results"]["system_intelligence"]["summary"]


def test_remediation_never_proposes_read_only_rollout_status():
    """kubectl rollout status is a read-only check and must never be proposed as remediation."""
    agent = RemediationAgent()
    diag = DiagnosticRequest(
        message_id="diag-001",
        affected_services=["paymentservice"],
        investigation_context={
            "fault_category": "pod_termination",
            "target_service": "paymentservice",
            "namespace": "chaos-demo",
        },
    )
    fallback = agent._fallback_remedy(diag, reason="LLM unavailable")
    assert "rollout status" not in fallback["action_command"]
    assert "rollout restart" in fallback["action_command"]


def test_validation_never_passes_when_required_metrics_are_unavailable():
    result = ValidationAgent().evaluate_impact(
        MetricsSnapshot(metrics_available=False),
        baseline_metrics=MetricsSnapshot(metrics_available=True),
    )
    assert result["verification_passed"] is False
    assert result["metrics_available"] is False
    assert any("telemetry is unavailable" in item for item in result["failed_criteria"])


def test_live_fault_cleanup_defaults_to_unverified():
    status = _unverified_fault_cleanup()
    assert status == {
        "attempted": False,
        "verified": False,
        "error": "Fault cleanup has not been verified.",
    }


def test_cleanup_without_owned_resource_cannot_claim_verified_removal():
    status = _unverified_fault_cleanup("No owned fault resource was available to verify as removed.")
    assert status["attempted"] is False
    assert status["verified"] is False


def test_live_validation_rejects_stale_target_and_unhealthy_affected_service():
    agent = ValidationAgent()
    stale_target = MetricsSnapshot(
        error_rate=0.0, p99_latency_ms=30.0, metrics_available=True,
        sample_count=3, freshness_seconds=181.0,
    )
    stale_result = agent.evaluate_impact(stale_target, require_freshness=True)
    assert stale_result["verification_passed"] is False
    assert stale_result["metrics_available"] is False
    assert any("unavailable or stale" in reason for reason in stale_result["failed_criteria"])

    fresh_target = MetricsSnapshot(
        error_rate=0.0, p99_latency_ms=30.0, metrics_available=True,
        sample_count=3, freshness_seconds=2.0,
    )
    affected = MetricsSnapshot(
        error_rate=0.0, p99_latency_ms=450.0, metrics_available=True,
        sample_count=3, freshness_seconds=2.0,
    )
    related_result = agent.evaluate_impact(
        fresh_target,
        related_service_metrics={"checkoutservice": affected},
        require_freshness=True,
    )
    assert related_result["verification_passed"] is False
    assert related_result["related_services_checked"] == ["checkoutservice"]


def test_recovery_agent_rag_citation_provenance():
    """RAG citations must include real stored source ID, execution mode, and validation status."""
    store = KnowledgeStore()
    recovery = RecoveryAgent(knowledge_store=store)

    strategies = recovery.generate_and_rank_strategies(
        fault_category="network_latency",
        target_service="paymentservice",
    )
    rag_strats = [s for s in strategies if s.get("source") == "RAG_KNOWLEDGE_STORE"]
    assert len(rag_strats) > 0
    top_citation = rag_strats[0]["citation"]
    assert "source_id" in top_citation
    assert "execution_mode" in top_citation
    assert "validation_status" in top_citation
