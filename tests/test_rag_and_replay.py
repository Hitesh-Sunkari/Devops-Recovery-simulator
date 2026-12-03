"""
Unit and integration tests for RAG Knowledge Store, Closed-Loop Memory, and Experiment Replay.
"""
from __future__ import annotations

import json
import time
from unittest.mock import MagicMock, patch

import pytest

from src.rag.models import KnowledgeCategory, KnowledgeDocument, RetrievalResult
from src.rag.knowledge_store import KnowledgeStore
from src.environment.models import (
    EndToEndExperimentRecord,
    ExperimentOutcome,
)
from src.orchestration.experiment_orchestrator import SafeExperimentOrchestrator
from src.agents.recovery import RecoveryAgent
from src.dashboard.server import DashboardRequestHandler


def test_knowledge_store_initialization_defaults(tmp_path):
    """Verify standard SRE runbooks and blast-radius policies are loaded on initialization."""
    ks = KnowledgeStore(storage_dir=tmp_path)
    status = ks.get_status()

    assert status["total_documents"] >= 6
    assert status["documents_by_category"]["runbook"] >= 3
    assert status["documents_by_category"]["policy"] >= 2
    assert status["verified_incident_records"] == 0

    # Query for pod restart runbook
    results = ks.search("pod termination crashlooprestart restart", service="frontend")
    assert len(results) > 0
    top = results[0]
    assert "pod" in top.document.doc_id.lower() or "rb" in top.document.doc_id.lower()
    assert top.score > 0.0


def test_knowledge_store_repository_isolation(tmp_path):
    """Verify repository-specific documentation is isolated and cannot contaminate other projects."""
    ks = KnowledgeStore(storage_dir=tmp_path)

    # Ingest document for Repo A
    doc_a = KnowledgeDocument(
        doc_id="CFG-REPO-A",
        title="Custom Architecture for Repo A",
        category=KnowledgeCategory.ARCHITECTURE_CONFIG,
        content="Service 'checkout' connects to Redis on port 6380 with TLS enabled.",
        applicable_services=["checkout"],
        source_repo="https://github.com/org/repo-a",
    )
    assert ks.ingest_document(doc_a) is True

    # Search Repo A — should find CFG-REPO-A
    res_a = ks.search("Redis TLS port 6380", repo_url="https://github.com/org/repo-a")
    doc_ids_a = [r.document.doc_id for r in res_a]
    assert "CFG-REPO-A" in doc_ids_a

    # Search Repo B — must NOT find CFG-REPO-A (strict repository isolation)
    res_b = ks.search("Redis TLS port 6380", repo_url="https://github.com/org/repo-b")
    doc_ids_b = [r.document.doc_id for r in res_b]
    assert "CFG-REPO-A" not in doc_ids_b

    # Global runbook should still be accessible to Repo B
    res_global = ks.search("pod termination restart", repo_url="https://github.com/org/repo-b")
    assert any(r.document.category == KnowledgeCategory.RUNBOOK for r in res_global)


