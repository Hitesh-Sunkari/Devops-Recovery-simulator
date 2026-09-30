"""
Anomaly Discovery Agent — LLM-driven detection of unpredictable failures.

This is the key agent that makes the framework capable of handling novel,
unknown failure types beyond the 5 hardcoded categories. Instead of relying
solely on threshold-based FSM transitions (which only fire on known metric
boundaries), this agent feeds raw multi-service Prometheus metrics to an LLM
and asks it to reason about:

  - Cross-service correlations and cascading failure patterns
  - Gradual drift (slow memory leaks, disk filling, cert expiry)
  - Connection pool exhaustion, thread starvation, queue backpressure
  - Unusual latency/error patterns that don't match known signatures
  - Any other anomalous pattern the LLM can identify

The agent returns structured AnomalyReport objects that feed into:
  1. The Adversary's exploratory fault proposal path (test novel vulnerabilities)
  2. The Remediation's dynamic fix path (fix novel failures)

Safety: This agent only OBSERVES — it never modifies the cluster. All actions
based on its findings go through the existing safety guardrails (blast radius,
human approval, manifest validation).
"""
from __future__ import annotations
import uuid
import logging
from typing import Any, Dict, List, Optional

from src.agents.llm_client import ChatModelLike, invoke_structured, LLMParseError
from src.config import ANOMALY_DISCOVERY
from src.state.schemas import AnomalyReport, MetricsSnapshot
from src.tools.prometheus_tools import format_metrics_for_llm

logger = logging.getLogger(__name__)


ANOMALY_DISCOVERY_PROMPT = """You are an expert Site Reliability Engineer (SRE) anomaly \
detector analyzing a LIVE microservices cluster in real time. Your job is to find \
UNPREDICTABLE failures that standard threshold-based monitoring would miss.

Given the current Prometheus metrics for ALL services and the service dependency graph, \
identify ANY anomalous patterns — including failure modes you've never been explicitly \
told about.

DETECTION STRATEGIES — look for ALL of these:

1. **Cross-Service Correlations**: Are multiple dependent services degrading together? \
   This could indicate a cascading failure propagating through the dependency graph.

2. **Gradual Drift**: Is any metric slowly trending in a dangerous direction? Memory \
   utilization creeping up could indicate a memory leak. CPU gradually increasing could \
   indicate resource starvation.

3. **Unusual Latency Patterns**: Are latency percentiles spiking in an unexpected \
   pattern? p99 >> p95 could indicate connection pool exhaustion or queue backpressure. \
   If p50 is normal but p99 is extreme, there may be a tail-latency problem.

4. **Error Rate Anomalies**: Low but persistent error rates that threshold checks \
   might ignore. Error rates that correlate across services could indicate a shared \
   dependency (database, cache, message queue) is failing.

5. **Resource Imbalance**: CPU high but memory normal (compute-bound), or memory high \
   but CPU normal (memory leak). Pod restarts without corresponding resource exhaustion \
   could indicate OOM kills or liveness probe failures.

6. **Ghost Dependencies**: Services degrading that aren't directly connected in the \
   dependency graph — could indicate undocumented dependencies or shared infrastructure.

7. **Intermittent Patterns**: Metrics that oscillate between healthy and unhealthy \
   could indicate retry storms, circuit breaker flapping, or leader election issues.

For each anomaly you find, provide:
- anomaly_type: a descriptive snake_case name (e.g., "cascading_timeout", \
  "memory_leak", "dns_resolution_failure", "connection_pool_exhaustion")
- description: 2-3 sentences explaining what you observe and why it's anomalous
- affected_services: list of service names involved
- evidence_metrics: dict of the specific metric values that are anomalous
- confidence: float 0.0-1.0 (how sure you are this is a real anomaly, not noise)
- is_novel: true if this doesn't match standard fault categories (pod_termination, \
  network_latency, resource_exhaustion, packet_loss, configuration_drift)
- suggested_fault_category: if is_novel=false, which standard category matches?
- suggested_remediation: brief description of what fix you'd recommend
- reasoning_trace: your chain-of-thought reasoning

Respond as JSON with key "anomalies" containing an array. Return empty array if \
the cluster appears healthy:
{{
  "anomalies": [
    {{
      "anomaly_type": "...",
      "description": "...",
      "affected_services": ["..."],
      "evidence_metrics": {{"metric_name": value}},
      "confidence": 0.85,
      "is_novel": true,
      "suggested_fault_category": null,
      "suggested_remediation": "...",
      "reasoning_trace": "..."
    }}
  ]
}}
"""


