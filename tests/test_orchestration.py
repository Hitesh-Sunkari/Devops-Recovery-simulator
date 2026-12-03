from unittest.mock import MagicMock

import pytest

from src.agents.adversary import AdversaryAgent
from src.agents.remediation import RemediationAgent
from src.agents.sentinel import SentinelAgent
from src.agents.system_intelligence import SystemIntelligenceAgent
from src.agents.incident_investigator import IncidentInvestigatorAgent
from src.agents.experiment_planner import ExperimentPlannerAgent
from src.agents.recovery import RecoveryAgent
from src.agents.validation import ValidationAgent
from src.state.schemas import (
    GraphState, MetricsSnapshot, FaultReport, FaultCategory, HealthStatus,
    RemediationCategory, HealingConfirmation,
)
from src.orchestration.graph import build_chaos_graph, build_5agent_pipeline
from evaluation.harness import EvaluationHarness
from evaluation.scenarios import generate_scenarios

DEP_GRAPH = {"cartservice": [], "frontend": ["cartservice"]}


def _stub_agents(fault_category=FaultCategory.POD_TERMINATION, remediation_succeeds=True):
    adversary = AdversaryAgent(client=MagicMock())
    adversary.propose_fault = MagicMock(return_value=FaultReport(
        message_id="f1", fault_category=fault_category, target_service="cartservice",
        target_namespace="chaos-demo", expected_observable_impact="x", blast_radius_fraction=0.1,
    ))
    remediation = RemediationAgent(client=MagicMock())
    remediation.diagnose_and_propose = MagicMock(return_value={
        "remediation_category": RemediationCategory.RESTART_BASED, "target_service": "cartservice",
        "action_command": "kubectl delete pod -l app=cartservice",
        "root_cause_summary": "x", "reasoning_trace": "x", "confidence": 0.9,
    })
    remediation.execute = MagicMock(return_value=HealingConfirmation(
        message_id="h1", related_diagnostic_request_id="d1",
        remediation_category=RemediationCategory.RESTART_BASED, action_taken="restart",
        dry_run_validated=True, success=remediation_succeeds,
    ))
    sentinel = SentinelAgent(auto_approve_callback=lambda f: True)
    return adversary, remediation, sentinel


def _build_graph(metrics_provider, adversary=None, remediation=None, sentinel=None, max_cycles=10):
    adversary = adversary or _stub_agents()[0]
    remediation = remediation or _stub_agents()[1]
    sentinel = sentinel or _stub_agents()[2]
    injected = []
    return build_chaos_graph(
        adversary=adversary, remediation=remediation, sentinel=sentinel,
        dependency_graph=DEP_GRAPH, namespace="chaos-demo",
        metrics_provider=metrics_provider,
        fault_injector=lambda f: injected.append(f.message_id),
        label_resolver=lambda s: {"app": s},
    ), injected


# -- termination guarantees (infinite-loop regression) ------------------------#

def test_graph_terminates_when_always_steady():
    adversary, remediation, sentinel = _stub_agents()
    graph, _ = _build_graph(lambda: MetricsSnapshot(error_rate=0.0), adversary, remediation, sentinel)
    result = graph.invoke(GraphState(scenario_id="t1", max_cycles=6), config={"recursion_limit": 100})
    assert result["cycle_count"] == 6
    assert result["terminated_reason"] == "max_cycles_reached"


def test_graph_terminates_when_always_critical():
    """Regression test: an earlier version of the orchestration graph could
    loop indefinitely if health never recovered (Critical -> rollback ->
    monitor -> Critical -> ...). The cycle cap at sentinel_monitor must bound
    this regardless of how many times rollback fires."""
    adversary, remediation, sentinel = _stub_agents()
    graph, _ = _build_graph(lambda: MetricsSnapshot(error_rate=0.9, p99_latency_ms=9000, pod_restarts=20),
                             adversary, remediation, sentinel)
    result = graph.invoke(GraphState(scenario_id="t2", max_cycles=6), config={"recursion_limit": 200})
    assert result["cycle_count"] == 6
    assert result["terminated_reason"] == "max_cycles_reached"


