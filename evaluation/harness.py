"""
Evaluation harness comparing three arms per scenario (paper Table IV/V,
Section V.E, RO7): manual baseline, rule-based tool baseline, and the
proposed multi-agent framework.

*** ACADEMIC INTEGRITY NOTE ***
This harness can run in two modes:

  - mode="live": the proposed-framework arm drives REAL Kubernetes/Prometheus/
    Chaos Mesh calls against whatever cluster your kubeconfig points at (your
    minikube cluster). Every RunResult produced this way has is_simulated=False.

  - mode="simulated": all three arms run against an in-memory FaultSimulator
    instead of a real cluster. This exists ONLY so you can exercise/debug the
    harness logic without a cluster available. Every RunResult produced this
    way is tagged is_simulated=True, and `export_markdown` / `export_csv`
    print a loud warning banner if any simulated rows are present.

Your methodology (Section 3.4 / Phase 2) states manual and rule-based
baselines are established by the researcher performing runbooks -- do NOT
report simulated-mode numbers as thesis results. Use `load_manual_baseline()`
to bring in your own hand-timed runbook data, and `mode="live"` for the
proposed-framework arm once your minikube/Prometheus/Chaos Mesh stack is up.
"""
from __future__ import annotations
import csv
import json
import logging
import os
import time
import random
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Literal

from src.config import SAFETY, EVAL, K8S, PROMETHEUS
from src.state.schemas import GraphState, MetricsSnapshot, FaultReport, HealthStatus, AgentExecutionResult
from src.agents.adversary import AdversaryAgent
from src.agents.remediation import RemediationAgent
from src.agents.sentinel import SentinelAgent
from src.agents.experiment_planner import ExperimentPlannerAgent
from src.agents.recovery import RecoveryAgent as MethodologyRecoveryAgent
from src.agents.system_intelligence import SystemIntelligenceAgent
from src.agents.incident_investigator import IncidentInvestigatorAgent
from src.agents.validation import ValidationAgent
from src.agents.llm_client import build_reasoning_client, build_monitor_client
from src.orchestration.graph import build_chaos_graph, build_5agent_pipeline
from evaluation.scenarios import ScenarioDefinition, generate_scenarios

logger = logging.getLogger(__name__)


def _unverified_fault_cleanup(reason: str = "Fault cleanup has not been verified.") -> Dict[str, Any]:
    """Fail-closed cleanup state; only observed removal may set verified."""
    return {"attempted": False, "verified": False, "error": reason}