class AnomalyDetectorAgent:
    """LLM-driven anomaly discovery for detecting unpredictable failures.

    This agent is the research contribution that differentiates the framework
    from traditional threshold-based monitoring. It uses chain-of-thought
    reasoning over holistic cluster metrics to discover failure patterns that
    would require human expert intuition to spot.
    """

    def __init__(self, client: ChatModelLike):
        self.client = client

    def discover(
        self,
        all_service_metrics: Dict[str, MetricsSnapshot],
        dependency_graph: Dict[str, List[str]],
        experiment_history: Optional[List[Dict[str, Any]]] = None,
    ) -> List[AnomalyReport]:
        """Analyze cluster-wide metrics and discover anomalous patterns.

        Args:
            all_service_metrics: Prometheus snapshots for every service
            dependency_graph: service -> [dependencies] mapping
            experiment_history: prior anomalies found (to avoid duplicates)

        Returns:
            List of AnomalyReport for each discovered anomaly (may be empty
            if the cluster appears healthy).
        """
        # Format metrics into human-readable text for the LLM
        metrics_text = format_metrics_for_llm(all_service_metrics, dependency_graph)

        history_text = ""
        if experiment_history:
            history_text = (
                "\n\nPreviously detected anomalies (avoid duplicates):\n"
                + "\n".join(f"  - {h.get('anomaly_type', 'unknown')}: {h.get('description', '')}"
                           for h in experiment_history[-10:])  # last 10
            )

        user_prompt = (
            f"Analyze the following cluster metrics and identify ANY anomalous patterns:\n\n"
            f"{metrics_text}"
            f"{history_text}\n\n"
            f"Return your findings as a JSON object with an 'anomalies' array."
        )

        try:
            result = invoke_structured(self.client, ANOMALY_DISCOVERY_PROMPT, user_prompt)
        except LLMParseError as e:
            logger.warning("Anomaly discovery LLM parse error: %s", e)
            return []

        raw_anomalies = result.get("anomalies", [])
        if not isinstance(raw_anomalies, list):
            logger.warning("LLM returned non-list anomalies: %s", type(raw_anomalies))
            return []

        # Parse into validated AnomalyReport objects
        reports = []
        for raw in raw_anomalies:
            try:
                confidence = float(raw.get("confidence", 0.5))
                if confidence < ANOMALY_DISCOVERY.min_confidence:
                    logger.debug("Skipping low-confidence anomaly: %s (%.2f < %.2f)",
                                 raw.get("anomaly_type"), confidence, ANOMALY_DISCOVERY.min_confidence)
                    continue

                report = AnomalyReport(
                    message_id=f"anomaly-{uuid.uuid4().hex[:8]}",
                    anomaly_type=raw.get("anomaly_type", "unknown_anomaly"),
                    description=raw.get("description", "No description provided"),
                    affected_services=raw.get("affected_services", []),
                    evidence_metrics=raw.get("evidence_metrics", {}),
                    confidence=confidence,
                    is_novel=raw.get("is_novel", True),
                    suggested_fault_category=raw.get("suggested_fault_category"),
                    suggested_remediation=raw.get("suggested_remediation"),
                    reasoning_trace=raw.get("reasoning_trace", ""),
                )
                reports.append(report)
            except Exception as e:
                logger.warning("Failed to parse anomaly report: %s — %s", raw, e)
                continue

        if reports:
            logger.info("Anomaly discovery found %d anomalies: %s",
                        len(reports),
                        [r.anomaly_type for r in reports])

        return reports

    def classify_anomaly(
        self,
        anomaly: AnomalyReport,
        available_chaos_types: List[str],
    ) -> Dict[str, Any]:
        """Given a discovered anomaly, propose an exploratory fault injection
        to test if the system can survive (and recover from) this failure mode.

        This bridges the gap between anomaly detection and adversarial testing:
        if the LLM spots a potential cascading timeout pattern, it can propose
        injecting HTTPChaos to deliberately trigger and validate it.
        """
        user_prompt = (
            f"A novel anomaly was detected:\n"
            f"  Type: {anomaly.anomaly_type}\n"
            f"  Description: {anomaly.description}\n"
            f"  Affected services: {anomaly.affected_services}\n"
            f"  Evidence: {anomaly.evidence_metrics}\n"
            f"  Confidence: {anomaly.confidence}\n\n"
            f"Available Chaos Mesh types to test this: {available_chaos_types}\n\n"
            f"Propose a fault injection to deliberately reproduce and validate "
            f"this anomaly. Respond as JSON with: chaos_type, target_service, "
            f"parameters (dict), blast_radius_fraction (float 0.0-0.25), "
            f"and reasoning_trace."
        )

        classify_prompt = (
            "You are classifying a detected anomaly into a testable chaos experiment. "
            "Choose the Chaos Mesh type that best reproduces the observed anomaly pattern. "
            "Keep blast_radius_fraction conservative (0.05-0.15 for novel experiments)."
        )

        try:
            return invoke_structured(self.client, classify_prompt, user_prompt)
        except LLMParseError:
            # Safe fallback: propose a minimal HTTPChaos test
            target = anomaly.affected_services[0] if anomaly.affected_services else "frontend"
            return {
                "chaos_type": "HTTPChaos",
                "target_service": target,
                "parameters": {"abort": True, "abort_code": 503, "duration": "30s"},
                "blast_radius_fraction": 0.05,
                "reasoning_trace": f"Fallback classification for anomaly: {anomaly.anomaly_type}",
            }
