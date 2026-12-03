"""
System Intelligence Agent (Methodology Agent 1)
Role: Telemetry & Health Monitoring
Responsibility:
  - Ingests telemetry streams (Prometheus metrics, OpenTelemetry traces, Kubernetes logs)
  - Continuously observes system state across all microservices
  - Detects early-stage degradations and anomaly signatures
  - Interfaces with Code Intelligence to associate telemetry with repository services
"""
from __future__ import annotations
import logging
from typing import Dict, List, Optional, Any

from src.agents.sentinel import SentinelAgent
from src.agents.anomaly_detector import AnomalyDetectorAgent
from src.agents.llm_client import ChatModelLike
from src.state.schemas import MetricsSnapshot, HealthStatus, AnomalyReport

logger = logging.getLogger(__name__)

class SystemIntelligenceAgent(SentinelAgent):
    """System Intelligence Agent monitors cluster health, ingests multi-source
    telemetry, and identifies operational anomalies before they cascade."""

    def __init__(
        self,
        anomaly_detector: Optional[AnomalyDetectorAgent] = None,
        client: Optional[ChatModelLike] = None,
        *args,
        **kwargs
    ):
        # Telemetry assessment and health transitions are deterministic. Keep
        # the client argument for constructor compatibility, but do not attach
        # it to this agent or issue model requests from this phase.
        super().__init__(monitor_client=None, *args, **kwargs)
        self.anomaly_detector = anomaly_detector
        self.client = None

    def analyze_system_state(
        self,
        service_metrics: Dict[str, MetricsSnapshot],
        recent_logs: Optional[Dict[str, List[str]]] = None,
        code_intel_summary: Optional[str] = None,
        target_service: Optional[str] = None,
        baseline_metrics: Optional[Dict[str, MetricsSnapshot]] = None,
    ) -> Dict[str, Any]:
        """Assess service telemetry separating composite health, absolute violations, and baseline-relative anomalies."""
        degraded_services = []
        baseline_relative_anomalies = []
        overall_health = HealthStatus.STEADY
        status_priority = {
            HealthStatus.STEADY: 0,
            HealthStatus.RECOVERING: 1,
            HealthStatus.DEGRADED: 2,
            HealthStatus.CRITICAL: 3,
        }
        unavailable_services = []
        available_service_count = 0
        metric_summaries = []

        for svc_name, metrics in service_metrics.items():
            if not metrics.metrics_available:
                unavailable_services.append(svc_name)
                metric_summaries.append(f"- {svc_name}: [UNAVAILABLE / NO TELEMETRY]")
                continue
            available_service_count += 1
            status = self._rollback_controller.evaluate(metrics)
            score = metrics.health_score()
            metric_summaries.append(
                f"- {svc_name}: status={status.value}, health_score={score:.1f}, "
                f"p99={metrics.p99_latency_ms:.1f}ms, errors={metrics.error_rate * 100:.2f}%, "
                f"cpu={metrics.cpu_utilization * 100:.1f}%, memory={metrics.memory_utilization * 100:.1f}%, "
                f"restarts={metrics.pod_restarts}"
            )
            if status in (HealthStatus.DEGRADED, HealthStatus.CRITICAL):
                degraded_services.append({
                    "service": svc_name,
                    "status": status.value,
                    "error_rate": metrics.error_rate,
                    "p99_latency_ms": metrics.p99_latency_ms,
                    "health_score": score
                })
                if status_priority[status] > status_priority[overall_health]:
                    overall_health = status

            # Check baseline-relative anomalies (even if composite health_score < 70 threshold hasn't fired yet)
            baseline = (baseline_metrics or {}).get(svc_name)
            if baseline and baseline.metrics_available:
                latency_delta = metrics.p99_latency_ms - baseline.p99_latency_ms
                latency_factor = (metrics.p99_latency_ms / max(1.0, baseline.p99_latency_ms))
                if latency_delta >= 50.0 and latency_factor >= 2.0:
                    baseline_relative_anomalies.append({
                        "service": svc_name,
                        "metric": "p99_latency_ms",
                        "baseline": round(baseline.p99_latency_ms, 1),
                        "current": round(metrics.p99_latency_ms, 1),
                        "delta_ms": round(latency_delta, 1),
                        "factor": round(latency_factor, 1),
                        "reason": f"p99 latency increased {latency_delta:.1f} ms ({latency_factor:.1f}x baseline {baseline.p99_latency_ms:.1f} ms)",
                    })
                error_delta = metrics.error_rate - baseline.error_rate
                if error_delta >= 0.03:
                    baseline_relative_anomalies.append({
                        "service": svc_name,
                        "metric": "error_rate",
                        "baseline": round(baseline.error_rate, 4),
                        "current": round(metrics.error_rate, 4),
                        "delta": round(error_delta, 4),
                        "reason": f"error rate increased by {error_delta * 100:.2f}%",
                    })

        composite_health = overall_health
        # If baseline-relative anomalies exist (e.g. 23x p99 latency surge), operational status is degraded
        if baseline_relative_anomalies and overall_health == HealthStatus.STEADY:
            overall_health = HealthStatus.DEGRADED

        if available_service_count == 0:
            overall_health = HealthStatus.RECOVERING
        elif (self.current_status in (HealthStatus.DEGRADED, HealthStatus.CRITICAL)
                and overall_health == HealthStatus.STEADY):
            overall_health = HealthStatus.RECOVERING
        self.current_status = overall_health

        supporting_evidence = []
        for svc in degraded_services:
            supporting_evidence.append(
                f"{svc['service']} crossed absolute health threshold (status={svc['status']}, p99={svc['p99_latency_ms']:.1f}ms, errors={svc['error_rate'] * 100:.2f}%)"
            )
        for anom in baseline_relative_anomalies:
            supporting_evidence.append(
                f"{anom['service']} baseline-relative anomaly: {anom['reason']}"
            )
        if not supporting_evidence:
            supporting_evidence.append(f"All {available_service_count} monitored services operating within steady-state thresholds.")

        reasoning_summary = ""
        if degraded_services:
            reasoning_summary = f"Evaluated {len(service_metrics)} services. Detected {len(degraded_services)} service(s) exceeding absolute health threshold."
        elif baseline_relative_anomalies:
            anom_desc = "; ".join(f"{a['service']}: {a['reason']}" for a in baseline_relative_anomalies)
            reasoning_summary = f"Composite health is STEADY, but baseline-relative anomalies observed: {anom_desc}."
        elif available_service_count == 0:
            reasoning_summary = f"Evaluated {len(service_metrics)} services, but telemetry was unavailable for all of them; health is inconclusive."
        else:
            reasoning_summary = f"Evaluated {len(service_metrics)} services. Telemetry indicates normal steady-state operation."

        # Default deterministic assessment baseline
        assessment: Dict[str, Any] = {
            "overall_status": overall_health.value,
            "composite_health_status": composite_health.value,
            "monitored_services_count": len(service_metrics),
            "metrics_available_count": available_service_count,
            "unavailable_services": unavailable_services,
            "degraded_services": degraded_services,
            "absolute_violations": degraded_services,
            "baseline_relative_anomalies": baseline_relative_anomalies,
            "anomaly_detected": len(degraded_services) > 0 or len(baseline_relative_anomalies) > 0,
            "confidence": 0.95 if available_service_count > 0 else 0.40,
            "supporting_evidence": supporting_evidence,
            "uncertainty_factors": [
                f"Missing telemetry for {len(unavailable_services)} service(s): {', '.join(unavailable_services)}"
            ] if unavailable_services else [],
            "affected_services": list({
                *(svc["service"] for svc in degraded_services),
                *(anom["service"] for anom in baseline_relative_anomalies)
            }),
            "missing_evidence": unavailable_services,
            "reasoning_summary": reasoning_summary,
            "decision_source": "deterministic",
        }

        return assessment

    def detect_anomalies(
        self,
        metrics: Dict[str, MetricsSnapshot],
        dependency_graph: Dict[str, List[str]]
    ) -> Optional[AnomalyReport]:
        """Deep anomaly detection leveraging LLM reasoning when enabled."""
        if self.anomaly_detector:
            return self.anomaly_detector.detect(metrics, dependency_graph)
        return None
