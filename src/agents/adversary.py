"""
Adversary Agent (paper Section IV.B / V.B).

Implements intelligent fault injection using a ReAct + Chain-of-Thought loop:
  1. Reason over the service dependency graph + prior experiment history to
     identify the most promising untested vulnerability vector.
  2. Propose a fault-injection hypothesis (category, target, predicted
     propagation, expected observable impact) as a typed FaultReport.
  3. (Orchestration layer) submits the FaultReport to Sentinel for
     authorization before any real injection happens.
  4. Once authorized, dispatch the fault via Chaos Mesh.
"""
from __future__ import annotations
import uuid
from typing import Any, Dict, List, Optional

from src.agents.llm_client import ChatModelLike, invoke_structured, LLMParseError
from src.safety.guardrails import enforce_fault_whitelist, SafetyViolation, WHITELISTED_FAULTS
from src.state.schemas import FaultReport, FaultCategory, GraphState

SYSTEM_PROMPT = """You are the Adversary Agent in an autonomous chaos-engineering system.
Your job is to systematically discover resilience weaknesses in a microservices system
by proposing ONE fault injection at a time.

Rules:
- You may ONLY choose a fault_category from this exact set: {allowed_categories}
- Use chain-of-thought: first reason about which service is most likely to reveal a
  NEW weakness given the dependency graph and past experiments (avoid repeating an
  identical (fault_category, target_service) pair already in the experiment history).
- Predict the failure propagation path through dependent services BEFORE proposing
  the injection.
- Keep blast_radius_fraction conservative (typically 0.05-0.25) unless you have strong
  justification for a wider-reaching experiment.

Respond as JSON with exactly these keys:
{{
  "fault_category": "<one of the allowed categories>",
  "target_service": "<service name from the dependency graph>",
  "parameters": {{...fault-specific parameters, e.g. latency_ms, loss_percent...}},
  "predicted_propagation": ["service_a", "service_b", ...],
  "expected_observable_impact": "<one sentence>",
  "reasoning_trace": "<2-4 sentences of chain-of-thought>",
  "blast_radius_fraction": <float between 0.0 and 1.0>
}}
"""


