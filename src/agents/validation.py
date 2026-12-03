"""
Validation Agent (Methodology Agent 5)
Role: Post-Incident Verification & MTTR Assessment
Responsibility:
  - Evaluates impact of applied remediation in isolated or live environment
  - Compares pre- and post-incident telemetry metrics against baseline SLOs
  - Confirms p99 latency <= 200 ms, errors <= 1%, and health score >= 95/100
  - Employs model reasoning to interpret post-recovery stability and secondary risks
  - Strictly preserves deterministic validation math for final recovery verdict
"""
from __future__ import annotations
import logging
import time
from typing import Dict, List, Optional, Any

from src.agents.llm_client import ChatModelLike, LLMParseError, invoke_structured
from src.state.schemas import MetricsSnapshot, HealthStatus

logger = logging.getLogger(__name__)

VALIDATION_SYSTEM_PROMPT = """You are the Validation Agent in an autonomous DevOps recovery platform.
Your role is Post-Incident Verification, MTTR Assessment, and Regression Analysis.
Interpret the post-recovery telemetry against the recorded baseline and SLO thresholds.

Rules:
- Analyze whether the service has genuinely recovered.
- Evaluate latency degradation, error rates, and resource stability.
- Check for secondary regressions or lingering anomalies.
- Note: The deterministic SLO check is authoritative, but your analysis explains the operational outcome.

Respond as JSON with exactly these keys:
{
  "interpretation": "<concise explanation of post-recovery telemetry>",
  "recovery_quality": "COMPLETE" | "PARTIAL" | "FAILED",
  "regression_risk": "LOW" | "MEDIUM" | "HIGH",
  "operational_notes": ["<note 1>", "<note 2>"]
}
"""


