"""
Comprehensive verification test suite for Unpredictable / Novel Failure Detection & Remediation.

Verifies:
1. AnomalyDetectorAgent: LLM reasoning detects novel anomalies from cross-service metric snapshots.
2. DynamicCommandValidator: Safety guardrails validate/block open-ended LLM kubectl/helm commands.
3. AdversaryAgent (Exploratory Mode): LLM proposes novel fault vectors (HTTPChaos, DNSChaos, etc.).
4. RemediationAgent (Dynamic Mode): LLM synthesizes and executes safe custom dynamic remediations.
5. End-to-end Scenario Simulation: Emergent failure injection -> Anomaly Discovery -> Dynamic Fix.
"""
import json
import pytest
from unittest.mock import MagicMock, patch

from src.agents.anomaly_detector import AnomalyDetectorAgent
from src.agents.adversary import AdversaryAgent
from src.agents.remediation import RemediationAgent
from src.agents.sentinel import SentinelAgent
from src.safety.guardrails import DynamicCommandValidator
from src.state.schemas import (
    FaultCategory, RemediationCategory, HealthStatus, MetricsSnapshot,
    DiagnosticRequest, AnomalyReport, FaultReport
)
from evaluation.scenarios import generate_emergent_scenarios
from evaluation.harness import FaultSimulator


class _FakeLLMClient:
    """Mock LLM that returns a pre-configured response string."""
    def __init__(self, response_text: str):
        self.response_text = response_text

    def invoke(self, messages):
        mock_resp = MagicMock()
        mock_resp.content = self.response_text
        return mock_resp


# --------------------------------------------------------------------------- #
# 1. Anomaly Discovery Agent Tests
# --------------------------------------------------------------------------- #

def test_anomaly_detector_identifies_novel_cascading_failure():
    llm_payload = {
        "anomalies": [
            {
                "anomaly_type": "cascading_queue_overflow",
                "description": "Slow downstream paymentservice is causing cartservice connection queues to overflow.",
                "affected_services": ["cartservice", "paymentservice"],
                "evidence_metrics": {"error_rate": 0.08, "p99_latency_ms": 1200.0},
                "confidence": 0.92,
                "is_novel": True,
                "suggested_fault_category": None,
                "suggested_remediation": "kubectl rollout restart deployment/cartservice -n chaos-demo",
                "reasoning_trace": "Correlated error spike between cart and payment services indicates cascading backpressure."
            }
        ]
    }
    detector = AnomalyDetectorAgent(client=_FakeLLMClient(json.dumps(llm_payload)))
    
    all_metrics = {
        "cartservice": MetricsSnapshot(error_rate=0.08, p99_latency_ms=1200.0),
        "paymentservice": MetricsSnapshot(error_rate=0.04, p99_latency_ms=2500.0),
        "frontend": MetricsSnapshot(error_rate=0.01, p99_latency_ms=100.0),
    }
    dep_graph = {"frontend": ["cartservice"], "cartservice": ["paymentservice"]}
    
    reports = detector.discover(all_metrics, dep_graph)
    assert len(reports) == 1
    report = reports[0]
    assert report.is_novel is True
    assert report.anomaly_type == "cascading_queue_overflow"
    assert "cartservice" in report.affected_services
    assert report.confidence == 0.92


def test_anomaly_detector_filters_low_confidence_detections():
    llm_payload = {
        "anomalies": [
            {
                "anomaly_type": "spurious_noise",
                "description": "Possible jitter",
                "affected_services": ["frontend"],
                "evidence_metrics": {},
                "confidence": 0.35,  # Below default min_confidence 0.6
                "is_novel": True,
            }
        ]
    }
    detector = AnomalyDetectorAgent(client=_FakeLLMClient(json.dumps(llm_payload)))
    reports = detector.discover({"frontend": MetricsSnapshot()}, {})
    assert len(reports) == 0  # Filtered out due to confidence < 0.6


# --------------------------------------------------------------------------- #
# 2. Dynamic Command Validator Safety Guardrails
# --------------------------------------------------------------------------- #

def test_dynamic_validator_allows_safe_commands():
    validator = DynamicCommandValidator()
    
    safe_commands = [
        "kubectl rollout restart deployment/cartservice -n chaos-demo",
        "kubectl scale deployment/paymentservice --replicas=3 -n chaos-demo",
        "kubectl set env deployment/currencyservice PORT=7070 -n chaos-demo",
        "kubectl delete pod -l app=redis-cart -n chaos-demo",
        "helm rollback payment-release -n chaos-demo",
    ]
    for cmd in safe_commands:
        is_safe, reason = validator.validate(cmd, allowed_namespace="chaos-demo")
        assert is_safe is True, f"Failed on safe command: {cmd} (reason: {reason})"


