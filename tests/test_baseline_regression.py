"""
Smoke-import regression test suite.

Ensures that modifications, documentation additions, and new Phase 2 modules
did not accidentally break imports or core functionality in the baseline framework.
"""
from __future__ import annotations

import pytest


def test_baseline_agents_importable():
    from src.agents.adversary import AdversaryAgent
    from src.agents.sentinel import SentinelAgent
    from src.agents.remediation import RemediationAgent
    from src.agents.anomaly_detector import AnomalyDetectorAgent
    from src.agents.llm_client import invoke_structured, LLMParseError, build_reasoning_client

    assert AdversaryAgent is not None
    assert SentinelAgent is not None
    assert RemediationAgent is not None
    assert AnomalyDetectorAgent is not None
    assert callable(invoke_structured)
    assert issubclass(LLMParseError, Exception)
    assert callable(build_reasoning_client)


def test_baseline_orchestration_importable():
    from src.orchestration.graph import build_chaos_graph
    assert callable(build_chaos_graph)


def test_baseline_state_schemas_importable():
    from src.state.schemas import (
        GraphState,
        FaultCategory,
        RemediationCategory,
        DiagnosticRequest,
        MetricsSnapshot,
        HealthStatus,
        AuthorizationDecision,
        FaultReport,
    )
    assert GraphState is not None
    assert FaultCategory is not None
    assert RemediationCategory is not None
    assert DiagnosticRequest is not None
    assert MetricsSnapshot is not None
    assert HealthStatus is not None
    assert AuthorizationDecision is not None
    assert FaultReport is not None


def test_baseline_safety_guardrails_importable():
    from src.safety.guardrails import (
        enforce_fault_whitelist,
        enforce_remediation_whitelist,
        SafetyViolation,
        BlastRadiusGuard,
        HumanApprovalGate,
        RollbackController,
        ManifestValidator,
    )
    assert callable(enforce_fault_whitelist)
    assert callable(enforce_remediation_whitelist)
    assert issubclass(SafetyViolation, Exception)
    assert BlastRadiusGuard is not None
    assert HumanApprovalGate is not None
    assert RollbackController is not None
    assert ManifestValidator is not None


def test_baseline_tools_importable():
    from src.tools.chaos_mesh_tools import inject_fault, delete_experiment
    from src.tools.kubernetes_tools import list_pods, delete_pod
    from src.tools.prometheus_tools import collect_metrics_snapshot, get_prometheus_client

    assert callable(inject_fault)
    assert callable(delete_experiment)
    assert callable(list_pods)
    assert callable(delete_pod)
    assert callable(collect_metrics_snapshot)
    assert callable(get_prometheus_client)


def test_baseline_evaluation_importable():
    from evaluation.harness import EvaluationHarness
    from evaluation.scenarios import generate_scenarios, generate_emergent_scenarios

    assert EvaluationHarness is not None
    assert callable(generate_scenarios)
    assert callable(generate_emergent_scenarios)