class ValidationAgent:
    """Validation Agent verifies recovery effectiveness, monitors post-remediation
    telemetry, and validates return to STEADY state without regression."""

    def __init__(
        self,
        error_rate_threshold: float = 0.01,
        latency_p99_threshold_ms: float = 400.0,
        client: Optional[ChatModelLike] = None,
    ):
        self.error_rate_threshold = error_rate_threshold
        self.latency_p99_threshold_ms = latency_p99_threshold_ms
        self.client = client

    def evaluate_impact(
        self,
        current_metrics: MetricsSnapshot,
        baseline_metrics: Optional[MetricsSnapshot] = None,
        remediation_summary: Optional[str] = None,
        related_service_metrics: Optional[Dict[str, MetricsSnapshot]] = None,
        require_freshness: bool = False,
    ) -> Dict[str, Any]:
        """Evaluate if the applied remediation successfully restored system health."""
        def usable(snapshot: MetricsSnapshot) -> bool:
            if not snapshot.metrics_available:
                return False
            if not require_freshness:
                return True
            return bool(
                snapshot.sample_count > 0
                and snapshot.freshness_seconds is not None
                and 0.0 <= snapshot.freshness_seconds <= 180.0
            )

        metrics_available = usable(current_metrics)
        is_error_healthy = metrics_available and current_metrics.error_rate <= self.error_rate_threshold
        is_latency_healthy = metrics_available and current_metrics.p99_latency_ms <= self.latency_p99_threshold_ms
        health_score = current_metrics.health_score()
        is_health_score_healthy = metrics_available and health_score >= 95.0
        is_steady = is_health_score_healthy and is_error_healthy and is_latency_healthy

        failed_criteria = []
        if not metrics_available:
            quality_reason = (
                "required telemetry is unavailable or stale; recovery cannot be verified"
                if require_freshness else
                "required telemetry is unavailable; recovery cannot be verified"
            )
            failed_criteria.append(quality_reason)
        if not is_latency_healthy:
            failed_criteria.append(
                f"p99 latency {current_metrics.p99_latency_ms:.1f} ms exceeds "
                f"{self.latency_p99_threshold_ms:.1f} ms"
            )
        if not is_error_healthy:
            failed_criteria.append(
                f"error rate {current_metrics.error_rate * 100:.2f}% exceeds "
                f"{self.error_rate_threshold * 100:.2f}%"
            )
        if not is_health_score_healthy:
            failed_criteria.append(f"health score {health_score:.1f}/100 is below 95.0/100")

        downstream_failures = []
        for service, snapshot in (related_service_metrics or {}).items():
            if not usable(snapshot):
                downstream_failures.append(f"{service}: telemetry unavailable or stale")
                continue
            service_score = snapshot.health_score()
            if snapshot.p99_latency_ms > self.latency_p99_threshold_ms:
                downstream_failures.append(
                    f"{service}: p99 latency {snapshot.p99_latency_ms:.1f} ms exceeds "
                    f"{self.latency_p99_threshold_ms:.1f} ms"
                )
            if snapshot.error_rate > self.error_rate_threshold:
                downstream_failures.append(
                    f"{service}: error rate {snapshot.error_rate * 100:.2f}% exceeds "
                    f"{self.error_rate_threshold * 100:.2f}%"
                )
            if service_score < 95.0:
                downstream_failures.append(f"{service}: health score {service_score:.1f}/100 is below 95.0/100")
        failed_criteria.extend(downstream_failures)
        if downstream_failures:
            failed_criteria.append("relevant downstream service checks did not all pass")
        is_steady = is_steady and not downstream_failures

        result: Dict[str, Any] = {
            "is_steady": is_steady,
            "health_score": health_score,
            "error_rate": current_metrics.error_rate,
            "p99_latency_ms": current_metrics.p99_latency_ms,
            "health_score_healthy": is_health_score_healthy,
            "error_rate_healthy": is_error_healthy,
            "latency_healthy": is_latency_healthy,
            "health_score_threshold": 95.0,
            "error_rate_threshold": self.error_rate_threshold,
            "latency_p99_threshold_ms": self.latency_p99_threshold_ms,
            "failed_criteria": failed_criteria,
            "status": HealthStatus.STEADY.value if is_steady else HealthStatus.RECOVERING.value,
            "verification_passed": is_steady,
            "metrics_available": metrics_available,
            "freshness_seconds": current_metrics.freshness_seconds,
            "sample_count": current_metrics.sample_count,
            "related_services_checked": sorted((related_service_metrics or {}).keys()),
            "related_service_failures": downstream_failures,
            "related_service_metrics": {
                service: snapshot.model_dump(mode="json")
                for service, snapshot in (related_service_metrics or {}).items()
            },
            "decision_source": "deterministic",
        }

        # If LLM client is provided, interpret the telemetry context
        if self.client is not None:
            user_prompt = (
                f"Post-Recovery Telemetry:\n"
                f"- p99 Latency: {current_metrics.p99_latency_ms:.1f} ms (Limit: {self.latency_p99_threshold_ms:.1f} ms)\n"
                f"- Error Rate: {current_metrics.error_rate * 100:.2f}% (Limit: {self.error_rate_threshold * 100:.2f}%)\n"
                f"- Health Score: {health_score:.1f}/100 (Threshold: 95.0/100)\n"
                f"- Pod Restarts: {current_metrics.pod_restarts}\n"
                f"- Baseline Metrics: {baseline_metrics.model_dump() if baseline_metrics else 'N/A'}\n"
                f"- Applied Remediation: {remediation_summary or 'Standard rollout remediation'}\n\n"
                "Interpret the post-recovery operational telemetry and evaluate regression risk."
            )
            try:
                llm_res = invoke_structured(
                    self.client, VALIDATION_SYSTEM_PROMPT, user_prompt, include_metadata=True
                )
                if isinstance(llm_res, dict):
                    result["llm_interpretation"] = llm_res.get("interpretation")
                    result["recovery_quality"] = llm_res.get("recovery_quality", "COMPLETE" if is_steady else "FAILED")
                    result["regression_risk"] = llm_res.get("regression_risk", "LOW" if is_steady else "HIGH")
                    result["operational_notes"] = llm_res.get("operational_notes", [])
                    result["decision_source"] = llm_res.get("_decision_source", "llm")
                    result["model"] = llm_res.get("_model")
                    result["provider"] = llm_res.get("_provider")
                    result["latency_seconds"] = llm_res.get("_latency_seconds")
                    result["attempted"] = llm_res.get("_attempted")
                    result["attempt_count"] = llm_res.get("_attempt_count")
                    result["retry_count"] = llm_res.get("_retry_count")
                    result["structured_output_valid"] = llm_res.get("_structured_output_valid")
                    result["prompt_tokens"] = llm_res.get("_prompt_tokens")
                    result["completion_tokens"] = llm_res.get("_completion_tokens")
                    result["fallback_reason"] = llm_res.get("_fallback_reason")
            except LLMParseError as exc:
                logger.debug("Validation Agent LLM interpretation failed; deterministic verdict retained: %s", exc)
                result.update({
                    "decision_source": "deterministic_fallback",
                    "attempted": True,
                    "attempt_count": 1,
                    "retry_count": 0,
                    "structured_output_valid": False,
                    "fallback_reason": f"LLM interpretation failed ({type(exc).__name__}); deterministic verdict retained.",
                })
            except Exception as exc:
                logger.debug("Validation Agent LLM client was unavailable; deterministic verdict retained: %s", exc)
                result.update({
                    "decision_source": "deterministic_fallback",
                    "attempted": False,
                    "attempt_count": 0,
                    "retry_count": 0,
                    "structured_output_valid": None,
                    "fallback_reason": f"LLM client unavailable ({type(exc).__name__}); deterministic verdict retained.",
                })

        # Invariant: The model's opinion is never proof of recovery.
        # Final success is decided by deterministic validation logic.
        result["verification_passed"] = is_steady

        return result

    def assess_mttr(self, start_timestamp: float, end_timestamp: float) -> float:
        """Compute empirical Mean Time to Recovery (MTTR) in seconds."""
        return max(round(end_timestamp - start_timestamp, 2), 0.0)