class AdversaryAgent:
    def __init__(self, client: ChatModelLike):
        self.client = client

    def propose_fault(
        self,
        dependency_graph: Dict[str, List[str]],
        experiment_history: List[FaultReport],
        namespace: str,
        incident_analysis: Optional[Dict[str, Any]] = None,
    ) -> FaultReport:
        history_summary = [
            {"fault_category": fr.fault_category.value, "target_service": fr.target_service}
            for fr in experiment_history
        ]
        user_prompt = (
            f"Service dependency graph (service -> depends_on):\n{dependency_graph}\n\n"
            f"Prior experiments already attempted this scenario:\n{history_summary}\n\n"
            f"Incident investigation findings:\n{incident_analysis or 'No active incident evidence.'}\n\n"
            f"Target namespace: {namespace}\n"
            "Propose the next fault injection."
        )
        system_prompt = SYSTEM_PROMPT.format(allowed_categories=sorted(WHITELISTED_FAULTS))

        try:
            result = invoke_structured(self.client, system_prompt, user_prompt, include_metadata=True)
        except LLMParseError as e:
            # Hallucination-safety fallback: pick the least-recently-tried
            # whitelisted category against an arbitrary known service rather
            # than propagate a malformed/unsafe action.
            return self._fallback_fault(dependency_graph, experiment_history, namespace, reason=str(e))

        try:
            fault_category = FaultCategory(result["fault_category"])
            enforce_fault_whitelist(fault_category.value)
        except (KeyError, ValueError, SafetyViolation) as e:
            return self._fallback_fault(dependency_graph, experiment_history, namespace, reason=str(e))

        return FaultReport(
            message_id=f"fault-{uuid.uuid4().hex[:8]}",
            fault_category=fault_category,
            target_service=result.get("target_service", next(iter(dependency_graph), "unknown")),
            target_namespace=namespace,
            parameters=result.get("parameters", {}),
            predicted_propagation=result.get("predicted_propagation", []),
            expected_observable_impact=result.get("expected_observable_impact", ""),
            reasoning_trace=result.get("reasoning_trace", ""),
            decision_source=result.get("_decision_source", "llm"),
            fallback_reason=result.get("_fallback_reason"),
            provider=result.get("_provider"),
            model=result.get("_model"),
            llm_attempted=result.get("_attempted"),
            attempt_count=result.get("_attempt_count"),
            retry_count=result.get("_retry_count"),
            structured_output_valid=result.get("_structured_output_valid"),
            llm_latency_seconds=result.get("_latency_seconds"),
            prompt_tokens=result.get("_prompt_tokens"),
            completion_tokens=result.get("_completion_tokens"),
            blast_radius_fraction=float(result.get("blast_radius_fraction", 0.1)),
        )

    def _fallback_fault(
        self,
        dependency_graph: Dict[str, List[str]],
        experiment_history: List[FaultReport],
        namespace: str,
        reason: str,
    ) -> FaultReport:
        tried = {(fr.fault_category, fr.target_service) for fr in experiment_history}
        for category in sorted(WHITELISTED_FAULTS):
            for service in dependency_graph:
                if (FaultCategory(category), service) not in tried:
                    return FaultReport(
                        message_id=f"fault-fallback-{uuid.uuid4().hex[:8]}",
                        fault_category=FaultCategory(category),
                        target_service=service,
                        target_namespace=namespace,
                        expected_observable_impact="unknown (fallback path -- LLM output rejected)",
                        reasoning_trace=f"Fallback triggered: {reason}",
                        decision_source="deterministic_fallback",
                        fallback_reason=reason[:500],
                        llm_attempted=("No LLM provider client configured" not in reason),
                        blast_radius_fraction=0.05,
                    )
        # Exhausted combinations -- signal caller to end the scenario.
        raise RuntimeError("Adversary exhausted all whitelisted (fault, service) combinations.")

    def inject(self, custom_api, fault: FaultReport, target_labels: Dict[str, str]) -> Dict[str, Any]:
        """Execute the fault via Chaos Mesh. Only call this AFTER Sentinel
        has returned an APPROVED ExperimentAuthorization for this fault."""
        from src.tools import chaos_mesh_tools
        return chaos_mesh_tools.inject_fault(
            custom_api, fault.fault_category, target_labels,
            namespace=fault.target_namespace, **fault.parameters,
        )

    # ------------------------------------------------------------------ #
    # Exploratory fault proposal (for unpredictable failure discovery)
    # ------------------------------------------------------------------ #

    def propose_exploratory_fault(
        self,
        dependency_graph: Dict[str, List[str]],
        experiment_history: List[FaultReport],
        anomaly_reports: List[Any],
        namespace: str,
    ) -> FaultReport:
        """Propose a NOVEL fault injection that goes beyond the 5 standard
        categories. Uses LLM reasoning over the dependency graph, experiment
        history, and any detected anomalies to hypothesize an unpredictable
        failure mode and design a chaos experiment to test it.

        The resulting FaultReport has fault_category=EMERGENT and carries
        the chaos_type + parameters needed for the generic Chaos Mesh path.
        """
        from src.tools.chaos_mesh_tools import _EMERGENT_DISPATCH

        available_types = sorted(_EMERGENT_DISPATCH.keys())
        history_summary = [
            {"fault_category": fr.fault_category.value, "target_service": fr.target_service}
            for fr in experiment_history
        ]
        anomaly_summary = [
            {"type": getattr(a, "anomaly_type", "unknown"),
             "services": getattr(a, "affected_services", []),
             "description": getattr(a, "description", "")}
            for a in (anomaly_reports or [])
        ]

        user_prompt = (
            f"Service dependency graph:\n{dependency_graph}\n\n"
            f"Prior experiments (standard 5 types):\n{history_summary}\n\n"
            f"Recently detected anomalies:\n{anomaly_summary}\n\n"
            f"Available Chaos Mesh types: {available_types}\n\n"
            f"Target namespace: {namespace}\n\n"
            "Propose a NOVEL fault injection to test for an unpredictable "
            "failure mode not covered by standard pod_termination, network_latency, "
            "resource_exhaustion, packet_loss, or configuration_drift."
        )

        exploratory_prompt = (
            "You are an advanced chaos engineer tasked with discovering UNPREDICTABLE "
            "failure modes in a microservices system. Beyond the standard 5 fault "
            "categories, propose a novel chaos experiment.\n\n"
            "Consider these attack vectors:\n"
            "- HTTPChaos: HTTP request/response manipulation (abort, delay, replace "
            "body/headers). Use for API-level failures like 503s, corrupted responses.\n"
            "- DNSChaos: DNS resolution failures. Use for service discovery disruption.\n"
            "- IOChaos: Filesystem I/O faults (latency, errors). Use for disk/storage "
            "related failures.\n"
            "- TimeChaos: Clock skew injection. Use for distributed system timing issues "
            "(TTL failures, token expiry, cache invalidation).\n"
            "- Also consider COMPOSITE approaches: combining mild versions of multiple "
            "faults to create realistic cascading failure scenarios.\n\n"
            "Respond as JSON with:\n"
            "{\n"
            '  "chaos_type": "<one of the available types>",\n'
            '  "target_service": "<service name>",\n'
            '  "parameters": {<chaos-type specific params>},\n'
            '  "predicted_propagation": ["svc1", "svc2"],\n'
            '  "expected_observable_impact": "<one sentence>",\n'
            '  "reasoning_trace": "<2-4 sentences of chain-of-thought>",\n'
            '  "blast_radius_fraction": <float 0.05-0.15>\n'
            "}"
        )

        try:
            result = invoke_structured(self.client, exploratory_prompt, user_prompt)
        except LLMParseError as e:
            return self._fallback_exploratory(dependency_graph, namespace, str(e))

        chaos_type = result.get("chaos_type", "HTTPChaos")
        if chaos_type not in available_types:
            chaos_type = "HTTPChaos"

        parameters = result.get("parameters", {})
        parameters["chaos_type"] = chaos_type

        return FaultReport(
            message_id=f"fault-exploratory-{uuid.uuid4().hex[:8]}",
            fault_category=FaultCategory.EMERGENT,
            target_service=result.get("target_service", next(iter(dependency_graph), "frontend")),
            target_namespace=namespace,
            parameters=parameters,
            predicted_propagation=result.get("predicted_propagation", []),
            expected_observable_impact=result.get("expected_observable_impact", "Novel failure mode test"),
            reasoning_trace=result.get("reasoning_trace", ""),
            blast_radius_fraction=min(0.15, float(result.get("blast_radius_fraction", 0.05))),
        )

    def _fallback_exploratory(
        self,
        dependency_graph: Dict[str, List[str]],
        namespace: str,
        reason: str,
    ) -> FaultReport:
        """Safe fallback for exploratory faults: minimal HTTPChaos test."""
        target = next(iter(dependency_graph), "frontend")
        return FaultReport(
            message_id=f"fault-exploratory-fallback-{uuid.uuid4().hex[:8]}",
            fault_category=FaultCategory.EMERGENT,
            target_service=target,
            target_namespace=namespace,
            parameters={"chaos_type": "HTTPChaos", "abort": True, "abort_code": 503, "duration": "30s"},
            expected_observable_impact="HTTP 503 abort (exploratory fallback)",
            reasoning_trace=f"Exploratory fallback triggered: {reason}",
            blast_radius_fraction=0.05,
        )

