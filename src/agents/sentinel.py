"""
Sentinel Agent (paper Section IV.B / V.D).

Acts as the coordinating/governance agent:
  - Runs the monitoring loop (in production: every 15s via Prometheus).
  - Maintains the FSM: Steady / Degraded / Critical / Recovering.
  - Authorizes (or denies/escalates) Adversary's proposed fault injections
    against blast-radius budget and the human-in-loop gate.
  - Triggers automatic rollback when health drops below the critical threshold.
  - Emits DiagnosticRequests to Remediation when in Degraded/Critical state.
  - [NEW] Invokes the LLM anomaly detector to discover unpredictable failures
    that threshold-based monitoring would miss.
"""
from __future__ import annotations
import uuid
import logging
from typing import Dict, List, Optional

from src.config import SAFETY, ANOMALY_DISCOVERY
from src.safety.guardrails import HumanApprovalGate, RollbackController, BlastRadiusGuard
from src.state.schemas import (
    FaultReport, ExperimentAuthorization, DiagnosticRequest, HealthStatus, MetricsSnapshot,
    AnomalyReport,
)

logger = logging.getLogger(__name__)


class SentinelAgent:
    """
    Note: Sentinel's *decisions* (FSM transition, authorization logic) are
    deterministic safety logic, not LLM calls -- this is intentional. An LLM
    is used only for the optional narrative summary (`summarize_state`),
    keeping the safety-critical control path free of hallucination risk.

    The anomaly_detector is an ADVISORY addition: it suggests anomalies the
    FSM might miss, but all safety decisions (authorization, rollback, budget)
    still go through the deterministic guardrails.
    """

    def __init__(self, monitor_client=None, auto_approve_callback=None, anomaly_detector=None):
        self.monitor_client = monitor_client  # optional, for human-readable summaries only
        self._approval_gate = HumanApprovalGate(auto_approve_callback=auto_approve_callback)
        self._rollback_controller = RollbackController()
        self._blast_radius_guard = BlastRadiusGuard()
        self.current_status: HealthStatus = HealthStatus.STEADY
        self.anomaly_detector = anomaly_detector  # AnomalyDetectorAgent (optional)

    def observe(self, metrics: MetricsSnapshot) -> HealthStatus:
        """Update the FSM based on the latest metrics snapshot."""
        new_status = self._rollback_controller.evaluate(metrics)

        if self.current_status in (HealthStatus.DEGRADED, HealthStatus.CRITICAL) and new_status == HealthStatus.STEADY:
            # Was unhealthy, metrics just recovered -- pass through Recovering
            # for one tick so downstream nodes know to keep Adversary paused.
            self.current_status = HealthStatus.RECOVERING
        else:
            self.current_status = new_status
        return self.current_status

    def confirm_recovered(self) -> None:
        """Called once a post-remediation health check confirms stability,
        moving Recovering -> Steady and re-enabling the Adversary."""
        if self.current_status == HealthStatus.RECOVERING:
            self.current_status = HealthStatus.STEADY

    def should_trigger_rollback(self, metrics: MetricsSnapshot) -> bool:
        return self._rollback_controller.should_force_rollback(metrics)

    def authorize_experiment(self, fault: FaultReport, budget_remaining: float) -> ExperimentAuthorization:
        return self._approval_gate.decide(fault, budget_remaining)

    def consume_budget(self, budget_remaining: float, fault: FaultReport) -> float:
        return self._blast_radius_guard.consume(budget_remaining, fault.blast_radius_fraction)

    def build_diagnostic_request(
        self,
        metrics: MetricsSnapshot,
        affected_services: list[str],
        related_fault_message_id: Optional[str] = None,
    ) -> DiagnosticRequest:
        anomalous = {}
        if metrics.error_rate > 0.01:
            anomalous["error_rate"] = metrics.error_rate
        if metrics.p99_latency_ms > 300:
            anomalous["p99_latency_ms"] = metrics.p99_latency_ms
        if metrics.pod_restarts > 0:
            anomalous["pod_restarts"] = float(metrics.pod_restarts)
        if metrics.cpu_utilization > 0.8:
            anomalous["cpu_utilization"] = metrics.cpu_utilization
        if metrics.memory_utilization > 0.8:
            anomalous["memory_utilization"] = metrics.memory_utilization

        return DiagnosticRequest(
            message_id=f"diag-{uuid.uuid4().hex[:8]}",
            related_fault_message_id=related_fault_message_id,
            anomalous_metrics=anomalous,
            affected_services=affected_services,
            severity=self.current_status,
        )

    # ------------------------------------------------------------------ #
    # LLM-driven anomaly discovery (for unpredictable failures)
    # ------------------------------------------------------------------ #

    def discover_anomalies(
        self,
        all_service_metrics: Dict[str, MetricsSnapshot],
        dependency_graph: Dict[str, List[str]],
        previous_anomalies: Optional[List[AnomalyReport]] = None,
    ) -> List[AnomalyReport]:
        """Invoke the LLM anomaly detector to find novel failure patterns
        that threshold-based FSM monitoring would miss.

        This runs alongside (not replacing) the deterministic FSM — the FSM
        handles known failure signatures efficiently, while the LLM discovers
        unpredictable patterns like cascading failures, gradual drift, and
        cross-service correlation anomalies.

        Returns empty list if anomaly detection is disabled or no detector
        is configured.
        """
        if not ANOMALY_DISCOVERY.enabled or self.anomaly_detector is None:
            return []

        history = []
        if previous_anomalies:
            history = [
                {"anomaly_type": a.anomaly_type, "description": a.description}
                for a in previous_anomalies[-10:]
            ]

        try:
            return self.anomaly_detector.discover(
                all_service_metrics=all_service_metrics,
                dependency_graph=dependency_graph,
                experiment_history=history,
            )
        except Exception as e:
            logger.warning("Anomaly discovery failed (non-fatal): %s", e)
            return []

    def build_diagnostic_from_anomaly(
        self,
        anomaly: AnomalyReport,
        metrics: MetricsSnapshot,
    ) -> DiagnosticRequest:
        """Build a DiagnosticRequest from an LLM-discovered anomaly rather
        than from threshold-based detection. This feeds the anomaly's evidence
        into the existing remediation pipeline."""
        return DiagnosticRequest(
            message_id=f"diag-anomaly-{uuid.uuid4().hex[:8]}",
            related_fault_message_id=anomaly.message_id,
            anomalous_metrics=anomaly.evidence_metrics,
            affected_services=anomaly.affected_services,
            lookback_window_minutes=5,
            severity=self.current_status,
        )

