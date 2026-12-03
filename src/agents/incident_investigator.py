"""
Incident Investigator Agent (Methodology Agent 2)
Role: Root Cause Analysis (RCA) & Causal Graph
Responsibility:
  - Correlates multi-service logs, metrics, and distributed traces
  - Traverses microservice dependency graph to isolate root cause
  - Grounds analysis in retrieved RAG runbooks and Code Intelligence
  - Determines fault propagation pathways and computes blast radius bounds
  - Produces structured diagnostic reports with evidence grounding
"""
from __future__ import annotations
import logging
from typing import Dict, List, Optional, Any

from src.agents.llm_client import ChatModelLike, invoke_structured
from src.state.schemas import MetricsSnapshot, HealthStatus, FaultCategory

logger = logging.getLogger(__name__)

INCIDENT_INVESTIGATOR_PROMPT = """You are the Incident Investigator Agent in an autonomous DevOps recovery platform.
Your role is Causal Diagnosis, Root Cause Analysis (RCA), and Fault Propagation Analysis.
Analyze the observed incident signals, service dependency graph, anomalous telemetry, and retrieved operational memory.

Rules:
- Distinguish correlation from causation. Downstream service errors often cascade from upstream dependencies.
- Rank candidate root-cause hypotheses with confidence (0.0 to 1.0).
- State specific supporting evidence AND contradicting evidence for each candidate hypothesis.
- Identify the most likely fault propagation path through the dependency graph.
- Do not claim certainty when evidence is insufficient or ambiguous.

Respond as JSON with exactly these keys:
{
  "root_cause_service": "<primary suspect microservice>",
  "confidence_score": <float between 0.0 and 1.0>,
  "hypotheses": [
    {
      "candidate_service": "<service>",
      "likelihood": "HIGH" | "MEDIUM" | "LOW",
      "confidence_score": <float between 0.0 and 1.0>,
      "supporting_evidence": "<specific metric or topology observations>",
      "contradicting_evidence": "<counter-evidence or alternative explanations>",
      "causal_mechanism": "<why this failure mode explains the observed symptoms>"
    }
  ],
  "likely_causal_path": ["<root_service>", "<affected_dependency>", ...],
  "evidence": "<concise summary of primary telemetry proof>",
  "uncertainty_factors": ["<uncertainty 1>", ...]
}
"""