def _to_plain(value):
    """Convert Pydantic/enum graph state values into JSON-safe data."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, dict):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    return value


def _structured_agent_results(state: dict, execution_mode: str, namespace: str) -> Dict[str, Any]:
    """Validate five per-agent contracts from the graph's recorded runtime state."""
    # Graph implementations return a mapping, but tolerate adapters/test doubles
    # that return an unexpected object. The trace should expose that as absent
    # evidence instead of failing while formatting the result.
    if not isinstance(state, dict):
        state = {}
    logs = _to_plain(state.get("experiment_log", []))
    current_metrics = _to_plain(state.get("current_metrics", {}))
    analysis = _to_plain(state.get("incident_analysis", {}))
    system = analysis.get("system_intelligence", {}) if isinstance(analysis, dict) else {}
    investigator = analysis.get("incident_investigator", {}) if isinstance(analysis, dict) else {}
    faults = _to_plain(state.get("fault_reports", []))
    authorizations = _to_plain(state.get("experiment_authorizations", []))
    healing = _to_plain(state.get("healing_confirmations", []))
    validation = _to_plain(state.get("validation_result", {}))
    target = state.get("target_service")
    target = target if isinstance(target, str) and target else "unknown"
    experiment_id = state.get("experiment_id") or state.get("scenario_id")
    experiment_id = experiment_id if isinstance(experiment_id, str) and experiment_id else "unknown"
    run_id = state.get("run_id") if isinstance(state.get("run_id"), str) else None

    def phase_logs(phase):
        return [row for row in logs if isinstance(row, dict) and row.get("phase") == phase]

    def llm_info(data, required):
        data = data if isinstance(data, dict) else {}
        source = data.get("decision_source", data.get("_decision_source", "not_attempted"))
        reason = data.get("fallback_reason", data.get("_fallback_reason"))
        attempted = data.get("llm_attempted", data.get("attempted", data.get("_attempted")))
        if attempted is None:
            attempted = source == "llm" or (
                source == "deterministic_fallback"
                and reason != "No LLM provider client configured"
            )
        if source == "llm":
            status = "LLM_SUCCESS"
        elif source == "deterministic_fallback":
            status = "DETERMINISTIC_FALLBACK_AFTER_LLM_FAILURE" if attempted else "DETERMINISTIC_FALLBACK_NO_CLIENT"
        elif source == "deterministic" and not required:
            status = "NOT_REQUIRED"
        elif source == "deterministic":
            status = "NOT_ATTEMPTED"
        else:
            status = "NOT_ATTEMPTED"
        return {
            "required": required,
            "provider": data.get("provider", data.get("_provider")),
            "model": data.get("model", data.get("_model")),
            "status": status,
            "attempted": bool(attempted),
            "attempt_count": data.get("attempt_count", data.get("_attempt_count", 1 if attempted else 0)),
            "retry_count": data.get("retry_count", data.get("_retry_count", 0)),
            "structured_output_valid": data.get("structured_output_valid", data.get("_structured_output_valid")),
            "latency_seconds": data.get("llm_latency_seconds", data.get("latency_seconds", data.get("_latency_seconds"))),
            "prompt_tokens": data.get("prompt_tokens", data.get("_prompt_tokens")),
            "completion_tokens": data.get("completion_tokens", data.get("_completion_tokens")),
            "fallback_reason": reason,
        }

    system_logs = phase_logs("system_intelligence")
    metric_evidence = []
    if system_logs:
        metric = (system_logs[0].get("detail") or {}).get("metrics", {})
        if isinstance(metric, dict):
            metric_evidence.append({
                "source": "simulator" if execution_mode == "simulated" else "Prometheus",
                "source_type": "metric_snapshot",
                "observed_at": metric.get("timestamp"),
                "target_service": target,
                "valid": metric.get("metrics_available") is True,
                "metrics": metric,
            })
    degraded = system.get("degraded_services", []) if isinstance(system, dict) else []
    degraded_names = [
        str(item.get("service", "unknown")) if isinstance(item, dict) else str(item)
        for item in degraded
    ]
    inv_evidence = (
        investigator.get("anomaly_details", [])
        + investigator.get("code_intelligence_evidence", [])
        + investigator.get("rag_citations", [])
        if isinstance(investigator, dict) else []
    )
    fault = faults[-1] if faults else {}
    authorization = authorizations[-1] if authorizations else {}
    confirmation = healing[-1] if healing else {}

    specs = [
        ("system_intelligence", "System Intelligence Agent", "system_intelligence", bool(system_logs), system,
         (f"Assessment: {system.get('overall_status', 'unknown')}; {system.get('metrics_available_count', 0)} service metric snapshots available; degraded services: {', '.join(degraded_names) or 'none recorded'}." if system_logs else "Telemetry assessment did not run."),
         "SUCCESS" if system.get("metrics_available_count", 0) else ("PARTIAL" if system_logs else "BLOCKED"),
         metric_evidence, metric_evidence, {"health_status": system.get("overall_status"), "anomaly_detected": system.get("anomaly_detected")},
         [], [], llm_info(system, False), system.get("confidence"), system.get("uncertainty_factors", [])),
        ("incident_investigator", "Incident Investigator Agent", "incident_investigator", bool(phase_logs("incident_investigator")), investigator,
         (f"Observed candidate: {investigator.get('root_cause_service')}." if investigator.get("root_cause_service") else "No root cause was isolated from the recorded evidence.") if phase_logs("incident_investigator") else "Investigation did not run.",
         "SUCCESS" if phase_logs("incident_investigator") and investigator.get("within_safety_budget", True) else ("BLOCKED" if not phase_logs("incident_investigator") else "PARTIAL"),
         inv_evidence, inv_evidence, {"root_cause_service": investigator.get("root_cause_service"), "within_safety_budget": investigator.get("within_safety_budget"), "topology_impact": investigator.get("topology_blast_radius_fraction"), "observed_anomaly_footprint": investigator.get("telemetry_anomaly_fraction")},
         [], [], llm_info(investigator, True), investigator.get("confidence_score"), investigator.get("uncertainty_factors", [])),
        ("experiment_planner", "Experiment Planner Agent", "experiment_planner", bool(phase_logs("experiment_planner")), fault,
         (f"Proposed {fault.get('fault_category')} for {fault.get('target_service')} with recorded parameters." if fault else "No fault proposal was recorded."),
         "SUCCESS" if fault and authorization.get("decision") in ("approved", "APPROVED") else ("BLOCKED" if not authorization or authorization.get("decision") not in ("approved", "APPROVED") else "PARTIAL"),
         ([{"source": "graph_state", "fault_category": fault.get("fault_category"), "target_service": fault.get("target_service"), "parameters": fault.get("parameters")} ] if fault else []),
         ([{"source": "safety_gate", "decision": authorization.get("decision"), "reason": authorization.get("reason")} ] if authorization else []), {"decision": authorization.get("decision"), "reason": authorization.get("reason"), "proposed_fault": fault},
         ([{"type": "fault_plan", "proposed": fault, "authorized": authorization.get("decision")} ] if fault else []),
         [{"operation": "fault_injector", **(phase_logs("fault_injector")[-1].get("detail") or {})}] if phase_logs("fault_injector") else [],
         llm_info(fault, True), None, []),
        ("recovery", "Recovery Agent", "recovery", bool(phase_logs("recovery")), confirmation,
         (f"Executor reported: {confirmation.get('action_taken') or 'operation completed without an action description'}." if confirmation else "No recovery executor result was recorded."),
         "SUCCESS" if confirmation.get("success") else ("FAILED" if confirmation else "BLOCKED"),
         [], [], {"success": confirmation.get("success"), "proposed_action": (phase_logs("recovery")[-1].get("detail") or {}).get("proposed_action") if phase_logs("recovery") else None, "executor_action": confirmation.get("action_taken"), "executor_success": confirmation.get("success")},
         ([{"type": "executed_action", "action": confirmation.get("action_taken"), "category": confirmation.get("remediation_category")} ] if confirmation else []),
         ([{"operation": "typed_recovery_executor", "result": confirmation.get("action_taken"), "effects": confirmation.get("secondary_effects_observed", [])}] if confirmation else []),
         llm_info(phase_logs("recovery")[-1].get("detail", {}) if phase_logs("recovery") else {}, True), None, []),
        ("validation", "Validation Agent", "validation", bool(phase_logs("validation")), validation,
         ("Independent recovery checks passed." if validation.get("verification_passed") else "Recovery is not independently verified.") + (f" Recorded failed criteria: {'; '.join(str(item) for item in validation.get('failed_criteria', []))}." if validation.get("failed_criteria") else ""),
         "SUCCESS" if validation.get("verification_passed") else ("INCONCLUSIVE" if not validation.get("metrics_available", True) else "FAILED"),
         [], [{"source": "Prometheus" if execution_mode == "live" else "simulator", "metrics": current_metrics, "valid": validation.get("metrics_available", current_metrics.get("metrics_available"))}],
         {"verification_passed": validation.get("verification_passed"), "failed_criteria": validation.get("failed_criteria", [])},
         [], [], llm_info(validation, True), None, validation.get("failed_criteria", [])),
    ]

    results = {}
    for key, agent, phase, ran, source_data, summary, status, observations, evidence, decision, actions, tool_calls, llm, confidence, limitations in specs:
        phase_entries = phase_logs(phase)
        start = phase_entries[0].get("timestamp") if phase_entries else None
        end = phase_entries[-1].get("timestamp") if phase_entries else None
        payload = {
            "experiment_id": experiment_id,
            "run_id": run_id,
            "agent": agent,
            "phase": phase,
            "execution_mode": execution_mode if execution_mode in ("live", "simulated") else "unknown",
            "status": status,
            "summary": summary,
            "target": {"service": target, "namespace": namespace},
            "observations": observations,
            "evidence": evidence,
            "reasoning_summary": source_data.get("reasoning_summary") or source_data.get("evidence") or source_data.get("reasoning"),
            "decision": decision,
            "actions": actions,
            "tool_calls": tool_calls,
            "llm": llm,
            "confidence": {"value": confidence, "explanation": source_data.get("uncertainty_factors", []) if isinstance(source_data, dict) else []},
            "limitations": list(limitations or []),
            "next_step": None,
            "started_at": start,
            "completed_at": end,
        }
        results[key] = AgentExecutionResult.model_validate(payload).model_dump(mode="json")
    return results


def _trace_state(state: dict, execution_mode: str = "unknown", namespace: str = "") -> Dict[str, Any]:
    if not isinstance(state, dict):
        state = {}
    keys = (
        "experiment_log", "incident_analysis", "current_metrics", "service_metrics", "baseline_service_metrics", "fault_reports",
        "experiment_authorizations", "diagnostic_requests", "healing_confirmations",
        "validation_result", "health_status", "target_service", "terminated_reason",
        "baseline_safety_gate", "agent_results", "experiment_id", "run_id", "fault_cleanup",
    )
    trace = {key: _to_plain(state[key]) for key in keys if key in state}
    trace["agent_results"] = _structured_agent_results(state, execution_mode, namespace)
    return trace


def _observed_fault_anomaly(state: dict, fault_injected: bool) -> bool:
    """Report detection only when post-injection telemetry contains an anomaly."""
    if not fault_injected:
        return False
    analysis = state.get("incident_analysis", {})
    investigator = analysis.get("incident_investigator", {}) if isinstance(analysis, dict) else {}
    if not isinstance(investigator, dict):
        return False
    return bool(
        int(investigator.get("telemetry_anomaly_count", 0) or 0) > 0
        or investigator.get("telemetry_anomaly_services")
    )


@dataclass
class RunResult:
    scenario_id: str
    arm: Literal["manual", "rule_based", "proposed"]
    fault_category: str
    ttr_seconds: Optional[float]
    recovered: bool
    vulnerability_detected: bool
    is_simulated: bool
    notes: str = ""
    api_cost_usd: Optional[float] = None
    cycles_used: Optional[int] = None
    wall_clock_seconds: Optional[float] = None  # real wall-clock time for live runs
    trace_data: Dict[str, Any] = field(default_factory=dict)
    execution_error: Optional[str] = None
    repetition: int = 1
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    run_id: Optional[str] = None
    fault_resource_created: Optional[bool] = None
    fault_activation_verified: Optional[bool] = None