def test_closed_loop_memory_invariants(tmp_path):
    """Verify that only independently verified successful recoveries are recorded in memory."""
    ks = KnowledgeStore(storage_dir=tmp_path)

    # 1. Unrecovered / Failed experiment must be rejected
    failed_record = EndToEndExperimentRecord(
        experiment_id="exp-failed-01",
        run_id="run-failed-01",
        namespace="sandbox-test-1",
        operator_identity="sre-test",
        target_service="cartservice",
        fault_category="pod_termination",
        outcome=ExperimentOutcome.RECOVERY_FAILED,
        validation_passed=False,
    )
    stored_failed = ks.record_verified_incident(failed_record)
    assert stored_failed is None
    assert ks.get_status()["verified_incident_records"] == 0

    # 2. Blocked experiment must be rejected
    blocked_record = EndToEndExperimentRecord(
        experiment_id="exp-blocked-01",
        run_id="run-blocked-01",
        namespace="sandbox-test-2",
        operator_identity="sre-test",
        target_service="frontend",
        fault_category="pod_termination",
        outcome=ExperimentOutcome.BLOCKED,
        validation_passed=False,
    )
    assert ks.record_verified_incident(blocked_record) is None

    # 3. Verified recovered experiment must be stored in closed-loop memory
    recovered_record = EndToEndExperimentRecord(
        experiment_id="exp-rec-01",
        run_id="run-rec-01",
        namespace="sandbox-test-3",
        operator_identity="sre-test",
        target_service="redis-cart",
        fault_category="resource_exhaustion",
        outcome=ExperimentOutcome.RECOVERED,
        fault_activation_verified=True,
        fault_injected=True,
        anomaly_observed=True,
        cleanup_verified=True,
        fault_cleanup_verified=True,
        validation_passed=True,
        ttr_seconds=24.5,
        recovery_action="vertical_scale_limits (500m/512Mi)",
        pre_fault_telemetry={"request_rate_rps": 20.0, "p99_latency_ms": 15.0, "metrics_available": True, "sample_count": 4, "freshness_seconds": 1.0},
        fault_telemetry={"error_rate": 0.15, "p99_latency_ms": 650.0, "metrics_available": True, "sample_count": 4, "freshness_seconds": 1.0},
        post_recovery_telemetry={"request_rate_rps": 20.0, "p99_latency_ms": 16.0, "healthy": True, "metrics_available": True, "sample_count": 4, "freshness_seconds": 1.0},
    )
    doc = ks.record_verified_incident(recovered_record)
    assert doc is not None
    assert doc.category == KnowledgeCategory.INCIDENT_HISTORY
    assert "redis-cart" in doc.applicable_services
    assert ks.get_status()["verified_incident_records"] == 1

    # Search for redis-cart resource issue — should retrieve the verified memory
    matches = ks.search("redis-cart resource exhaustion memory vertical scale", service="redis-cart")
    assert len(matches) > 0
    assert matches[0].document.doc_id == f"mem-inc-{recovered_record.experiment_id}"


def test_live_rag_memory_rejects_missing_activation_cleanup_or_freshness(tmp_path):
    ks = KnowledgeStore(storage_dir=tmp_path)
    telemetry = {
        "metrics_available": True,
        "sample_count": 3,
        "freshness_seconds": 181.0,
    }
    record = EndToEndExperimentRecord(
        experiment_id="exp-stale-live",
        run_id="run-stale-live",
        namespace="sandbox-stale",
        target_service="paymentservice",
        fault_category="network_latency",
        outcome=ExperimentOutcome.RECOVERED,
        fault_injected=True,
        fault_activation_verified=True,
        anomaly_observed=True,
        cleanup_verified=True,
        fault_cleanup_verified=True,
        validation_passed=True,
        pre_fault_telemetry=telemetry,
        fault_telemetry=telemetry,
        post_recovery_telemetry=telemetry,
    )

    assert ks.record_verified_incident(record) is None
    assert ks.get_status()["verified_incident_records"] == 0


def test_recovery_agent_grounded_in_rag_and_memory(tmp_path):
    """Verify RecoveryAgent ranks strategies with citations and boosts confidence on verified memory."""
    ks = KnowledgeStore(storage_dir=tmp_path)

    # Seed verified incident into memory
    recovered_record = EndToEndExperimentRecord(
        experiment_id="exp-verified-memory",
        run_id="run-01",
        namespace="sandbox-rec-4",
        operator_identity="sre",
        target_service="frontend",
        fault_category="network_latency",
        outcome=ExperimentOutcome.RECOVERED,
        mode="simulated",
        is_simulated=True,
        fault_injected=True,
        anomaly_observed=True,
        validation_passed=True,
        ttr_seconds=18.0,
        recovery_action="clear_chaos_mesh_fault",
    )
    simulated_doc = ks.record_verified_incident(recovered_record)
    assert simulated_doc is not None
    assert simulated_doc.verified is False
    assert simulated_doc.metadata["execution_mode"] == "simulated"

    agent = RecoveryAgent(knowledge_store=ks)
    strategies = agent.generate_and_rank_strategies(
        target_service="frontend",
        fault_category="network_latency",
        observed_symptoms=["P99 latency exceeding 500ms", "Downstream checkout timeouts"],
    )

    assert len(strategies) > 0
    top = strategies[0]
    # Grounded strategy must include citations and high confidence
    assert top["confidence"] >= 0.90
    assert "citations" in top
    assert len(top["citations"]) > 0
    assert any("mem-inc-" in c["doc_id"] or "rb-" in c["doc_id"] for c in top["citations"])