def test_graph_terminates_when_oscillating_steady_critical():
    """Regression test: oscillation between STEADY and CRITICAL (a real
    failure mode caught during integration testing) must still terminate."""
    calls = {"n": 0}
    def oscillating_metrics():
        calls["n"] += 1
        if calls["n"] % 2 == 0:
            return MetricsSnapshot(error_rate=0.8, p99_latency_ms=8000, pod_restarts=15)
        return MetricsSnapshot(error_rate=0.0)
    adversary, remediation, sentinel = _stub_agents()
    graph, _ = _build_graph(oscillating_metrics, adversary, remediation, sentinel)
    result = graph.invoke(GraphState(scenario_id="t3", max_cycles=8), config={"recursion_limit": 200})
    assert result["cycle_count"] == 8
    assert result["terminated_reason"] == "max_cycles_reached"


# -- routing correctness -------------------------------------------------------#

def test_graph_injects_fault_when_steady_and_approved():
    adversary, remediation, sentinel = _stub_agents()
    graph, injected = _build_graph(lambda: MetricsSnapshot(error_rate=0.0), adversary, remediation, sentinel, max_cycles=3)
    graph.invoke(GraphState(scenario_id="t4", max_cycles=3), config={"recursion_limit": 100})
    assert len(injected) >= 1


def test_graph_invokes_remediation_on_degraded():
    adversary, remediation, sentinel = _stub_agents()
    graph, _ = _build_graph(lambda: MetricsSnapshot(error_rate=0.10, p99_latency_ms=350),
                             adversary, remediation, sentinel, max_cycles=3)
    result = graph.invoke(GraphState(scenario_id="t5", max_cycles=3), config={"recursion_limit": 100})
    phases = [e.phase for e in result["experiment_log"]]
    assert "remediation" in phases


def test_graph_skips_injection_when_denied():
    adversary, remediation, sentinel = _stub_agents()
    sentinel._approval_gate._auto_approve_callback = lambda f: False  # force denial on high-risk-only path
    # Use a fault category considered high risk to force PENDING/DENIED path is not
    # directly testable without high-risk category; instead force budget to 0.
    graph, injected = _build_graph(lambda: MetricsSnapshot(error_rate=0.0), adversary, remediation, sentinel, max_cycles=3)
    state = GraphState(scenario_id="t6", max_cycles=3, blast_radius_budget_remaining=0.0)
    graph.invoke(state, config={"recursion_limit": 100})
    assert injected == []  # budget exhausted -> every proposal denied -> never injected


def test_harness_uses_5_agent_pipeline(monkeypatch):
    called = {"used": False}

    def fake_build_5agent_pipeline(*args, **kwargs):
        called["used"] = True
        return MagicMock()

    monkeypatch.setattr("evaluation.harness.build_5agent_pipeline", fake_build_5agent_pipeline, raising=False)

    harness = EvaluationHarness(mode="simulated")
    scenario = generate_scenarios()[0]

    results = harness._run_proposed_simulated(scenario, repetition=1)

    assert called["used"] is True
    assert results.arm == "proposed"