def test_dynamic_validator_blocks_dangerous_operations():
    validator = DynamicCommandValidator()
    
    dangerous_commands = [
        "kubectl delete namespace chaos-demo",
        "kubectl delete deployment --all -n chaos-demo",
        "rm -rf /var/log && kubectl rollout restart deployment/frontend -n chaos-demo",
        "kubectl rollout restart deployment/cartservice -n default",  # wrong namespace
        "kubectl rollout restart deployment/cartservice",  # missing namespace
        "kubectl run evil --image=alpine --privileged -n chaos-demo",  # privilege escalation
    ]
    for cmd in dangerous_commands:
        is_safe, reason = validator.validate(cmd, allowed_namespace="chaos-demo")
        assert is_safe is False, f"Dangerous command was incorrectly allowed: {cmd}"


# --------------------------------------------------------------------------- #
# 3. Exploratory Adversary Proposing Novel Faults
# --------------------------------------------------------------------------- #

def test_adversary_proposes_exploratory_http_chaos():
    llm_payload = {
        "chaos_type": "HTTPChaos",
        "target_service": "cartservice",
        "parameters": {"abort": True, "abort_code": 503, "duration": "45s"},
        "predicted_propagation": ["frontend"],
        "expected_observable_impact": "HTTP 503 Service Unavailable on cart API endpoints",
        "reasoning_trace": "Testing API resilience to unannounced upstream microservice 503 errors.",
        "blast_radius_fraction": 0.10,
    }
    adversary = AdversaryAgent(client=_FakeLLMClient(json.dumps(llm_payload)))
    
    fault = adversary.propose_exploratory_fault(
        dependency_graph={"frontend": ["cartservice"]},
        experiment_history=[],
        anomaly_reports=[],
        namespace="chaos-demo",
    )
    assert fault.fault_category == FaultCategory.EMERGENT
    assert fault.target_service == "cartservice"
    assert fault.parameters["chaos_type"] == "HTTPChaos"
    assert fault.parameters["abort_code"] == 503


# --------------------------------------------------------------------------- #
# 4. Remediation Agent Dynamic Healing
# --------------------------------------------------------------------------- #

def test_remediation_diagnoses_novel_anomaly_dynamically():
    llm_payload = {
        "remediation_category": "dynamic",
        "target_service": "paymentservice",
        "action_command": "kubectl rollout restart deployment/paymentservice -n chaos-demo",
        "action_commands": ["kubectl rollout restart deployment/paymentservice -n chaos-demo"],
        "root_cause_summary": "HTTP 503 errors observed on payment gRPC handler.",
        "reasoning_trace": "Dynamic diagnosis: Restarting deployment to re-establish clean connection pools.",
        "confidence": 0.88,
    }
    remediation = RemediationAgent(client=_FakeLLMClient(json.dumps(llm_payload)))
    diag = DiagnosticRequest(
        message_id="diag-1",
        affected_services=["paymentservice"],
        anomalous_metrics={"error_rate": 0.15},
        severity=HealthStatus.DEGRADED,
    )
    
    proposal = remediation.diagnose_novel_anomaly(diag, "Unpredictable HTTP 503 anomaly")
    assert proposal["remediation_category"] == RemediationCategory.DYNAMIC
    assert "paymentservice" in proposal["target_service"]


# --------------------------------------------------------------------------- #
# 5. End-to-End Simulation of Emergent Scenario
# --------------------------------------------------------------------------- #

def test_emergent_scenario_simulation_lifecycle():
    scenarios = generate_emergent_scenarios(namespace="chaos-demo")
    assert len(scenarios) >= 5
    
    # Pick scenario emergent-01 (HTTPChaos 503 abort)
    scenario = next(s for s in scenarios if s.scenario_id == "emergent-01")
    sim = FaultSimulator(scenario)
    
    # Before injection -> healthy
    metrics_before = sim.tick_metrics()
    assert metrics_before.error_rate == 0.0
    
    # Inject emergent fault -> degraded
    sim.inject()
    metrics_degraded = sim.tick_metrics()
    assert metrics_degraded.error_rate > 0.0  # Anomaly detected!
    
    # Remediate via dynamic action
    success = sim.remediate("dynamic")
    assert success is True
    
    # After remediation -> healthy again
    metrics_recovered = sim.tick_metrics()
    assert metrics_recovered.error_rate == 0.0