# --------------------------------------------------------------------------- #
# In-memory simulator (debugging aid only -- see integrity note above)
# --------------------------------------------------------------------------- #

class FaultSimulator:
    """Deterministic-ish, seedable model of fault impact + recovery, used only
    in mode='simulated'. Reproduces the qualitative shape of the paper's
    scenarios (config-drift/cascading are harder for the rule-based arm to
    fully resolve) without claiming to be real infrastructure."""

    def __init__(self, scenario: ScenarioDefinition, seed: int = 42):
        self._rng = random.Random(seed + hash(scenario.scenario_id) % 10_000)
        self.scenario = scenario
        self._injected = False
        self._remediated = False
        self._ticks_since_injection = 0

    def inject(self):
        self._injected = True
        self._ticks_since_injection = 0

    def remediate(self, category: str) -> bool:
        # Configuration-drift responds only to configuration_based remediation.
        if self.scenario.fault_category.value == "configuration_drift" and category != "configuration_based":
            return False
        # Emergent faults respond to dynamic remediation (or any remediation as
        # the system is discovering what works).
        if self.scenario.fault_category.value == "emergent" and category not in ("dynamic", "restart_based"):
            return False
        self._remediated = True
        return True

    def tick_metrics(self) -> MetricsSnapshot:
        if not self._injected or self._remediated:
            return MetricsSnapshot(error_rate=0.0, p99_latency_ms=self._rng.uniform(40, 90))
        self._ticks_since_injection += 1
        severity = {
            "pod_termination": 0.35, "network_latency": 0.25, "resource_exhaustion": 0.30,
            "packet_loss": 0.20, "configuration_drift": 0.40,
            "emergent": 0.30,  # Novel faults: moderate default severity
        }.get(self.scenario.fault_category.value, 0.25)

        # Emergent faults can have variable severity based on chaos_type
        if self.scenario.fault_category.value == "emergent":
            chaos_type = self.scenario.parameters.get("chaos_type", "HTTPChaos")
            severity = {
                "HTTPChaos": 0.35, "DNSChaos": 0.40, "IOChaos": 0.30,
                "TimeChaos": 0.25,
            }.get(chaos_type, 0.30)

        decay = max(0.0, 1.0 - self._ticks_since_injection * 0.15)
        return MetricsSnapshot(
            error_rate=severity * decay + self._rng.uniform(0, 0.02),
            p99_latency_ms=300 + severity * 1500 * decay,
            pod_restarts=1 if self.scenario.fault_category.value == "pod_termination" and decay > 0.5 else 0,
            cpu_utilization=0.5 + (0.4 * decay if self.scenario.fault_category.value == "resource_exhaustion" else 0),
        )


# --------------------------------------------------------------------------- #
# Live health polling helper
# --------------------------------------------------------------------------- #

def _poll_until_healthy(
    prom,
    service: str,
    namespace: str,
    timeout_seconds: float = 300.0,
    poll_interval: float = 10.0,
) -> Optional[float]:
    """Poll Prometheus until the target service returns to healthy state.
    Returns seconds to recovery, or None if timeout is reached."""
    from src.tools.prometheus_tools import collect_metrics_snapshot

    start = time.monotonic()
    while (time.monotonic() - start) < timeout_seconds:
        try:
            metrics = collect_metrics_snapshot(prom, service, namespace)
            if metrics.health_score() >= SAFETY.degraded_health_threshold:
                return time.monotonic() - start
        except Exception as e:
            logger.warning("Health poll failed: %s", e)
        time.sleep(poll_interval)
    return None


# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #

class EvaluationHarness:
    def __init__(self, mode: Literal["live", "simulated"] = "simulated", namespace: str = K8S.namespace,
                 results_dir: str = EVAL.results_dir, auto_approve: bool = True,
                 cooldown_seconds: float = 30.0, repetitions: int = 1, cancel_event=None,
                 progress_callback=None,
                 knowledge_store=None,
                 code_intelligence=None,
                 experiment_id: Optional[str] = None,
                 run_id: Optional[str] = None,
                 observation_window_seconds: float = 30.0):
        self.mode = mode
        self.namespace = namespace
        self.results_dir = Path(results_dir)
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.auto_approve = auto_approve
        self.cooldown_seconds = cooldown_seconds
        self.repetitions = repetitions
        self.cancel_event = cancel_event
        self.progress_callback = progress_callback
        self.results: List[RunResult] = []
        self.experiment_id = experiment_id
        self.run_id = run_id
        self._active_experiment_id: Optional[str] = None
        self._active_run_id: Optional[str] = None
        self.observation_window_seconds = max(0.0, float(observation_window_seconds))

        if knowledge_store is None:
            try:
                from src.rag.knowledge_store import KnowledgeStore
                self.knowledge_store = KnowledgeStore(storage_dir=self.results_dir)
            except Exception:
                self.knowledge_store = None
        else:
            self.knowledge_store = knowledge_store

        if code_intelligence is None:
            try:
                from src.onboarding.service import get_active_code_intelligence
                self.code_intelligence = get_active_code_intelligence()
            except Exception:
                self.code_intelligence = None
        else:
            self.code_intelligence = code_intelligence

    # -- proposed framework ------------------------------------------------ #

    def _build_5_agent_graph(
        self,
        dependency_graph: Dict[str, List[str]],
        namespace: str,
        metrics_provider,
        fault_injector,
        label_resolver,
        core_v1=None,
        apps_v1=None,
        experiment_stopper=None,
        all_service_metrics_provider=None,
        scenario_category=None,
        scenario_parameters=None,
        experiment_planner_override=None,
        recovery_override=None,
        cancel_check=None,
        progress_callback=None,
        execution_mode: str = "unknown",
        observation_window_seconds: Optional[float] = None,
    ):
        client = build_reasoning_client() if (self.mode == "live" or not os.getenv("PYTEST_CURRENT_TEST")) else None
        system_intelligence = SystemIntelligenceAgent(
            anomaly_detector=None,
            client=client,
            auto_approve_callback=lambda _fault: self.auto_approve,
        )
        incident_investigator = IncidentInvestigatorAgent(
            dependency_graph=dependency_graph,
            llm_client=client,
            knowledge_store=self.knowledge_store,
            code_intelligence=self.code_intelligence,
            blast_radius_budget=SAFETY.max_blast_radius_fraction,
        )
        experiment_planner = experiment_planner_override or ExperimentPlannerAgent(
            client=client
        )
        recovery = recovery_override or MethodologyRecoveryAgent(
            client=client,
            knowledge_store=self.knowledge_store,
            code_intelligence=self.code_intelligence,
        )
        validation = ValidationAgent(client=client)

        return build_5agent_pipeline(
            system_intelligence_agent=system_intelligence,
            incident_investigator_agent=incident_investigator,
            experiment_planner_agent=experiment_planner,
            recovery_agent=recovery,
            validation_agent=validation,
            dependency_graph=dependency_graph,
            namespace=namespace,
            metrics_provider=metrics_provider,
            fault_injector=fault_injector,
            label_resolver=label_resolver,
            core_v1=core_v1,
            apps_v1=apps_v1,
            experiment_stopper=experiment_stopper,
            all_service_metrics_provider=all_service_metrics_provider,
            scenario_category=scenario_category,
            scenario_parameters=scenario_parameters,
            cancel_check=cancel_check,
            progress_callback=progress_callback,
            execution_mode=execution_mode,
            observation_window_seconds=(
                self.observation_window_seconds
                if observation_window_seconds is None
                else max(0.0, float(observation_window_seconds))
            ),
        )

    def run_proposed_framework(self, scenario: ScenarioDefinition, repetition: int = 1) -> RunResult:
        self._active_experiment_id = self.experiment_id or scenario.scenario_id
        self._active_run_id = self.run_id or f"run-{uuid.uuid4().hex[:12]}"
        if self.mode == "live":
            res = self._run_proposed_live(scenario, repetition)
        else:
            res = self._run_proposed_simulated(scenario, repetition)
        if res.recovered and self.knowledge_store is not None:
            try:
                from src.environment.models import EndToEndExperimentRecord, ExperimentOutcome
                trace = res.trace_data if isinstance(res.trace_data, dict) else {}
                logs = trace.get("experiment_log", [])
                samples = [
                    item.get("detail", {}).get("metrics") for item in logs
                    if isinstance(item, dict) and item.get("phase") == "system_intelligence"
                ]
                healing = trace.get("healing_confirmations", [])
                actual_action = (
                    healing[-1].get("action_taken")
                    if healing and isinstance(healing[-1], dict) else res.notes or None
                )
                rec = EndToEndExperimentRecord(
                    experiment_id=self._active_experiment_id or scenario.scenario_id,
                    run_id=res.run_id or self._active_run_id or "",
                    operator_identity="harness",
                    target_service=scenario.target_service,
                    fault_category=scenario.fault_category.value,
                    mode=self.mode,
                    is_simulated=(self.mode == "simulated"),
                    fault_resource_created=bool(res.fault_resource_created),
                    fault_activation_verified=bool(res.fault_activation_verified),
                    fault_injected=bool(res.fault_activation_verified),
                    anomaly_observed=bool(res.vulnerability_detected),
                    cleanup_verified=bool(res.trace_data.get("fault_cleanup", {}).get("verified", self.mode == "simulated")),
                    outcome=ExperimentOutcome.RECOVERED,
                    validation_passed=True,
                    recovery_action=actual_action,
                    ttr_seconds=res.ttr_seconds,
                    pre_fault_telemetry=samples[0] if samples else None,
                    fault_telemetry=samples[1] if len(samples) > 1 else None,
                    post_recovery_telemetry=trace.get("current_metrics"),
                )
                self.knowledge_store.record_verified_incident(rec)
            except Exception as exc:
                logger.debug("Failed to record harness verified incident in RAG: %s", exc)
        return res

    def _run_proposed_simulated(self, scenario: ScenarioDefinition, repetition: int = 1) -> RunResult:
        from src.onboarding.dynamic_topology import get_effective_dependency_graph
        effective_graph = get_effective_dependency_graph()
        sim = FaultSimulator(scenario)

        # Use genuine reasoning client when available outside pytest
        use_real_llm = not bool(os.getenv("PYTEST_CURRENT_TEST"))
        client = build_reasoning_client() if use_real_llm else None

        experiment_planner = ExperimentPlannerAgent(client=client)
        if client is None:
            experiment_planner.propose_fault = lambda *a, **k: FaultReport(
                message_id=f"fault-{scenario.scenario_id}", fault_category=scenario.fault_category,
                target_service=scenario.target_service, target_namespace=scenario.namespace,
                parameters=scenario.parameters, expected_observable_impact="simulated",
                blast_radius_fraction=0.1,
            )
        recovery = MethodologyRecoveryAgent(
            client=client,
            knowledge_store=self.knowledge_store,
            code_intelligence=self.code_intelligence,
        )

        if client is None:
            def stub_diagnose(diag_req):
                if scenario.fault_category.value == "configuration_drift":
                    category = "configuration_based"
                elif scenario.fault_category.value == "emergent":
                    category = "dynamic"
                else:
                    category = "restart_based"

                ranked = recovery.generate_and_rank_strategies(
                    fault_category=scenario.fault_category.value,
                    target_service=scenario.target_service,
                    context=diag_req.investigation_context or {},
                )
                top_strat = ranked[0] if ranked else None
                return {
                    "remediation_category": _rc(category),
                    "target_service": scenario.target_service,
                    "action_command": f"SIMULATOR: apply {category} remediation to {scenario.target_service}",
                    "root_cause_summary": "simulated",
                    "reasoning_trace": "simulated",
                    "confidence": 0.8,
                    "ranked_strategies": ranked[:3],
                    "top_strategy_citation": top_strat.get("citation") if top_strat else None,
                }
            recovery.diagnose_and_propose = stub_diagnose

        def stub_execute(core_v1, apps_v1, diag_req, proposal, namespace):
            ok = sim.remediate(proposal["remediation_category"].value)
            from src.state.schemas import HealingConfirmation
            return HealingConfirmation(
                message_id=f"heal-{scenario.scenario_id}", related_diagnostic_request_id=diag_req.message_id,
                remediation_category=proposal["remediation_category"],
                action_taken=f"SIMULATOR: FaultSimulator.remediate({proposal['remediation_category'].value}) returned {ok}",
                dry_run_validated=False, success=ok, root_cause_summary="simulated",
            )
        recovery.execute = stub_execute

        def metrics_provider():
            return sim.tick_metrics()

        def fault_injector(fault: FaultReport):
            sim.inject()

        def all_service_metrics_provider():
            service_metrics = {
                svc: MetricsSnapshot(
                    error_rate=0.0,
                    p99_latency_ms=100.0,
                    cpu_utilization=0.5,
                    memory_utilization=0.5,
                )
                for svc in effective_graph
            }
            # Feed the same changing target telemetry into the investigator
            # that the validator sees, so simulated runs exercise detection.
            service_metrics[scenario.target_service] = sim.tick_metrics()
            return service_metrics

        graph = self._build_5_agent_graph(
            dependency_graph=effective_graph,
            namespace=scenario.namespace,
            metrics_provider=metrics_provider,
            fault_injector=fault_injector,
            label_resolver=lambda s: {"app": s},
            experiment_stopper=lambda: sim.remediate("restart_based"),
            all_service_metrics_provider=all_service_metrics_provider,
            scenario_category=scenario.fault_category,
            scenario_parameters=scenario.parameters,
            experiment_planner_override=experiment_planner,
            recovery_override=recovery,
            progress_callback=self.progress_callback,
            execution_mode=self.mode,
        )

        init_state = GraphState(
            scenario_id=scenario.scenario_id,
            experiment_id=self._active_experiment_id or scenario.scenario_id,
            run_id=self._active_run_id,
            target_service=scenario.target_service,
            max_cycles=SAFETY.max_cycles_per_scenario,
        )
        start = time.monotonic()
        result = graph.invoke(init_state, config={"recursion_limit": 200})
        wall_seconds = time.monotonic() - start

        plain_log = _to_plain(result.get("experiment_log", []))
        resource_created = any(
            entry.get("phase") == "fault_injector" and entry.get("detail", {}).get("resource_created") is True
            for entry in plain_log if isinstance(entry, dict)
        )
        activation_verified = any(
            entry.get("phase") == "fault_injector" and entry.get("detail", {}).get("activation_verified") is True
            for entry in plain_log if isinstance(entry, dict)
        )
        injected = activation_verified
        vulnerability_detected = _observed_fault_anomaly(result, injected)
        recovered = bool(
            injected
            and vulnerability_detected
            and (result["health_status"] == HealthStatus.STEADY or result.get("recovered", False))
        )
        ttr = self._compute_ttr_from_log(result["experiment_log"], use_timestamps=False) if recovered else None
        notes = f"simulated wall-clock {wall_seconds:.2f}s"
        execution_error = None
        if injected and not vulnerability_detected:
            notes = "Inconclusive: fault injection attempted but intended failure was not observed in service telemetry"
            execution_error = "Failure not observed in telemetry (inconclusive run)"

        return RunResult(
            scenario_id=scenario.scenario_id, arm="proposed", fault_category=scenario.fault_category.value,
            ttr_seconds=ttr, recovered=bool(recovered),
            vulnerability_detected=vulnerability_detected, is_simulated=True,
            cycles_used=result["cycle_count"], notes=notes,
            wall_clock_seconds=round(wall_seconds, 2), repetition=repetition,
            trace_data=_trace_state(result, execution_mode=self.mode, namespace=scenario.namespace),
            execution_error=execution_error,
            run_id=self._active_run_id,
            fault_resource_created=resource_created,
            fault_activation_verified=activation_verified,
        )

    def _run_proposed_live(self, scenario: ScenarioDefinition, repetition: int = 1) -> RunResult:
        """Runs the REAL multi-agent framework against your cluster.
        Requires: kubeconfig context reachable, Chaos Mesh installed, a
        Prometheus instance reachable at PROMETHEUS_URL, and ANTHROPIC_API_KEY
        set in the environment."""
        from src.onboarding.dynamic_topology import get_effective_dependency_graph
        effective_graph = get_effective_dependency_graph()
        from kubernetes import client as k8s_client
        from src.tools import kubernetes_tools, prometheus_tools, chaos_mesh_tools

        core_v1, apps_v1 = kubernetes_tools.load_kube_clients()
        custom_api = k8s_client.CustomObjectsApi()
        prom = prometheus_tools.get_prometheus_client()
        # Clear only expired Chaos Mesh objects created by this simulator
        # before sampling baseline telemetry or injecting another fault.
        stale_experiments = chaos_mesh_tools.cleanup_expired_experiments(
            custom_api, namespace=self.namespace
        )
        if stale_experiments:
            logger.warning(
                "Removed %d expired simulator Chaos Mesh object(s): %s",
                len(stale_experiments), ", ".join(stale_experiments),
            )
        # Live fault injection must never proceed without a reachable telemetry source.
        prom_probe = prom.custom_query(query="up")
        if not prom_probe:
            raise RuntimeError(f"Prometheus at {PROMETHEUS.url} returned no 'up' series; live run cancelled before injection")
        safe_target = scenario.target_service.replace('\\', '\\\\').replace('"', '\\"')
        telemetry_probe = any(
            prom.custom_query(query=query)
            for query in (
                f'count(istio_requests_total{{destination_service_name="{safe_target}"}})',
                f'count(http_requests_total{{service="{safe_target}"}})',
                f'count(istio_tcp_connections_opened_total{{destination_service_name="{safe_target}"}})',
                f'count(container_cpu_usage_seconds_total{{namespace="{self.namespace}",pod=~"{safe_target}.*"}})',
            )
        )
        if not telemetry_probe:
            raise RuntimeError(
                f"Prometheus at {PROMETHEUS.url} has no Istio, TCP, or container metrics for {safe_target}; "
                "live run cancelled before injection because recovery cannot be verified"
            )

        adversary = AdversaryAgent(client=build_reasoning_client())
        remediation = RemediationAgent(client=build_reasoning_client())
        sentinel = SentinelAgent(monitor_client=build_monitor_client(),
                                  auto_approve_callback=lambda f: self.auto_approve)

        def metrics_provider():
            return prometheus_tools.collect_metrics_snapshot(
                prom, scenario.target_service, self.namespace, window="1m"
            )

        active_fault = {"object": None, "deployment_template": None, "service": None}
        fault_cleanup = _unverified_fault_cleanup()

        def fault_injector(fault: FaultReport):
            active_fault["service"] = fault.target_service
            if fault.fault_category.value == "configuration_drift":
                deployment = apps_v1.read_namespaced_deployment(fault.target_service, self.namespace)
                active_fault["deployment_template"] = k8s_client.ApiClient().sanitize_for_serialization(
                    deployment.spec.template
                )
            created = chaos_mesh_tools.inject_fault(
                custom_api, fault.fault_category, {"app": fault.target_service},
                namespace=self.namespace, apps_v1=apps_v1,
                run_id=self._active_run_id or scenario.scenario_id,
                **fault.parameters,
            )
            if fault.fault_category.value == "configuration_drift" and not created.get("drift_injected"):
                raise RuntimeError("Configuration drift injection did not modify the Deployment")
            if fault.fault_category.value == "configuration_drift":
                active_fault["object"] = created
                created["activation_verified"] = True
                created["activation_evidence"] = "Deployment mutation helper confirmed the drift patch."
            else:
                expected_kind = {
                    "pod_termination": "PodChaos",
                    "network_latency": "NetworkChaos",
                    "packet_loss": "NetworkChaos",
                    "resource_exhaustion": "StressChaos",
                }.get(fault.fault_category.value, fault.parameters.get("chaos_type"))
                if not created.get("kind") and expected_kind:
                    created["kind"] = expected_kind
                active_fault["object"] = created
                kind_to_plural = {
                    "PodChaos": "podchaos", "NetworkChaos": "networkchaos", "StressChaos": "stresschaos",
                    "HTTPChaos": "httpchaos", "DNSChaos": "dnschaos", "IOChaos": "iochaos", "TimeChaos": "timechaos",
                }
                metadata = created.get("metadata") or {}
                plural = kind_to_plural.get(created.get("kind"))
                if not metadata.get("name") or not plural:
                    raise RuntimeError("Chaos Mesh API returned an incomplete resource receipt; activation cannot be verified.")
                activation = chaos_mesh_tools.wait_for_experiment_activation(
                    custom_api, plural, metadata["name"], self.namespace
                )
                created["activation_verified"] = True
                created["activation_evidence"] = {
                    "phase": activation.get("phase"),
                    "selected": activation.get("selected"),
                    "all_injected": activation.get("all_injected"),
                }
                created["resource_created"] = True
                active_fault["object"] = created
                if self.observation_window_seconds > 0:
                    if self.progress_callback:
                        try:
                            self.progress_callback({
                                "type": "agent_progress", "phase": 3,
                                "agent": "Experiment Planner Agent", "status": "RUNNING",
                                "cycle": 1,
                                "message": f"Fault activation is verified; observing for {self.observation_window_seconds:.0f}s so Prometheus can capture post-injection samples.",
                                "events": ["The fault remains active during this window; recovery starts after the telemetry sample is collected."],
                            })
                        except Exception:
                            logger.debug("Could not publish fault observation window progress", exc_info=True)
                    until = time.monotonic() + self.observation_window_seconds
                    while time.monotonic() < until:
                        if self.cancel_event and self.cancel_event.is_set():
                            raise RuntimeError("Scenario execution cancelled during post-injection observation window")
                        time.sleep(min(0.5, max(0.0, until - time.monotonic())))
            return created

        def stop_fault():
            created = active_fault.get("object") or {}
            metadata = created.get("metadata") or {}
            kind = created.get("kind")
            plural_by_kind = {
                "PodChaos": "podchaos", "NetworkChaos": "networkchaos", "StressChaos": "stresschaos",
                "HTTPChaos": "httpchaos", "DNSChaos": "dnschaos", "IOChaos": "iochaos", "TimeChaos": "timechaos",
            }
            original_template = active_fault.get("deployment_template")
            service = active_fault.get("service")
            labels = metadata.get("labels") or {}
            expected_run_id = self._active_run_id or scenario.scenario_id
            needs_cleanup = bool((metadata.get("name") and kind in plural_by_kind) or (original_template and service))
            if not needs_cleanup:
                result = _unverified_fault_cleanup("No owned fault resource was available to verify as removed.")
                fault_cleanup.update(result)
                return result
            fault_cleanup["attempted"] = True
            try:
                if metadata.get("name") and kind in plural_by_kind:
                    if (
                        labels.get("app.kubernetes.io/managed-by") != "devops-recovery-simulator"
                        or labels.get("chaos.devops.io/run-id") != expected_run_id
                    ):
                        raise RuntimeError(
                            f"Refusing to remove {kind}/{metadata['name']}: resource ownership labels "
                            f"do not match run_id '{expected_run_id}'."
                        )
                    deletion_requested = chaos_mesh_tools.delete_experiment(
                        custom_api, plural_by_kind[kind], metadata["name"], self.namespace
                    )
                    if deletion_requested:
                        removed = chaos_mesh_tools.wait_for_experiment_removal(
                            custom_api, plural_by_kind[kind], metadata["name"], self.namespace
                        )
                        if not removed:
                            raise TimeoutError(f"Chaos Mesh resource {kind}/{metadata['name']} remained after deletion request")
                        cleanup_method = "explicit_deletion"
                        resource_removed = True
                    else:
                        # Resource was 404 when delete was attempted: it expired naturally or was absent
                        cleanup_method = "expired_naturally_or_pre_deleted"
                        resource_removed = True
                        deletion_requested = True

                if original_template and service:
                    apps_v1.patch_namespaced_deployment(
                        name=service,
                        namespace=self.namespace,
                        body={"spec": {"template": original_template}},
                    )
                    restored = apps_v1.read_namespaced_deployment(service, self.namespace)
                    restored_template = k8s_client.ApiClient().sanitize_for_serialization(
                        restored.spec.template
                    )
                    if restored_template != original_template:
                        raise RuntimeError(
                            f"Configuration drift cleanup for {service} was not verified against the saved template."
                        )
                    cleanup_method = "deployment_template_restored"
                    resource_removed = True

                is_verified = (deletion_requested if (metadata.get("name") and kind in plural_by_kind) else True)
                fault_cleanup.update(
                    verified=is_verified,
                    cleanup_method=cleanup_method,
                    resource_removed=resource_removed,
                    error=None if is_verified else "Fault resource returned 404 on deletion; cannot confirm explicit platform removal.",
                )
                return {
                    "attempted": True,
                    "verified": is_verified,
                    "cleanup_method": cleanup_method,
                    "resource_removed": resource_removed,
                }
            except Exception as exc:
                fault_cleanup.update(verified=False, error=str(exc))
                raise

        graph = self._build_5_agent_graph(
            dependency_graph=effective_graph,
            namespace=self.namespace,
            metrics_provider=metrics_provider,
            fault_injector=fault_injector,
            label_resolver=lambda s: {"app": s},
            core_v1=core_v1,
            apps_v1=apps_v1,
            experiment_stopper=stop_fault,
            all_service_metrics_provider=lambda: prometheus_tools.collect_all_services_snapshot(
                prom, list(effective_graph), self.namespace, window="1m"
            ),
            scenario_category=scenario.fault_category,
            scenario_parameters=scenario.parameters,
            cancel_check=lambda: bool(self.cancel_event and self.cancel_event.is_set()),
            progress_callback=self.progress_callback,
            execution_mode=self.mode,
        )
        init_state = GraphState(
            scenario_id=scenario.scenario_id,
            experiment_id=self._active_experiment_id or scenario.scenario_id,
            run_id=self._active_run_id,
            target_service=scenario.target_service,
            max_cycles=SAFETY.max_cycles_per_scenario,
        )

        wall_start = time.monotonic()
        try:
            result = graph.invoke(init_state, config={"recursion_limit": 200})
        finally:
            try:
                stop_fault()
            except Exception as exc:
                fault_cleanup.update(verified=False, error=str(exc))
                logger.exception("Failed to clean up the active fault experiment")
        wall_seconds = time.monotonic() - wall_start

        cycles = result.get("cycle_count", len(result.get("experiment_log", [])))
        plain_log = _to_plain(result.get("experiment_log", []))
        resource_created = any(
            entry.get("phase") == "fault_injector" and entry.get("detail", {}).get("resource_created") is True
            for entry in plain_log if isinstance(entry, dict)
        )
        activation_verified = any(
            entry.get("phase") == "fault_injector" and entry.get("detail", {}).get("activation_verified") is True
            for entry in plain_log if isinstance(entry, dict)
        )
        injected = activation_verified
        validation = _to_plain(result.get("validation_result", {}))
        health_status = result.get("health_status")
        health_status = getattr(health_status, "value", health_status)
        vulnerability_detected = _observed_fault_anomaly(result, injected)

        # An unchanged baseline or unconfirmed fault is NOT an incident recovery.
        # Only report success and TTR when:
        # 1. Fault injection was executed
        # 2. Failure was actually observed in telemetry (vulnerability_detected is True)
        # 3. Post-remediation validation passed with the graph returning to steady state.
        recovered = bool(
            injected
            and vulnerability_detected
            and isinstance(validation, dict)
            and validation.get("verification_passed")
            and str(health_status).lower() == HealthStatus.STEADY.value
            and fault_cleanup["verified"]
        )
        ttr = self._compute_ttr_from_log(plain_log) if (injected and recovered) else None
        if ttr is None and recovered:
            # Fall back to measured wall-clock elapsed time for a verified live run.
            ttr = round(wall_seconds, 2)

        notes = ""
        execution_error = None
        if not injected:
            notes = "Injection not authorized or not attempted"
        elif not vulnerability_detected:
            notes = "Inconclusive: fault injection attempted but intended failure was not observed in service telemetry"
            execution_error = "Failure not observed in telemetry (inconclusive run)"

        return RunResult(
            scenario_id=scenario.scenario_id, arm="proposed", fault_category=scenario.fault_category.value,
            ttr_seconds=ttr, recovered=bool(recovered),
            vulnerability_detected=vulnerability_detected, is_simulated=False,
            cycles_used=cycles, api_cost_usd=None, notes=notes,
            wall_clock_seconds=round(wall_seconds, 2), repetition=repetition,
            trace_data={
                **_trace_state(result, execution_mode=self.mode, namespace=self.namespace),
                "fault_cleanup": fault_cleanup,
            },
            execution_error=execution_error,
            run_id=self._active_run_id,
            fault_resource_created=resource_created,
            fault_activation_verified=activation_verified,
        )

    # -- rule-based baseline ----------------------------------------------- #

    def run_rule_based_baseline(self, scenario: ScenarioDefinition, repetition: int = 1) -> RunResult:
        """Rule-based tool comparison arm.

        Live mode: Injects real fault via Chaos Mesh, waits a fixed detection
        delay, applies a static scripted remediation (pod restart), then polls
        Prometheus until recovery — producing REAL timed results.

        Cannot resolve configuration_drift (matches paper Table IV: 'N/A
        (unsupported)')."""
        if self.mode == "live":
            return self._run_rule_based_live(scenario, repetition)
        return self._run_rule_based_simulated(scenario, repetition)

    def _run_rule_based_live(self, scenario: ScenarioDefinition, repetition: int = 1) -> RunResult:
        """Real timed rule-based workflow using Chaos Mesh + scripted remediation."""
        from kubernetes import client as k8s_client
        from src.tools import kubernetes_tools, prometheus_tools, chaos_mesh_tools

        # Configuration drift is unsupported by rule-based tools
        if scenario.fault_category.value == "configuration_drift":
            return RunResult(
                scenario.scenario_id, "rule_based", scenario.fault_category.value,
                ttr_seconds=None, recovered=False, vulnerability_detected=False,
                is_simulated=False, notes="unsupported by rule-based tool",
                repetition=repetition,
            )

        core_v1, apps_v1 = kubernetes_tools.load_kube_clients()
        custom_api = k8s_client.CustomObjectsApi()
        prom = prometheus_tools.get_prometheus_client()

        wall_start = time.monotonic()

        # Step 1: Inject fault via Chaos Mesh (same as proposed arm)
        try:
            target_labels = {"app": scenario.target_service}
            chaos_mesh_tools.inject_fault(
                custom_api, scenario.fault_category, target_labels,
                namespace=self.namespace, **scenario.parameters,
            )
            logger.info("[rule_based] Fault injected: %s on %s",
                        scenario.fault_category.value, scenario.target_service)
        except Exception as e:
            logger.error("[rule_based] Fault injection failed: %s", e)
            return RunResult(
                scenario.scenario_id, "rule_based", scenario.fault_category.value,
                ttr_seconds=None, recovered=False, vulnerability_detected=False,
                is_simulated=False, notes=f"injection failed: {e}",
                repetition=repetition,
            )

        # Step 2: Simulate fixed detection delay (rule-based tools don't have
        # intelligent monitoring -- they rely on alerts/thresholds with latency)
        detection_delay = 5.0  # seconds
        time.sleep(detection_delay)

        # Step 3: Apply scripted static remediation (always: pod restart)
        try:
            pods = kubernetes_tools.list_pods(
                core_v1, namespace=self.namespace,
                label_selector=f"app={scenario.target_service}",
            )
            for pod in pods:
                kubernetes_tools.delete_pod(core_v1, pod["name"], namespace=self.namespace)
            logger.info("[rule_based] Scripted remediation: restarted %d pods", len(pods))
        except Exception as e:
            logger.warning("[rule_based] Remediation failed: %s", e)

        # Step 4: Poll Prometheus until recovery or timeout
        recovery_time = _poll_until_healthy(
            prom, scenario.target_service, self.namespace,
            timeout_seconds=300.0, poll_interval=3.0,
        )

        wall_seconds = time.monotonic() - wall_start

        if recovery_time is not None:
            return RunResult(
                scenario.scenario_id, "rule_based", scenario.fault_category.value,
                ttr_seconds=round(wall_seconds, 2), recovered=True,
                vulnerability_detected=False, is_simulated=False,
                wall_clock_seconds=round(wall_seconds, 2),
                notes="live rule-based: inject + fixed delay + pod restart + poll",
                repetition=repetition,
            )
        else:
            return RunResult(
                scenario.scenario_id, "rule_based", scenario.fault_category.value,
                ttr_seconds=None, recovered=False, vulnerability_detected=False,
                is_simulated=False, wall_clock_seconds=round(wall_seconds, 2),
                notes="live rule-based: recovery timed out (600s)",
                repetition=repetition,
            )

    def _run_rule_based_simulated(self, scenario: ScenarioDefinition, repetition: int = 1) -> RunResult:
        """Simulated rule-based baseline reproducing qualitative pattern from Table IV."""
        if scenario.fault_category.value == "configuration_drift":
            return RunResult(scenario.scenario_id, "rule_based", scenario.fault_category.value,
                              ttr_seconds=None, recovered=False, vulnerability_detected=False,
                              is_simulated=True, notes="unsupported by rule-based tool (simulated)",
                              repetition=repetition)
        if scenario.fault_category.value == "emergent":
            return RunResult(scenario.scenario_id, "rule_based", scenario.fault_category.value,
                              ttr_seconds=None, recovered=False, vulnerability_detected=False,
                              is_simulated=True, notes="unsupported — rule-based tools cannot detect or remediate novel/unpredictable failures (simulated)",
                              repetition=repetition)
        base = {"pod_termination": 9.2, "network_latency": 28.4, "resource_exhaustion": 31.6,
                "packet_loss": 20.0}.get(scenario.fault_category.value, 25.0)
        jitter = random.Random(hash(scenario.scenario_id) % 1000 + repetition).uniform(-2, 2)
        return RunResult(scenario.scenario_id, "rule_based", scenario.fault_category.value,
                          ttr_seconds=max(1.0, base + jitter) * 60, recovered=True,
                          vulnerability_detected=False, is_simulated=True,
                          notes="illustrative only -- replace with real Chaos Mesh timing",
                          repetition=repetition)

    # -- manual baseline: load real researcher-collected data --------------- #

    def load_manual_baseline(self, csv_path: str) -> List[RunResult]:
        """Load YOUR hand-timed runbook results (per methodology Phase 2).
        Expected columns: scenario_id,fault_category,ttr_seconds,recovered,vulnerability_detected,notes
        """
        rows = []
        with open(csv_path, newline="") as f:
            for row in csv.DictReader(f):
                ttr_raw = row.get("ttr_seconds", "").strip()
                if not ttr_raw or ttr_raw.upper().startswith("TODO"):
                    logger.warning("Skipping row %s: ttr_seconds not filled in yet", row.get("scenario_id"))
                    continue
                rows.append(RunResult(
                    scenario_id=row["scenario_id"], arm="manual", fault_category=row["fault_category"],
                    ttr_seconds=float(ttr_raw) if ttr_raw else None,
                    recovered=row.get("recovered", "true").lower() == "true",
                    vulnerability_detected=row.get("vulnerability_detected", "true").lower() == "true",
                    is_simulated=False, notes=row.get("notes", "researcher-timed runbook"),
                ))
        self.results.extend(rows)
        return rows

    # -- orchestrating a full comparison ------------------------------------ #

    def run_full_comparison(self, scenarios: Optional[List[ScenarioDefinition]] = None,
                             include_rule_based: bool = True,
                             include_emergent: bool = True) -> List[RunResult]:
        if scenarios is None:
            scenarios = generate_scenarios(namespace=self.namespace)
            if include_emergent:
                from evaluation.scenarios import generate_emergent_scenarios
                scenarios = scenarios + generate_emergent_scenarios(namespace=self.namespace)

        total = len(scenarios) * self.repetitions * (2 if include_rule_based else 1)
        completed = 0

        for rep in range(1, self.repetitions + 1):
            for sc_idx, sc in enumerate(scenarios):
                if self.repetitions > 1:
                    print(f"\n--- Repetition {rep}/{self.repetitions}, "
                          f"Scenario {sc_idx+1}/{len(scenarios)}: {sc.scenario_id} ---")
                else:
                    print(f"\n--- Scenario {sc_idx+1}/{len(scenarios)}: {sc.scenario_id} ---")

                # Proposed framework arm
                result = self.run_proposed_framework(sc, repetition=rep)
                self.results.append(result)
                completed += 1
                _print_progress(completed, total, result)
                self.export_csv()

                # Rule-based arm
                if include_rule_based:
                    rb_result = self.run_rule_based_baseline(sc, repetition=rep)
                    self.results.append(rb_result)
                    completed += 1
                    _print_progress(completed, total, rb_result)
                    self.export_csv()

                # Inter-scenario cooldown for live mode
                if self.mode == "live" and self.cooldown_seconds > 0 and sc_idx < len(scenarios) - 1:
                    self._verify_cluster_health()
                    print(f"  Cooldown: {self.cooldown_seconds}s...", flush=True)
                    time.sleep(self.cooldown_seconds)

        return self.results

    def _verify_cluster_health(self) -> None:
        """Confirm cluster is healthy before next scenario (live mode only)."""
        if self.mode != "live":
            return
        try:
            from src.tools import kubernetes_tools
            core_v1, _ = kubernetes_tools.load_kube_clients()
            health = kubernetes_tools.get_pod_health(core_v1, namespace=self.namespace)
            unhealthy = health.get("unhealthy_pods", [])
            if unhealthy:
                logger.warning("Pre-scenario health check: %d unhealthy pods: %s",
                               len(unhealthy), unhealthy)
                print(f"  ⚠️  Waiting for unhealthy pods to recover: {unhealthy}")
                time.sleep(30)
        except Exception as e:
            logger.warning("Pre-scenario health check failed: %s", e)

    # -- helpers -------------------------------------------------------------#

    @staticmethod
    def _compute_ttr_from_log(log_entries, interval_seconds: Optional[float] = None,
                              use_timestamps: bool = True) -> Optional[float]:
        """
        TTR = (cycle_of_recovery - cycle_of_fault_injection) * monitoring_interval.

        We deliberately use cycle deltas rather than raw wall-clock timestamp
        deltas: in live mode, Sentinel's real monitoring loop polls Prometheus
        every `interval_seconds`, so cycle-delta * interval IS the real elapsed
        time. In simulated mode there is no real sleep between cycles (the
        graph runs as fast as Python allows), so raw wall-clock timestamps
        would understate TTR to ~0s regardless of how many recovery cycles
        were actually needed. Cycle-based TTR gives a meaningful, comparable
        number in both modes.
        """
        interval_seconds = interval_seconds if interval_seconds is not None else PROMETHEUS.scrape_interval_seconds
        # The 5-agent graph records injection and post-recovery validation timestamps.
        # Use those measured timestamps instead of inventing a poll interval for a
        # graph that does not sleep between phases.
        injected_at = None
        if use_timestamps:
            for entry in log_entries:
                phase = entry.phase if hasattr(entry, "phase") else (entry.get("phase", "") if isinstance(entry, dict) else "")
                timestamp = entry.timestamp if hasattr(entry, "timestamp") else (entry.get("timestamp") if isinstance(entry, dict) else None)
                detail = entry.detail if hasattr(entry, "detail") else (entry.get("detail", {}) if isinstance(entry, dict) else {})
                if phase in ("fault_injector", "adversary_inject", "fault_injection") and injected_at is None and timestamp:
                    injected_at = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
                if phase == "validation" and injected_at is not None and detail.get("verification_passed") and timestamp:
                    validated_at = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
                    return max(0.0, round((validated_at - injected_at).total_seconds(), 2))
        inject_cycle, recovered_cycle = None, None
        for entry in log_entries:
            cycle = entry.cycle if hasattr(entry, "cycle") else (entry.get("cycle", 0) if isinstance(entry, dict) else 0)
            phase = entry.phase if hasattr(entry, "phase") else (entry.get("phase", "") if isinstance(entry, dict) else "")
            if phase in ("adversary_inject", "fault_injection", "fault_injector") and inject_cycle is None:
                inject_cycle = cycle
            if phase in ("confirm_recovered", "remediation_success", "recovering") and inject_cycle is not None and recovered_cycle is None:
                recovered_cycle = cycle
            if phase == "validation" and inject_cycle is not None and recovered_cycle is None:
                detail = entry.detail if hasattr(entry, "detail") else (entry.get("detail", {}) if isinstance(entry, dict) else {})
                if detail.get("verification_passed"):
                    recovered_cycle = cycle
            if phase == "sentinel_monitor" and inject_cycle is not None and cycle > inject_cycle:
                health = getattr(entry, "health_status", entry.get("health_status") if isinstance(entry, dict) else "")
                if health in ("steady", "recovering") and recovered_cycle is None:
                    recovered_cycle = cycle
        if inject_cycle is not None and recovered_cycle is not None:
            return max(interval_seconds, (recovered_cycle - inject_cycle) * interval_seconds)
        return None

    def export_csv(self, filename: str = "results.csv") -> str:
        path = self.results_dir / filename
        self._maybe_warn_simulated()
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(asdict(self.results[0]).keys()) if self.results else [])
            writer.writeheader()
            for r in self.results:
                writer.writerow(asdict(r))
        return str(path)

    def export_json(self, filename: str = "results.json") -> str:
        path = self.results_dir / filename
        self._maybe_warn_simulated()
        with open(path, "w") as f:
            json.dump([asdict(r) for r in self.results], f, indent=2)
        return str(path)

    def _maybe_warn_simulated(self):
        if any(r.is_simulated for r in self.results):
            print(
                "\n*** WARNING: results include SIMULATED rows (harness self-test mode). "
                "Do NOT report these as thesis experimental data -- rerun with mode='live' "
                "against your minikube cluster, and load real manual-baseline timings via "
                "load_manual_baseline(). ***\n"
            )


def _print_progress(completed: int, total: int, result: RunResult) -> None:
    """Print a compact progress line for the current scenario run."""
    status = "✅ recovered" if result.recovered else "❌ not recovered"
    ttr_str = f"TTR={result.ttr_seconds:.0f}s" if result.ttr_seconds else "TTR=N/A"
    sim_tag = " [SIM]" if result.is_simulated else ""
    print(f"  [{completed}/{total}] {result.arm}: {result.fault_category} | {status} | {ttr_str}{sim_tag}")


def _rc(value: str):
    from src.state.schemas import RemediationCategory
    return RemediationCategory(value)