def test_experiment_replay_reconstruction(tmp_path):
    """Verify SafeExperimentOrchestrator reconstructs chronological audit timelines."""
    orchestrator = SafeExperimentOrchestrator(results_dir=tmp_path)
    exp_id = "exp-replay-test-01"

    rec = EndToEndExperimentRecord(
        experiment_id=exp_id,
        run_id="run-replay-01",
        namespace="sandbox-replay",
        operator_identity="lead-sre",
        target_service="checkoutservice",
        fault_category="packet_loss",
        outcome=ExperimentOutcome.RECOVERED,
        validation_passed=True,
        ttr_seconds=22.4,
        start_time="2026-10-28T01:00:00Z",
        end_time="2026-10-28T01:00:22Z",
        pre_fault_telemetry={"request_rate_rps": 35.0, "p99_latency_ms": 10.0, "error_rate": 0.0},
        post_recovery_telemetry={"request_rate_rps": 34.8, "p99_latency_ms": 11.2, "error_rate": 0.0},
        trace_summary=[
            "APPROVING: Operator approval confirmed for lead-sre",
            "INJECTING_FAULT: Injected network packet loss (25%)",
            "AGENT_RECOVERY: Applied packet loss route removal",
            "VALIDATING_RECOVERY: Verified healthy telemetry SLOs",
        ],
    )

    # Persist record
    orchestrator._persist_experiment_record(rec)

    replay = orchestrator.replay_experiment(exp_id)
    assert replay is not None
    assert replay["is_replay"] is True
    assert replay["experiment_id"] == exp_id
    assert replay["target_service"] == "checkoutservice"
    assert replay["outcome"] == "RECOVERED"
    assert replay["validation_passed"] is True
    assert len(replay["timeline"]) == 4

    # Verify timeline phases
    t0 = replay["timeline"][0]
    assert t0["phase"] == "APPROVING"
    assert "Operator approval confirmed" in t0["message"]

    t1 = replay["timeline"][1]
    assert t1["phase"] == "INJECTING_FAULT"

    # Non-existent replay returns None
    assert orchestrator.replay_experiment("exp-non-existent") is None


def test_dashboard_api_healthz_and_readyz():
    """Verify /api/healthz and /api/readyz return expected structured status."""
    handler = DashboardRequestHandler.__new__(DashboardRequestHandler)
    sent_data = []
    sent_status = []

    def mock_send_json(data, status=200):
        sent_data.append(data)
        sent_status.append(status)

    handler._send_json = mock_send_json

    # Test /api/healthz
    handler._api_healthz()
    assert len(sent_data) == 1
    assert sent_status[0] == 200
    assert sent_data[0]["status"] == "healthy"
    assert sent_data[0]["service"] == "devops-recovery-simulator"
    assert "uptime_seconds" in sent_data[0]

    # Test /api/readyz
    handler._api_readyz()
    assert len(sent_data) == 2
    assert sent_status[1] == 200
    assert sent_data[1]["ready"] is True
    assert sent_data[1]["rag"] is True
    assert sent_data[1]["orchestrator"] is True


def test_dashboard_api_rag_endpoints():
    """Verify /api/rag/status, /api/rag/query, and /api/rag/ingest."""
    handler = DashboardRequestHandler.__new__(DashboardRequestHandler)
    sent_data = []
    sent_status = []

    def mock_send_json(data, status=200):
        sent_data.append(data)
        sent_status.append(status)

    handler._send_json = mock_send_json

    # 1. RAG status
    handler._api_rag_status()
    assert sent_status[-1] == 200
    assert sent_data[-1]["success"] is True
    assert "knowledge_store" in sent_data[-1]

    # 2. RAG query
    handler._api_rag_query({"q": ["pod crash restart"], "limit": ["3"]})
    assert sent_status[-1] == 200
    assert sent_data[-1]["success"] is True
    assert sent_data[-1]["matches_count"] >= 1

    # 3. RAG ingest
    handler._api_rag_ingest({
        "doc_id": "TEST-DOC-01",
        "title": "Test Custom Ingest",
        "category": "runbook",
        "content": "Step 1: Check memory usage. Step 2: Restart target pod.",
    })
    assert sent_status[-1] == 200
    assert sent_data[-1]["success"] is True
    assert sent_data[-1]["doc_id"] == "TEST-DOC-01"