class IncidentInvestigatorAgent:
    """Incident Investigator Agent isolates root causes through causal graph traversal,
    multi-modal telemetry correlation, and LLM reasoning."""

    def __init__(
        self,
        dependency_graph: Dict[str, List[str]],
        llm_client: Optional[ChatModelLike] = None,
        knowledge_store: Optional[Any] = None,
        code_intelligence: Optional[Any] = None,
        blast_radius_budget: float = 0.30,
    ):
        self.dependency_graph = dependency_graph
        self.llm_client = llm_client
        self.knowledge_store = knowledge_store
        self.code_intelligence = code_intelligence
        self.blast_radius_budget = blast_radius_budget

    def correlate_telemetry(
        self,
        service_metrics: Dict[str, MetricsSnapshot],
        anomaly_event: Optional[Dict[str, Any]] = None,
        incident_target: Optional[str] = None,
        system_intelligence_analysis: Optional[Dict[str, Any]] = None,
        baseline_metrics: Optional[Dict[str, MetricsSnapshot]] = None,
        fault_category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Correlate metrics across dependencies to identify root cause service with LLM reasoning."""
        available_metrics = {
            service: metrics for service, metrics in service_metrics.items()
            if metrics.metrics_available
        }
        unavailable_services = [
            service for service, metrics in service_metrics.items()
            if not metrics.metrics_available
        ]
        anomalous_nodes = []
        anomaly_details = []
        for svc, metrics in available_metrics.items():
            reasons = []
            if metrics.error_rate > 0.05:
                reasons.append("error rate above 5%")
            if metrics.p99_latency_ms > 400.0:
                reasons.append("p99 latency above 400 ms")
            baseline = (baseline_metrics or {}).get(svc)
            if (
                fault_category == FaultCategory.NETWORK_LATENCY.value
                and svc == incident_target
                and baseline is not None
                and baseline.metrics_available
            ):
                latency_delta = metrics.p99_latency_ms - baseline.p99_latency_ms
                delta_threshold = max(50.0, baseline.p99_latency_ms * 0.5)
                if latency_delta >= delta_threshold:
                    reasons.append(
                        f"p99 latency increased {latency_delta:.1f} ms from baseline "
                        f"({baseline.p99_latency_ms:.1f} to {metrics.p99_latency_ms:.1f} ms)"
                    )
            if reasons:
                anomalous_nodes.append((svc, metrics))
                anomaly_details.append({
                    "service": svc,
                    "error_rate": metrics.error_rate,
                    "p99_latency_ms": metrics.p99_latency_ms,
                    "baseline_p99_latency_ms": baseline.p99_latency_ms if baseline and baseline.metrics_available else None,
                    "p99_latency_delta_ms": (
                        metrics.p99_latency_ms - baseline.p99_latency_ms
                        if baseline and baseline.metrics_available else None
                    ),
                    "reasons": reasons,
                })

        total_services = max(len(self.dependency_graph), 1)
        available_count = len(available_metrics)
        if not anomalous_nodes:
            impact = self.estimate_experiment_impact(incident_target) if incident_target else {
                "target_service": "none",
                "affected_services": [],
                "blast_radius_fraction": 0.0,
                "dependency_service_count": total_services,
            }
            affected = impact["affected_services"]
            radius = impact["blast_radius_fraction"]
            if incident_target:
                evidence = (
                    f"The harness recorded a fault injection against {incident_target}; "
                    "no service with available telemetry exceeded the investigator thresholds."
                )
            elif available_count:
                evidence = "No service with available telemetry exceeded the configured thresholds."
            else:
                evidence = "No service telemetry was available, so no metric-based anomaly conclusion can be drawn."
            return {
                "root_cause_service": incident_target,
                "blast_radius_fraction": radius,
                "blast_radius_numerator": len(affected),
                "blast_radius_denominator": total_services,
                "within_safety_budget": radius <= self.blast_radius_budget,
                "affected_services": affected,
                "anomaly_details": [],
                "telemetry_anomaly_count": 0,
                "telemetry_anomaly_services": [],
                "telemetry_anomaly_fraction": 0.0,
                "observed_service_count": available_count,
                "unavailable_services": unavailable_services,
                "dependency_service_count": total_services,
                "safety_budget_fraction": self.blast_radius_budget,
                "evidence": evidence,
                "confidence_score": 0.50 if incident_target else 0.20,
                "uncertainty_factors": ["No active metric breaches detected above threshold"],
                "hypotheses": [
                    {
                        "hypothesis_id": f"hypo-{incident_target or 'none'}",
                        "candidate_service": incident_target or "unknown",
                        "likelihood": "LOW",
                        "confidence_score": 0.50 if incident_target else 0.20,
                        "evidence": evidence,
                        "affected_dependencies": [s for s in affected if s != incident_target],
                    }
                ],
                "decision_source": "deterministic",
            }

        # Dependencies point from a service to the services it depends on.
        # Prefer an anomalous dependency as the root cause over its consumer.
        root_svc = anomalous_nodes[0][0]
        anomalous_services = {service for service, _ in anomalous_nodes}
        for service, _ in anomalous_nodes:
            if any(
                dependency in anomalous_services
                for dependency in self.dependency_graph.get(service, [])
            ):
                root_svc = next(
                    dependency for dependency in self.dependency_graph.get(service, [])
                    if dependency in anomalous_services
                )
                break

        # Injected incident target takes precedence as root cause
        if incident_target:
            root_svc = incident_target

        # Authoritative graph blast radius closure (reverse dependency traversal)
        impact = self.estimate_experiment_impact(root_svc)
        topology_affected_services = impact["affected_services"]
        topology_blast_radius_fraction = impact["blast_radius_fraction"]

        # Active telemetry anomaly statistics (observed affected services)
        telemetry_anomaly_services = [service for service, _ in anomalous_nodes]
        telemetry_anomaly_fraction = round(len(anomalous_nodes) / total_services, 3)
        affected_services = list(topology_affected_services)
        affected_count = len(affected_services)
        blast_radius_fraction = telemetry_anomaly_fraction

        observed_count = available_count
        reasons = sorted({reason for detail in anomaly_details for reason in detail["reasons"]})
        evidence = f"{len(anomalous_nodes)} of {observed_count} services with available telemetry exceeded {', '.join(reasons)}."
        if incident_target:
            evidence = f"The harness recorded a fault injection against {incident_target}. " + evidence

        uncertainty_factors = []
        if unavailable_services:
            uncertainty_factors.append(f"Missing telemetry for {len(unavailable_services)} services: {', '.join(unavailable_services)}")
        if len(anomalous_nodes) == 1:
            confidence_score = 0.95
        else:
            confidence_score = 0.85

        hypotheses = [
            {
                "hypothesis_id": f"hypo-{root_svc}",
                "candidate_service": root_svc,
                "likelihood": "HIGH" if confidence_score >= 0.8 else "MEDIUM",
                "confidence_score": confidence_score,
                "evidence": evidence,
                "affected_dependencies": [s for s in affected_services if s != root_svc],
            }
        ]

        code_intelligence_evidence = []
        if self.code_intelligence is not None:
            try:
                if hasattr(self.code_intelligence, "search_symbols"):
                    symbols = self.code_intelligence.search_symbols(root_svc, limit=3) or []
                elif hasattr(self.code_intelligence, "find_symbols"):
                    symbols = self.code_intelligence.find_symbols(root_svc)[:3] or []
                elif hasattr(self.code_intelligence, "find_symbol"):
                    symbols = self.code_intelligence.find_symbol(root_svc)[:3] or []
                else:
                    symbols = []
                for symbol in symbols:
                    line_no = getattr(symbol, "line_start", getattr(symbol, "line", None))
                    code_intelligence_evidence.append({
                        "symbol": getattr(symbol, "name", None),
                        "file": getattr(symbol, "file_path", None),
                        "line": line_no,
                        "source": "Code Intelligence symbol index",
                    })
            except Exception as exc:
                uncertainty_factors.append(f"Code Intelligence lookup unavailable: {type(exc).__name__}: {exc}")

        result: Dict[str, Any] = {
            "root_cause_service": root_svc,
            "blast_radius_fraction": blast_radius_fraction,
            "blast_radius_numerator": len(anomalous_nodes),
            "blast_radius_denominator": total_services,
            "within_safety_budget": blast_radius_fraction <= self.blast_radius_budget,
            "affected_services": affected_services,
            "topology_affected_services": topology_affected_services,
            "topology_blast_radius_fraction": topology_blast_radius_fraction,
            "topology_numerator": len(topology_affected_services),
            "anomaly_details": anomaly_details,
            "code_intelligence_evidence": code_intelligence_evidence,
            "telemetry_anomaly_count": len(anomalous_nodes),
            "telemetry_anomaly_services": telemetry_anomaly_services,
            "telemetry_anomaly_fraction": telemetry_anomaly_fraction,
            "observed_service_count": available_count,
            "unavailable_services": unavailable_services,
            "dependency_service_count": total_services,
            "safety_budget_fraction": self.blast_radius_budget,
            "evidence": evidence,
            "confidence_score": confidence_score,
            "uncertainty_factors": uncertainty_factors,
            "hypotheses": hypotheses,
            "decision_source": "deterministic",
        }

        # Query RAG for relevant runbooks or past verified exemplars
        rag_citations = []
        if self.knowledge_store is not None:
            try:
                rag_matches = self.knowledge_store.search(
                    target_service=root_svc,
                    fault_category=fault_category or "any",
                    limit=2,
                )
                for match in rag_matches:
                    rag_citations.append({
                        "doc_id": match.document.doc_id,
                        "title": match.document.title,
                        "category": match.document.category.value,
                        "snippet": match.evidence_snippet[:150],
                    })
            except Exception as exc:
                logger.debug("KnowledgeStore lookup during investigation bypassed: %s", exc)
        result["rag_citations"] = rag_citations

        # Genuine LLM reasoning over multi-service evidence
        if self.llm_client is not None:
            user_prompt = (
                f"Target Microservice: {incident_target or root_svc}\n"
                f"Observed Anomalous Services ({len(anomalous_nodes)}):\n"
                + "\n".join(
                    f"- {d['service']}: p99={d['p99_latency_ms']:.1f}ms, error_rate={d['error_rate'] * 100:.2f}%, reasons={', '.join(d['reasons'])}"
                    for d in anomaly_details
                ) + "\n\n"
                f"Dependency Graph (Consumer -> Depends On):\n{self.dependency_graph}\n\n"
                f"System Intelligence Status: {system_intelligence_analysis or 'Available'}\n"
                f"Incident Injected Target (if known): {incident_target or 'Unknown'}\n"
                f"Retrieved Operational Runbooks/Exemplars: {rag_citations or 'None available'}\n\n"
                f"Code Intelligence references (repository context only, not runtime proof): {code_intelligence_evidence or 'None available'}\n\n"
                "Diagnose the root-cause service and fault propagation path."
            )
            try:
                llm_res = invoke_structured(
                    self.llm_client, INCIDENT_INVESTIGATOR_PROMPT, user_prompt, include_metadata=True
                )
                if isinstance(llm_res, dict):
                    proposed_rc = llm_res.get("root_cause_service")
                    if proposed_rc and proposed_rc in self.dependency_graph:
                        # Reject mismatched root cause that conflicts with known target or observed anomalies
                        is_valid_rc = False
                        if incident_target and proposed_rc == incident_target:
                            is_valid_rc = True
                        elif not incident_target and (not anomalous_services or proposed_rc in anomalous_services):
                            is_valid_rc = True
                        elif proposed_rc in anomalous_services:
                            is_valid_rc = True

                        if is_valid_rc:
                            result["root_cause_service"] = proposed_rc
                            # Recompute topology impact if root cause changed cleanly
                            impact = self.estimate_experiment_impact(proposed_rc)
                            result["topology_affected_services"] = impact["affected_services"]
                            result["topology_blast_radius_fraction"] = impact["blast_radius_fraction"]
                            result["topology_numerator"] = len(impact["affected_services"])
                        else:
                            logger.warning(
                                "Rejecting mismatched root-cause candidate '%s' from model/fallback; "
                                "does not match incident target '%s' or observed anomalies %s.",
                                proposed_rc, incident_target, list(anomalous_services)
                            )
                            result.setdefault("uncertainty_factors", []).append(
                                f"Model proposed root cause '{proposed_rc}' rejected: contradicts observed telemetry and target '{root_svc}'."
                            )

                    if llm_res.get("confidence_score") is not None:
                        result["confidence_score"] = float(llm_res["confidence_score"])
                    if llm_res.get("hypotheses"):
                        clean_hypos = []
                        for h in llm_res["hypotheses"]:
                            cand = h.get("candidate_service")
                            if cand == result["root_cause_service"] or cand in anomalous_services or cand in result["affected_services"]:
                                clean_hypos.append(h)
                        if clean_hypos:
                            result["hypotheses"] = clean_hypos
                    if llm_res.get("likely_causal_path"):
                        result["likely_causal_path"] = llm_res["likely_causal_path"]
                    if llm_res.get("evidence"):
                        result["evidence"] = llm_res["evidence"]
                    if llm_res.get("uncertainty_factors"):
                        result["uncertainty_factors"].extend(llm_res["uncertainty_factors"])
                    result["decision_source"] = llm_res.get("_decision_source", "llm")
                    result["model"] = llm_res.get("_model")
                    result["provider"] = llm_res.get("_provider")
                    result["latency_seconds"] = llm_res.get("_latency_seconds")
                    result["fallback_reason"] = llm_res.get("_fallback_reason")
                    result["prompt_tokens"] = llm_res.get("_prompt_tokens")
                    result["completion_tokens"] = llm_res.get("_completion_tokens")
            except Exception as exc:
                logger.debug("Incident Investigator LLM call bypassed: %s", exc)

        return result

    def estimate_experiment_impact(
        self,
        target_service: str,
        predicted_propagation: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Estimate the services a fault can reach from the dependency graph.

        The graph is stored as consumer -> dependencies, so impact traverses
        the reverse edges. LLM predictions can add known services, but cannot
        remove graph-derived consumers or reduce the calculated fraction.
        """
        reverse_edges: Dict[str, List[str]] = {service: [] for service in self.dependency_graph}
        for consumer, dependencies in self.dependency_graph.items():
            for dependency in dependencies:
                reverse_edges.setdefault(dependency, []).append(consumer)

        impacted = {target_service} if target_service in reverse_edges else set()
        queue = list(impacted)
        while queue:
            service = queue.pop(0)
            for consumer in reverse_edges.get(service, []):
                if consumer not in impacted:
                    impacted.add(consumer)
                    queue.append(consumer)

        known_services = set(self.dependency_graph)
        ordered = [service for service in self.dependency_graph if service in impacted]
        if target_service not in known_services:
            ordered.append(target_service)
        total = max(len(self.dependency_graph), 1)
        return {
            "target_service": target_service,
            "affected_services": ordered,
            "blast_radius_fraction": round(len(ordered) / total, 3),
            "dependency_service_count": total,
        }