def test_build_5agent_pipeline_uses_all_methodology_agents():
    system = SystemIntelligenceAgent(auto_approve_callback=lambda f: True)
    system.analyze_system_state = MagicMock(return_value={"overall_status": "critical"})
    system.observe = MagicMock(return_value=HealthStatus.CRITICAL)

    incident = IncidentInvestigatorAgent(dependency_graph={"cartservice": []}, blast_radius_budget=0.3)
    incident.correlate_telemetry = MagicMock(return_value={
        "root_cause_service": "cartservice",
        "confidence": 0.95,
        "blast_radius_fraction": 0.1,
        "within_safety_budget": True,
        "affected_services": ["cartservice"],
        "evidence": "telemetry correlation",
    })
    incident.estimate_experiment_impact = MagicMock(return_value={
        "blast_radius_fraction": 0.1,
        "affected_services": ["cartservice"],
        "dependency_service_count": 10,
    })

    planner = ExperimentPlannerAgent(client=None)
    planner.plan_experiment = MagicMock(return_value=FaultReport(
        message_id="f-5agent",
        fault_category=FaultCategory.POD_TERMINATION,
        target_service="cartservice",
        target_namespace="chaos-demo",
        expected_observable_impact="simulated outage",
        blast_radius_fraction=0.1,
    ))

    recovery = RecoveryAgent(client=None)
    recovery.generate_and_rank_strategies = MagicMock(return_value=[{"strategy_id":"restart","confidence":1.0,
        "action":"kubectl delete pod -l app=cartservice"}])
    recovery.execute = MagicMock(return_value=HealingConfirmation(
        message_id="h-5agent",
        related_diagnostic_request_id="d-5agent",
        remediation_category=RemediationCategory.RESTART_BASED,
        action_taken="kubectl delete pod -l app=cartservice",
        dry_run_validated=True,
        success=True,
        root_cause_summary="restarted pod",
    ))

    validation = ValidationAgent()
    validation.evaluate_impact = MagicMock(return_value={"verification_passed": True, "status": "steady"})

    graph = build_5agent_pipeline(
        system_intelligence_agent=system,
        incident_investigator_agent=incident,
        experiment_planner_agent=planner,
        recovery_agent=recovery,
        validation_agent=validation,
        dependency_graph={"cartservice": []},
        namespace="chaos-demo",
        metrics_provider=lambda: MetricsSnapshot(error_rate=0.0, p99_latency_ms=50, pod_restarts=0),
        fault_injector=lambda fault: None,
        label_resolver=lambda service: {"app": service},
    )

    result = graph.invoke(GraphState(scenario_id="five-agent-check", max_cycles=3, health_status=HealthStatus.CRITICAL), config={"recursion_limit": 100})

    assert system.analyze_system_state.called
    assert incident.correlate_telemetry.called
    assert planner.plan_experiment.called, (result.get("baseline_safety_gate"), result.get("terminated_reason"), result.get("experiment_log"))
    assert recovery.generate_and_rank_strategies.called or recovery.execute.called
    assert validation.evaluate_impact.called
    assert result["scenario_id"] == "five-agent-check"


def test_five_agent_pipeline_blocks_injection_when_baseline_has_degraded_service():
    system = SystemIntelligenceAgent()
    system.analyze_system_state = MagicMock(return_value={
        "overall_status": "degraded",
        "degraded_services": [{"service": "cartservice", "status": "degraded"}],
        "monitored_services_count": 1,
        "metrics_available_count": 1,
        "unavailable_services": [],
        "reasoning_summary": "cartservice is degraded before injection",
    })
    system.observe = MagicMock(return_value=HealthStatus.DEGRADED)
    incident = IncidentInvestigatorAgent(dependency_graph={"cartservice": []})
    incident.correlate_telemetry = MagicMock(return_value={
        "root_cause_service": "cartservice",
        "blast_radius_fraction": 0.1,
        "within_safety_budget": True,
        "affected_services": ["cartservice"],
        "evidence": "baseline anomaly",
    })
    planner = ExperimentPlannerAgent(client=None)
    planner.plan_experiment = MagicMock()
    recovery = RecoveryAgent()
    validation = ValidationAgent()
    injected = []
    graph = build_5agent_pipeline(
        system_intelligence_agent=system,
        incident_investigator_agent=incident,
        experiment_planner_agent=planner,
        recovery_agent=recovery,
        validation_agent=validation,
        dependency_graph={"cartservice": []},
        namespace="chaos-demo",
        metrics_provider=lambda: MetricsSnapshot(error_rate=0.10, p99_latency_ms=500),
        fault_injector=lambda fault: injected.append(fault),
        label_resolver=lambda service: {"app": service},
    )

    result = graph.invoke(GraphState(
        scenario_id="baseline-anomaly-check",
        target_service="cartservice",
        max_cycles=3,
    ), config={"recursion_limit": 100})

    assert injected == []
    assert not planner.plan_experiment.called
    assert result["baseline_safety_gate"]["allowed"] is False
    assert result["terminated_reason"] == "unsafe_or_unobservable_baseline"
