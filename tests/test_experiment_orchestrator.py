"""
Tests for Phase 3.4 — Automated Chaos Experiment Execution & Recovery Validation.

Verifies end-to-end safe failure simulation, evidence-based validation invariants,
fault gating, five-agent recovery integration, and verified ownership cleanup.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.environment.models import (
    ClusterContextInfo,
    EndToEndExperimentRecord,
    ExperimentOutcome,
    SafetyBudget,
)
from src.orchestration.experiment_orchestrator import SafeExperimentOrchestrator
from src.state.schemas import MetricsSnapshot


def live_pipeline_trace(*, validation_passed=True, post_metrics=None):
    post_metrics = post_metrics or MetricsSnapshot(
        error_rate=0.0, p99_latency_ms=50.0, metrics_available=True
    ).model_dump(mode="json")
    baseline = MetricsSnapshot(
        error_rate=0.0, p99_latency_ms=45.0, metrics_available=True
    ).model_dump(mode="json")
    fault = MetricsSnapshot(
        error_rate=0.45, p99_latency_ms=800.0, metrics_available=True
    ).model_dump(mode="json")
    return {
        "experiment_log": [
            {"phase": "system_intelligence", "detail": {"metrics": baseline}},
            {"phase": "experiment_planner", "detail": {"decision": "approved"}},
            {"phase": "fault_injector", "detail": {
                "target_service": "frontend", "resource_created": True,
                "activation_verified": True,
            }},
            {"phase": "system_intelligence", "detail": {"metrics": fault}},
        ],
        "current_metrics": post_metrics,
        "health_status": "steady" if validation_passed else "recovering",
        "fault_cleanup": {"attempted": True, "verified": True, "resource_removed": True},
        "validation_result": {"verification_passed": validation_passed},
        "healing_confirmations": [{"action_taken": "typed rollout restart"}],
    }


@pytest.fixture
def mock_k8s_env(tmp_path):
    """Fixture providing isolated mock k8s clients and temporary results directory."""
    mock_core = MagicMock()
    mock_apps = MagicMock()
    mock_custom = MagicMock()
    mock_prom = MagicMock()

    # Default namespace read returns owned namespace mock
    def make_ns(run_id="run-test"):
        ns = MagicMock()
        ns.metadata.labels = {
            "app.kubernetes.io/managed-by": "devops-recovery-simulator",
            "chaos.devops.io/ephemeral": "true",
            "chaos.devops.io/run-id": run_id,
        }
        return ns

    mock_core.read_namespace.side_effect = lambda name: make_ns(name.replace("chaos-sandbox-", ""))

    # Default prometheus returns healthy/fresh baseline
    now = time.time()
    def mock_query(query):
        if query == "up":
            return [{"value": [now, "1"]}]
        return [{"value": [now, "15.0"]}]

    mock_prom.custom_query.side_effect = mock_query

    orchestrator = SafeExperimentOrchestrator(
        budget=SafetyBudget(),
        results_dir=tmp_path / "results",
        core_v1=mock_core,
        apps_v1=mock_apps,
        custom_api=mock_custom,
        prom_client=mock_prom,
    )
    return orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path


# --------------------------------------------------------------------------- #
# 1. Successful End-to-End Orchestration
# --------------------------------------------------------------------------- #

def test_successful_end_to_end_orchestration(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    # Anomaly observation returns degraded metrics during fault, then healthy post-recovery
    call_count = {"count": 0}
    def mock_metrics_snapshot(client, service, namespace, **kwargs):
        call_count["count"] += 1
        if call_count["count"] == 1:
            # Baseline pre-fault
            return MetricsSnapshot(error_rate=0.0, p99_latency_ms=45.0, metrics_available=True)
        elif call_count["count"] == 2:
            # Anomaly during fault
            return MetricsSnapshot(error_rate=0.45, p99_latency_ms=800.0, metrics_available=True)
        else:
            # Healthy post-recovery
            return MetricsSnapshot(error_rate=0.0, p99_latency_ms=50.0, metrics_available=True)

    mock_harness = MagicMock()
    mock_run_res = MagicMock(
        recovered=True, vulnerability_detected=True, ttr_seconds=12.0,
        notes="Restarted failed frontend pods", trace_data=live_pipeline_trace(),
    )
    mock_harness.run_proposed_framework.return_value = mock_run_res

    with patch("src.tools.prometheus_tools.collect_metrics_snapshot", side_effect=mock_metrics_snapshot):
        record = orchestrator.run_experiment(
            operator_identity="sre-operator",
            target_service="frontend",
            fault_category="pod_termination",
            mode="live",
            operator_approved=True,
            observation_window_seconds=0.1,
            harness_factory=lambda ns, rdir: mock_harness,
        )

    assert record.outcome == ExperimentOutcome.RECOVERED, (record.errors, record.trace_summary[-10:])
    assert record.fault_injected is True
    assert record.anomaly_observed is True
    assert record.validation_passed is True
    assert record.ttr_seconds is not None and record.ttr_seconds >= 0.0
    assert record.cleanup_verified is True
    assert record.fault_cleanup_verified is True
    assert "typed rollout restart" in (record.recovery_action or "")

    # Verify persistence
    results_file = tmp_path / "results" / "experiments.json"
    assert results_file.exists()
    with open(results_file, "r") as f:
        data = json.load(f)
        assert len(data) == 1
        assert data[0]["outcome"] == "RECOVERED"
        assert data[0]["fault_cleanup_verified"] is True


def test_live_orchestrator_rejects_recovery_without_verified_fault_cleanup(mock_k8s_env):
    orchestrator, *_ = mock_k8s_env
    trace = live_pipeline_trace()
    trace["fault_cleanup"] = {"attempted": True, "verified": False, "error": "resource remains"}
    mock_harness = MagicMock()
    mock_harness.run_proposed_framework.return_value = MagicMock(
        recovered=True, vulnerability_detected=True, ttr_seconds=12.0,
        notes="recovered", trace_data=trace,
    )

    with patch(
        "src.tools.prometheus_tools.collect_metrics_snapshot",
        return_value=MetricsSnapshot(error_rate=0.0, p99_latency_ms=45.0, metrics_available=True),
    ):
        record = orchestrator.run_experiment(
            operator_identity="sre-operator",
            target_service="frontend",
            fault_category="pod_termination",
            mode="live",
            operator_approved=True,
            observation_window_seconds=0.0,
            harness_factory=lambda ns, rdir: mock_harness,
        )

    assert record.outcome == ExperimentOutcome.VALIDATION_FAILED
    assert record.fault_cleanup_verified is False
    assert record.validation_passed is False


def test_end_to_end_network_latency_uses_bounded_scenario_parameters(mock_k8s_env):
    orchestrator, *_ = mock_k8s_env
    snapshots = iter([
        MetricsSnapshot(error_rate=0.0, p99_latency_ms=45.0, metrics_available=True),
        MetricsSnapshot(error_rate=0.0, p99_latency_ms=245.0, metrics_available=True),
        MetricsSnapshot(error_rate=0.0, p99_latency_ms=50.0, metrics_available=True),
    ])
    mock_harness = MagicMock()
    mock_harness.run_proposed_framework.return_value = MagicMock(
        recovered=True, vulnerability_detected=True, ttr_seconds=12.0,
        notes="bounded network latency scenario", trace_data=live_pipeline_trace(),
    )

    with patch("src.tools.prometheus_tools.collect_metrics_snapshot", side_effect=lambda *a, **k: next(snapshots)):
        orchestrator.run_experiment(
            operator_identity="sre-operator",
            target_service="paymentservice",
            fault_category="network_latency",
            mode="live",
            operator_approved=True,
            observation_window_seconds=0.05,
            harness_factory=lambda ns, rdir: mock_harness,
        )

    scenario = mock_harness.run_proposed_framework.call_args.args[0]
    assert scenario.target_service == "paymentservice"
    assert scenario.parameters == {"latency_ms": 200, "jitter_ms": 20}


# --------------------------------------------------------------------------- #
# 2. Missing or Stale Telemetry Blocks Experiment
# --------------------------------------------------------------------------- #

def test_missing_or_stale_telemetry_blocks_experiment(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    # Prom returns stale metrics (> 180s old)
    old_ts = time.time() - 300.0
    mock_prom.custom_query.side_effect = lambda q: [{"value": [old_ts, "10.0"]}]

    record = orchestrator.run_experiment(
        operator_identity="sre-operator",
        target_service="frontend",
        mode="live",
        operator_approved=True,
        observation_window_seconds=0.1,
    )

    assert record.outcome == ExperimentOutcome.BLOCKED
    assert record.fault_injected is False
    assert any("Telemetry verification failed" in err for err in record.errors)
    # Fault must never be injected when telemetry fails
    assert not mock_custom.create_namespaced_custom_object.called


# --------------------------------------------------------------------------- #
# 3. Unobserved Fault Blocks Recovery Claim
# --------------------------------------------------------------------------- #

def test_unobserved_fault_blocks_recovery_claim(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    # Metric snapshot continuously returns perfectly healthy metrics (no anomaly observed)
    healthy_snapshot = MetricsSnapshot(error_rate=0.0, p99_latency_ms=30.0, metrics_available=True)
    mock_harness = MagicMock()
    mock_harness.run_proposed_framework.return_value = MagicMock(
        recovered=False, vulnerability_detected=False, execution_error=None,
        notes="Inconclusive: no anomaly observed", trace_data=live_pipeline_trace(validation_passed=False),
    )

    with patch("src.tools.prometheus_tools.collect_metrics_snapshot", return_value=healthy_snapshot):
        record = orchestrator.run_experiment(
            operator_identity="sre-operator",
            target_service="frontend",
            mode="live",
            operator_approved=True,
            observation_window_seconds=0.05,
            harness_factory=lambda ns, rdir: mock_harness,
        )

    assert record.outcome == ExperimentOutcome.ANOMALY_NOT_OBSERVED
    assert record.fault_injected is True
    assert record.anomaly_observed is False
    assert record.validation_passed is False
    assert record.ttr_seconds is None
    # Cleanup still executed
    assert record.cleanup_verified is True


# --------------------------------------------------------------------------- #
# 4. Rejected or Unsafe Cluster Context
# --------------------------------------------------------------------------- #

def test_rejected_or_unsafe_cluster_context(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    record = orchestrator.run_experiment(
        operator_identity="sre-operator",
        target_service="frontend",
        mode="live",
        operator_approved=True,
        custom_context="arn:aws:eks:us-east-1:123456789:cluster/production-cluster",
    )

    assert record.outcome == ExperimentOutcome.BLOCKED
    assert any("Cluster context safety check rejected" in err for err in record.errors)
    assert not mock_core.create_namespace.called
    assert not mock_custom.create_namespaced_custom_object.called


# --------------------------------------------------------------------------- #
# 5. Excessive Blast Radius Blocked
# --------------------------------------------------------------------------- #

def test_excessive_blast_radius_blocked(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    # Safety budget max is 0.30; requesting 0.50 must be blocked by the chaos authorizer
    record = orchestrator.run_experiment(
        operator_identity="sre-operator",
        target_service="frontend",
        mode="live",
        operator_approved=True,
        blast_radius_fraction=0.50,
        observation_window_seconds=0.1,
    )

    assert record.outcome == ExperimentOutcome.BLOCKED
    assert record.fault_injected is False
    assert any("Live chaos gate rejected" in err for err in record.errors)
    assert not mock_custom.create_namespaced_custom_object.called


# --------------------------------------------------------------------------- #
# 6. Failed Fault Injection Triggers Safe Rollback
# --------------------------------------------------------------------------- #

def test_failed_fault_injection_triggers_rollback(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    mock_harness = MagicMock()
    mock_harness.run_proposed_framework.side_effect = RuntimeError("Fault injection failed: Chaos CRD webhook rejected request")

    record = orchestrator.run_experiment(
        operator_identity="sre-operator",
        target_service="frontend",
        mode="live",
        operator_approved=True,
        observation_window_seconds=0.1,
        harness_factory=lambda ns, rdir: mock_harness,
    )

    assert record.outcome == ExperimentOutcome.INJECTION_FAILED
    assert record.fault_injected is False
    assert any("pipeline error" in err for err in record.errors)
    # Verifies sandbox cleanup ran despite injection failure
    assert record.cleanup_verified is True


# --------------------------------------------------------------------------- #
# 7. Recovery Failure Triggers RECOVERY_FAILED
# --------------------------------------------------------------------------- #

def test_recovery_failure_triggers_recovery_failed(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    anomaly_snapshot = MetricsSnapshot(error_rate=0.55, p99_latency_ms=900.0, metrics_available=True)

    # Recovery pipeline reports failure (could not restart or restore)
    mock_harness = MagicMock()
    mock_run_res = MagicMock(
        recovered=False, vulnerability_detected=True, notes="Failed to converge",
        trace_data=live_pipeline_trace(validation_passed=False),
    )
    mock_harness.run_proposed_framework.return_value = mock_run_res

    with patch("src.tools.prometheus_tools.collect_metrics_snapshot", return_value=anomaly_snapshot):
        record = orchestrator.run_experiment(
            operator_identity="sre-operator",
            target_service="frontend",
            mode="live",
            operator_approved=True,
            observation_window_seconds=0.05,
            harness_factory=lambda ns, rdir: mock_harness,
        )

    assert record.outcome == ExperimentOutcome.RECOVERY_FAILED
    assert record.anomaly_observed is True
    assert record.validation_passed is False
    assert record.cleanup_verified is True


# --------------------------------------------------------------------------- #
# 8. Degraded / Stale Post-Recovery Telemetry Fails Validation
# --------------------------------------------------------------------------- #

def test_stale_post_recovery_evidence_fails_validation(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    # 1: Baseline, 2: Anomaly, 3: Degraded post-recovery (health score < 70)
    snapshots = [
        MetricsSnapshot(error_rate=0.0, p99_latency_ms=40.0, metrics_available=True),
        MetricsSnapshot(error_rate=0.40, p99_latency_ms=750.0, metrics_available=True),
        MetricsSnapshot(error_rate=0.25, p99_latency_ms=650.0, pod_restarts=3, metrics_available=True),
    ]

    mock_harness = MagicMock()
    # Agent claims recovery, but telemetry reveals degraded state!
    degraded = MetricsSnapshot(
        error_rate=0.25, p99_latency_ms=650.0, pod_restarts=3, metrics_available=True
    ).model_dump(mode="json")
    mock_run_res = MagicMock(
        recovered=True, vulnerability_detected=True, notes="Applied rollout",
        trace_data=live_pipeline_trace(validation_passed=False, post_metrics=degraded),
    )
    mock_harness.run_proposed_framework.return_value = mock_run_res

    with patch("src.tools.prometheus_tools.collect_metrics_snapshot", side_effect=snapshots):
        record = orchestrator.run_experiment(
            operator_identity="sre-operator",
            target_service="frontend",
            mode="live",
            operator_approved=True,
            observation_window_seconds=0.05,
            harness_factory=lambda ns, rdir: mock_harness,
        )

    assert record.outcome == ExperimentOutcome.VALIDATION_FAILED
    assert record.anomaly_observed is True
    assert record.validation_passed is False
    assert any("independent passing validation" in err for err in record.errors)
    # Must NEVER mark RECOVERED when post-telemetry is degraded
    assert record.ttr_seconds is None


# --------------------------------------------------------------------------- #
# 9. Cancellation and Timeout Handling
# --------------------------------------------------------------------------- #

def test_cancellation_and_timeout_safe_cleanup(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    cancel_evt = threading.Event()
    cancel_evt.set()  # Cancelled before start

    record = orchestrator.run_experiment(
        operator_identity="sre-operator",
        target_service="frontend",
        mode="live",
        operator_approved=True,
        cancel_event=cancel_evt,
    )

    assert record.outcome == ExperimentOutcome.CANCELLED
    assert record.fault_injected is False


# --------------------------------------------------------------------------- #
# 10. Ownership Mismatch and Cleanup Failure
# --------------------------------------------------------------------------- #

def test_ownership_mismatch_cleanup_preserves_resources(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    # Namespace metadata has a different run-id (ownership mismatch)
    foreign_ns = MagicMock()
    foreign_ns.metadata.labels = {
        "app.kubernetes.io/managed-by": "devops-recovery-simulator",
        "chaos.devops.io/ephemeral": "true",
        "chaos.devops.io/run-id": "foreign-unauthorized-run-id",
    }
    mock_core.read_namespace.side_effect = None
    mock_core.read_namespace.return_value = foreign_ns

    record = orchestrator.run_experiment(
        operator_identity="sre-operator",
        target_service="frontend",
        mode="simulated",
        simulate_recovery=True,
    )

    # Cleanup must refuse deletion due to ownership mismatch
    assert record.cleanup_verified is False
    # delete_namespace must NOT be called for foreign namespace
    assert not mock_core.delete_namespace.called


# --------------------------------------------------------------------------- #
# 11. Concurrent Experiment Isolation
# --------------------------------------------------------------------------- #

def test_concurrent_experiment_isolation(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    results = []
    def run_worker(svc, sim_rec):
        rec = orchestrator.run_experiment(
            operator_identity="worker-op",
            target_service=svc,
            mode="simulated",
            simulate_recovery=sim_rec,
        )
        results.append(rec)

    t1 = threading.Thread(target=run_worker, args=("cartservice", True))
    t2 = threading.Thread(target=run_worker, args=("frontend", False))

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(results) == 2
    exp1, exp2 = results[0], results[1]
    assert exp1.experiment_id != exp2.experiment_id
    assert exp1.run_id != exp2.run_id
    # One succeeded, one failed as simulated
    outcomes = {exp1.outcome, exp2.outcome}
    assert ExperimentOutcome.RECOVERED in outcomes
    assert ExperimentOutcome.RECOVERY_FAILED in outcomes


# --------------------------------------------------------------------------- #
# 12. Simulated Mode Verification
# --------------------------------------------------------------------------- #

def test_simulated_mode_full_lifecycle(mock_k8s_env):
    orchestrator, mock_core, mock_apps, mock_custom, mock_prom, tmp_path = mock_k8s_env

    record = orchestrator.run_experiment(
        operator_identity="sim-operator",
        target_service="paymentservice",
        fault_category="pod_termination",
        mode="simulated",
    )

    assert record.outcome == ExperimentOutcome.RECOVERED, (record.errors, record.trace_summary[-10:])
    assert record.ttr_seconds is not None and record.ttr_seconds >= 0.0
    assert record.fault_injected is True
    assert record.anomaly_observed is True
    assert record.validation_passed is True


# --------------------------------------------------------------------------- #
# 13. Dashboard REST API Endpoints Verification
# --------------------------------------------------------------------------- #

def test_dashboard_api_experiment_endpoints():
    from src.dashboard.server import DashboardRequestHandler, _EXPERIMENT_ORCHESTRATOR

    handler = DashboardRequestHandler.__new__(DashboardRequestHandler)
    responses = []
    handler._send_json = lambda data, status=200: responses.append((data, status))

    # 1. Start experiment
    handler._api_experiment_start({
        "operator_identity": "test-operator",
        "target_service": "frontend",
        "fault_category": "pod_termination",
        "mode": "simulated",
    })
    assert len(responses) == 1
    start_resp, status = responses[-1]
    assert status == 200
    assert start_resp["status"] == "STARTED"
    exp_id = start_resp["experiment_id"]
    assert exp_id.startswith("exp-")

    # Wait briefly for simulated run to finish
    time.sleep(0.5)

    # 2. Query status
    handler._api_experiment_status({"experiment_id": [exp_id]})
    status_resp, status = responses[-1]
    assert status == 200
    assert status_resp["found"] is True

    # 3. Retrieve results
    handler._api_experiment_results()
    results_resp, status = responses[-1]
    assert status == 200
    assert "experiments" in results_resp

    # 4. Cancel experiment
    handler._api_experiment_cancel({"experiment_id": exp_id})
    cancel_resp, status = responses[-1]
    assert status == 200
    assert cancel_resp["experiment_id"] == exp_id


def test_dashboard_blocks_live_experiment_without_explicit_operator_approval():
    from src.dashboard.server import DashboardRequestHandler

    handler = DashboardRequestHandler.__new__(DashboardRequestHandler)
    responses = []
    handler._send_json = lambda data, status=200: responses.append((data, status))
    handler._api_experiment_start({
        "operator_identity": "test-operator",
        "target_service": "paymentservice",
        "fault_category": "network_latency",
        "mode": "live",
    })
    assert responses[0][1] == 403
    assert responses[0][0]["status"] == "BLOCKED"
