"""
LangGraph orchestration for the Attack-Monitor-Heal cycle (paper Section IV.A,
Fig. 1 / Fig. 2).

Extended graph (with anomaly discovery for unpredictable failures):

    START -> sentinel_monitor --(steady)--> anomaly_discovery
                  ^   |    ..(degraded/critical)--> remediation ---------+
                  |   ..(recovering)--> confirm_recovered ----------------+
                  |                                                       |
                  +---------------------------(loop back)-----------------+
                  |
                  +--(max_cycles reached)--> END

    anomaly_discovery --(novel anomaly found)--> dynamic_remediation --> sentinel_monitor
    anomaly_discovery --(no anomaly)--> adversary_propose --> sentinel_authorize
    anomaly_discovery --(explore novelty)--> adversary_explore --> sentinel_authorize

    sentinel_authorize --(approved)--> adversary_inject --> sentinel_monitor
    sentinel_authorize --(denied / pending_human_review)--> sentinel_monitor

The original Sentinel graph uses `max_cycles` at `sentinel_monitor`. The
five-agent graph below has a separate recovery/validation retry path that does
not pass through that node, so it also enforces a bounded recovery-attempt
limit. Both guards are needed to guarantee termination on their own paths.
"""
from __future__ import annotations
import logging
import time
from typing import Any, Callable, Dict, List, Optional

from langgraph.graph import StateGraph, END, START

from src.agents.adversary import AdversaryAgent
from src.agents.remediation import RemediationAgent
from src.agents.sentinel import SentinelAgent
from src.config import ANOMALY_DISCOVERY
from src.safety.guardrails import (
    enforce_fault_whitelist,
    enforce_remediation_whitelist,
    ManifestValidator,
)
from src.state.schemas import (
    GraphState, HealthStatus, MetricsSnapshot, AuthorizationDecision, FaultReport,
    AnomalyReport, HealingConfirmation, RemediationCategory,
)

logger = logging.getLogger(__name__)

# A failed validation may trigger one bounded retry. More attempts would repeat
# the same disruptive action without evidence that it is improving service health.
MAX_RECOVERY_ATTEMPTS = 2

MetricsProvider = Callable[[], MetricsSnapshot]
AllServiceMetricsProvider = Callable[[], Dict[str, MetricsSnapshot]]
FaultInjector = Callable[[FaultReport], None]
ExperimentStopper = Callable[[], None]
LabelResolver = Callable[[str], Dict[str, str]]


def build_chaos_graph(
    adversary: AdversaryAgent,
    remediation: RemediationAgent,
    sentinel: SentinelAgent,
    dependency_graph: Dict[str, List[str]],
    namespace: str,
    metrics_provider: MetricsProvider,
    fault_injector: FaultInjector,
    label_resolver: LabelResolver,
    core_v1=None,
    apps_v1=None,
    experiment_stopper: Optional[ExperimentStopper] = None,
    all_service_metrics_provider: Optional[AllServiceMetricsProvider] = None,
):
    """Factory that closes over all injected dependencies (agents + I/O
    callables) and returns a compiled LangGraph. Injecting metrics_provider /
    fault_injector / experiment_stopper as plain callables (rather than
    hardcoding Prometheus/Chaos Mesh calls into the nodes) is what lets the
    evaluation harness swap in simulated baselines without touching this
    module.

    The optional `all_service_metrics_provider` enables LLM-driven anomaly
    discovery across all services. If not provided, anomaly discovery is
    skipped and the graph behaves identically to the original 5-type version.
    """

    # ------------------------------------------------------------------ #
    # Nodes
    # ------------------------------------------------------------------ #

    def sentinel_monitor(state: GraphState):
        cycle_count = state.cycle_count + 1
        metrics = metrics_provider()
        # Reconstruct a lightweight sentinel view so FSM state carries across
        # invocations (LangGraph state itself is the source of truth; we
        # re-sync the agent's internal FSM pointer each call).
        sentinel.current_status = state.health_status
        new_status = sentinel.observe(metrics)

        log_entry = state.experiment_log + [
            _log(cycle_count, "sentinel_monitor", health_status=new_status.value,
                 health_score=metrics.health_score())
        ]
        return {
            "cycle_count": cycle_count,
            "target_service": state.target_service,
            "current_metrics": metrics,
            "health_status": new_status,
            "experiment_log": log_entry,
        }

    def confirm_recovered(state: GraphState):
        sentinel.current_status = state.health_status
        sentinel.confirm_recovered()
        log_entry = state.experiment_log + [
            _log(state.cycle_count, "confirm_recovered", new_status=sentinel.current_status.value)
        ]
        return {"health_status": sentinel.current_status, "experiment_log": log_entry, "recovered": True}

    def adversary_propose(state: GraphState):
        fault = adversary.propose_fault(dependency_graph, state.fault_reports, namespace)
        log_entry = state.experiment_log + [
            _log(state.cycle_count, "adversary_propose",
                 fault_category=fault.fault_category.value, target=fault.target_service)
        ]
        return {"fault_reports": state.fault_reports + [fault], "experiment_log": log_entry}

    def sentinel_authorize(state: GraphState):
        fault = state.fault_reports[-1]
        enforce_fault_whitelist(fault.fault_category.value)
        auth = sentinel.authorize_experiment(fault, state.blast_radius_budget_remaining)
        budget = state.blast_radius_budget_remaining
        if auth.decision == AuthorizationDecision.APPROVED:
            budget = sentinel.consume_budget(budget, fault)
        log_entry = state.experiment_log + [
            _log(state.cycle_count, "sentinel_authorize", decision=auth.decision.value, reason=auth.reason)
        ]
        return {
            "experiment_authorizations": state.experiment_authorizations + [auth],
            "blast_radius_budget_remaining": budget,
            "experiment_log": log_entry,
        }

    def adversary_inject(state: GraphState):
        fault = state.fault_reports[-1]
        fault_injector(fault)
        log_entry = state.experiment_log + [
            _log(state.cycle_count, "adversary_inject", fault_id=fault.message_id)
        ]
        return {"experiment_log": log_entry}

    def remediation_node(state: GraphState):
        fault = state.fault_reports[-1] if state.fault_reports else None
        affected = ([fault.target_service] + fault.predicted_propagation) if fault else []
        diag = sentinel.build_diagnostic_request(
            state.current_metrics, affected_services=affected,
            related_fault_message_id=fault.message_id if fault else None,
        )
        proposal = remediation.diagnose_and_propose(diag)
        remediation_category = getattr(proposal.get("remediation_category"), "value", proposal.get("remediation_category"))
        if remediation_category is not None:
            enforce_remediation_whitelist(str(remediation_category))
        action_command = str(proposal.get("action_command", ""))
        if action_command:
            validator = ManifestValidator()
            is_valid, reason = validator.validate_command(action_command)
            if not is_valid:
                confirmation = HealingConfirmation(
                    message_id=f"heal-blocked-{state.cycle_count}",
                    related_diagnostic_request_id=diag.message_id,
                    remediation_category=RemediationCategory(str(remediation_category)) if remediation_category else RemediationCategory.RESTART_BASED,
                    action_taken="BLOCKED",
                    dry_run_validated=False,
                    success=False,
                    root_cause_summary=proposal.get("root_cause_summary", ""),
                    reasoning_trace=proposal.get("reasoning_trace", ""),
                    secondary_effects_observed=[reason],
                )
                log_entry = state.experiment_log + [
                    _log(state.cycle_count, "remediation",
                         category=getattr(confirmation.remediation_category, "value", confirmation.remediation_category),
                         success=False, blocked_reason=reason)
                ]
                return {
                    "diagnostic_requests": state.diagnostic_requests + [diag],
                    "healing_confirmations": state.healing_confirmations + [confirmation],
                    "experiment_log": log_entry,
                }
        confirmation = remediation.execute(core_v1, apps_v1, diag, proposal, namespace)
        log_entry = state.experiment_log + [
            _log(state.cycle_count, "remediation",
                 category=confirmation.remediation_category.value, success=confirmation.success)
        ]
        return {
            "diagnostic_requests": state.diagnostic_requests + [diag],
            "healing_confirmations": state.healing_confirmations + [confirmation],
            "experiment_log": log_entry,
        }

    def rollback_node(state: GraphState):
        if experiment_stopper is not None:
            experiment_stopper()
        log_entry = state.experiment_log + [
            _log(state.cycle_count, "forced_rollback", human_notified=True)
        ]
        return {"experiment_log": log_entry}

    # ------------------------------------------------------------------ #
    # NEW: Anomaly discovery + exploratory + dynamic remediation nodes
    # ------------------------------------------------------------------ #

    def anomaly_discovery_node(state: GraphState):
        """LLM-driven anomaly discovery: analyze all-service metrics to detect
        unpredictable failure patterns the FSM thresholds would miss."""
        if (not ANOMALY_DISCOVERY.enabled
                or sentinel.anomaly_detector is None
                or all_service_metrics_provider is None):
            # Discovery not configured — behave like original graph
            return {"experiment_log": state.experiment_log}

        # Only run discovery every N cycles to reduce LLM cost
        if state.cycle_count % ANOMALY_DISCOVERY.discovery_interval_cycles != 0:
            return {"experiment_log": state.experiment_log}

        try:
            all_metrics = all_service_metrics_provider()
            anomalies = sentinel.discover_anomalies(
                all_service_metrics=all_metrics,
                dependency_graph=dependency_graph,
                previous_anomalies=state.anomaly_reports,
            )
        except Exception as e:
            logger.warning("Anomaly discovery failed (non-fatal): %s", e)
            anomalies = []

        if not anomalies:
            log_entry = state.experiment_log + [
                _log(state.cycle_count, "anomaly_discovery", found=0)
            ]
            return {"experiment_log": log_entry}

        log_entry = state.experiment_log + [
            _log(state.cycle_count, "anomaly_discovery",
                 found=len(anomalies),
                 types=[a.anomaly_type for a in anomalies],
                 novel_count=sum(1 for a in anomalies if a.is_novel))
        ]
        return {
            "anomaly_reports": state.anomaly_reports + anomalies,
            "experiment_log": log_entry,
        }

    def adversary_explore_node(state: GraphState):
        """Propose an exploratory fault injection based on detected anomalies,
        testing for unpredictable failure modes beyond the 5 standard categories."""
        fault = adversary.propose_exploratory_fault(
            dependency_graph=dependency_graph,
            experiment_history=state.fault_reports,
            anomaly_reports=state.anomaly_reports,
            namespace=namespace,
        )
        log_entry = state.experiment_log + [
            _log(state.cycle_count, "adversary_explore",
                 fault_category=fault.fault_category.value,
                 chaos_type=fault.parameters.get("chaos_type", "unknown"),
                 target=fault.target_service)
        ]
        return {"fault_reports": state.fault_reports + [fault], "experiment_log": log_entry}

    def dynamic_remediation_node(state: GraphState):
        """LLM-generated open-ended remediation for novel anomalies that don't
        match the standard 3 remediation categories."""
        latest_anomaly = state.anomaly_reports[-1] if state.anomaly_reports else None
        if latest_anomaly is None:
            return {"experiment_log": state.experiment_log}

        diag = sentinel.build_diagnostic_from_anomaly(latest_anomaly, state.current_metrics)

        anomaly_desc = f"{latest_anomaly.anomaly_type}: {latest_anomaly.description}"
        proposal = remediation.diagnose_novel_anomaly(diag, anomaly_description=anomaly_desc)
        action_command = str(proposal.get("action_command", ""))
        if action_command:
            validator = ManifestValidator()
            is_valid, reason = validator.validate_command(action_command)
            if not is_valid:
                confirmation = HealingConfirmation(
                    message_id=f"heal-blocked-{state.cycle_count}",
                    related_diagnostic_request_id=diag.message_id,
                    remediation_category=RemediationCategory.DYNAMIC,
                    action_taken="BLOCKED",
                    dry_run_validated=False,
                    success=False,
                    root_cause_summary=proposal.get("root_cause_summary", ""),
                    reasoning_trace=proposal.get("reasoning_trace", ""),
                    secondary_effects_observed=[reason],
                )
                log_entry = state.experiment_log + [
                    _log(state.cycle_count, "dynamic_remediation",
                         anomaly_type=latest_anomaly.anomaly_type,
                         category="blocked",
                         success=False,
                         blocked_reason=reason)
                ]
                return {
                    "diagnostic_requests": state.diagnostic_requests + [diag],
                    "healing_confirmations": state.healing_confirmations + [confirmation],
                    "experiment_log": log_entry,
                }

        confirmation = remediation.execute(core_v1, apps_v1, diag, proposal, namespace)

        log_entry = state.experiment_log + [
            _log(state.cycle_count, "dynamic_remediation",
                 anomaly_type=latest_anomaly.anomaly_type,
                 category=confirmation.remediation_category.value,
                 success=confirmation.success)
        ]
        return {
            "diagnostic_requests": state.diagnostic_requests + [diag],
            "healing_confirmations": state.healing_confirmations + [confirmation],
            "experiment_log": log_entry,
        }

    # ------------------------------------------------------------------ #
    # Routing
    # ------------------------------------------------------------------ #

    def route_after_monitor(state: GraphState) -> str:
        if state.cycle_count >= state.max_cycles:
            return "terminate"
        if sentinel.should_trigger_rollback(state.current_metrics):
            return "rollback"
        if state.health_status in (HealthStatus.DEGRADED, HealthStatus.CRITICAL):
            return "remediate"
        if state.health_status == HealthStatus.RECOVERING:
            return "confirm_recovered"
        return "discover"  # Go to anomaly discovery before standard propose


    def route_after_discovery(state: GraphState) -> str:
        """After anomaly discovery, decide next action."""
        # Check if novel anomalies were just discovered that need remediation
        if state.anomaly_reports:
            latest = state.anomaly_reports[-1]
            if latest.is_novel and latest.suggested_remediation:
                # Count exploratory faults already tried
                exploratory_count = sum(
                    1 for fr in state.fault_reports
                    if fr.fault_category.value == "emergent"
                )
                if exploratory_count < ANOMALY_DISCOVERY.max_exploratory_faults:
                    return "explore"
                return "dynamic_fix"

        # No novel anomalies — proceed with standard adversary proposal
        return "propose"

    def route_after_authorize(state: GraphState) -> str:
        decision = state.experiment_authorizations[-1].decision
        if decision == AuthorizationDecision.APPROVED:
            return "inject"
        return "skip"

    def terminate_node(state: GraphState):
        return {"terminated_reason": "max_cycles_reached", "scenario_end_time": _iso_now()}

    # ------------------------------------------------------------------ #
    # Graph assembly
    # ------------------------------------------------------------------ #

    graph = StateGraph(GraphState)
    graph.add_node("sentinel_monitor", sentinel_monitor)
    graph.add_node("confirm_recovered", confirm_recovered)
    graph.add_node("anomaly_discovery", anomaly_discovery_node)
    graph.add_node("adversary_propose", adversary_propose)
    graph.add_node("adversary_explore", adversary_explore_node)
    graph.add_node("sentinel_authorize", sentinel_authorize)
    graph.add_node("adversary_inject", adversary_inject)
    graph.add_node("remediation", remediation_node)
    graph.add_node("dynamic_remediation", dynamic_remediation_node)
    graph.add_node("rollback", rollback_node)
    graph.add_node("terminate", terminate_node)

    graph.add_edge(START, "sentinel_monitor")
    graph.add_conditional_edges("sentinel_monitor", route_after_monitor, {
        "discover": "anomaly_discovery",
        "remediate": "remediation",
        "rollback": "rollback",
        "confirm_recovered": "confirm_recovered",
        "terminate": "terminate",
    })

    graph.add_conditional_edges("anomaly_discovery", route_after_discovery, {
        "propose": "adversary_propose",
        "explore": "adversary_explore",
        "dynamic_fix": "dynamic_remediation",
    })

    graph.add_edge("confirm_recovered", "sentinel_monitor")
    graph.add_edge("adversary_propose", "sentinel_authorize")
    graph.add_edge("adversary_explore", "sentinel_authorize")
    graph.add_conditional_edges("sentinel_authorize", route_after_authorize, {
        "inject": "adversary_inject",
        "skip": "sentinel_monitor",
    })
    graph.add_edge("adversary_inject", "sentinel_monitor")
    graph.add_edge("remediation", "sentinel_monitor")
    graph.add_edge("dynamic_remediation", "sentinel_monitor")
    graph.add_edge("rollback", "sentinel_monitor")
    graph.add_edge("terminate", END)

    return graph.compile()


def _log(cycle: int, phase: str, **detail):
    from src.state.schemas import ExperimentLogEntry
    return ExperimentLogEntry(cycle=cycle, phase=phase, detail=detail)


def _iso_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def build_5agent_pipeline(
    system_intelligence_agent,
    incident_investigator_agent,
    experiment_planner_agent,
    recovery_agent,
    validation_agent,
    dependency_graph: Dict[str, List[str]],
    namespace: str,
    metrics_provider: MetricsProvider,
    fault_injector: FaultInjector,
    label_resolver: LabelResolver,
    core_v1=None,
    apps_v1=None,
    experiment_stopper: Optional[ExperimentStopper] = None,
    all_service_metrics_provider: Optional[AllServiceMetricsProvider] = None,
    scenario_category=None,
    scenario_parameters=None,
    cancel_check=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    execution_mode: str = "unknown",
    observation_window_seconds: float = 30.0,
):
    """Build the full 5-agent methodology graph so each agent is active in the
    orchestration chain instead of behaving like a thin compatibility shim.

    The graph executes the planned pipeline in order:
        System Intelligence -> Incident Investigation -> Experiment Planning -> Recovery -> Validation
    while still preserving the Sentinel safety controls and the existing metrics
    + fault injection callbacks used by the evaluation harness.
    """
    logger.info(
        "build_5agent_pipeline: assembling 5-agent pipeline "
        "[SystemIntelligence -> IncidentInvestigator -> ExperimentPlanner -> Recovery -> Validation]"
    )

    # Validate agent interfaces (soft checks — warn, don't raise)
    from src.agents.system_intelligence import SystemIntelligenceAgent
    from src.agents.incident_investigator import IncidentInvestigatorAgent
    from src.agents.experiment_planner import ExperimentPlannerAgent
    from src.agents.recovery import RecoveryAgent
    from src.agents.validation import ValidationAgent

    if not isinstance(system_intelligence_agent, SystemIntelligenceAgent):
        logger.warning("system_intelligence_agent is not a SystemIntelligenceAgent — proceeding as SentinelAgent")
    if not isinstance(incident_investigator_agent, IncidentInvestigatorAgent):
        logger.warning("incident_investigator_agent is not an IncidentInvestigatorAgent — proceeding with the provided object")
    if not isinstance(experiment_planner_agent, ExperimentPlannerAgent):
        logger.warning("experiment_planner_agent is not an ExperimentPlannerAgent — proceeding as AdversaryAgent")
    if not isinstance(recovery_agent, RecoveryAgent):
        logger.warning("recovery_agent is not a RecoveryAgent — proceeding as RemediationAgent")
    if not isinstance(validation_agent, ValidationAgent):
        logger.warning("validation_agent is not a ValidationAgent — proceeding with the provided object")

    def check_cancelled():
        if cancel_check is not None and cancel_check():
            raise RuntimeError("Scenario execution cancelled by operator")

    def recovery_attempt_count(state: GraphState) -> int:
        return sum(1 for entry in state.experiment_log if entry.phase == "recovery")

    def fallback_reason_summary(reason: Any) -> str:
        """Keep provider error bodies out of user-facing traces."""
        value = str(reason or "").lower()
        if "429" in value or "rate limit" in value:
            return "provider rate limit (HTTP 429); deterministic fallback was used."
        if "503" in value or "unavailable" in value:
            return "provider temporarily unavailable (HTTP 503); deterministic fallback was used."
        if "504" in value or "deadline" in value or "timed out" in value or "timeout" in value:
            return "provider request timed out (HTTP 504); deterministic fallback was used."
        if "401" in value or "403" in value or "unauthorized" in value:
            return "provider authentication or access failed; deterministic fallback was used."
        return "provider request failed; deterministic fallback was used."

    def emit_progress(
        phase: int,
        agent: str,
        status: str,
        cycle: int,
        message: str,
        events: Optional[List[str]] = None,
        model: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Publish real node progress without allowing a disconnected UI to stop recovery."""
        if progress_callback is None:
            return
        payload = {
            "type": "agent_progress",
            "phase": phase,
            "agent": agent,
            "status": status,
            "cycle": cycle,
            "message": message,
            "events": events or [],
        }
        if model is not None:
            payload["model"] = model
        try:
            progress_callback(payload)
        except Exception:
            logger.debug("Progress client disconnected during phase %s", phase, exc_info=True)

    def model_info_for(agent) -> Optional[Dict[str, Any]]:
        client = getattr(agent, "client", getattr(agent, "llm_client", None))
        if client is None:
            return None
        from src.agents.llm_client import get_llm_runtime_info
        return get_llm_runtime_info("reasoning")

    def system_intelligence_node(state: GraphState):
        check_cancelled()
        cycle_count = state.cycle_count + 1
        # Phase 1 is an observation-only deterministic telemetry pass by design.
        sys_model = None
        emit_progress(
            1, "System Intelligence Agent", "RUNNING", cycle_count,
            ("Input: target service and simulator-generated telemetry. Action: assess simulated service health and degradations."
             if execution_mode == "simulated" else
             "Input: target service, cluster telemetry, and operational signals. Action: observe telemetry and deterministically score microservice health."),
            (["Simulator metrics and deterministic rules evaluate health scores against baseline thresholds."]
             if execution_mode == "simulated" else
             ["Prometheus telemetry and deterministic rules evaluate health scores against baseline thresholds."]),
            sys_model,
        )
        service_metrics = {}
        state.target_service = state.target_service or next(iter(dependency_graph), None)
        if all_service_metrics_provider is not None:
            try:
                service_metrics = all_service_metrics_provider()
            except Exception:
                logger.exception("Failed to collect the all-service telemetry snapshot")
        metrics = service_metrics.get(state.target_service) if state.target_service else None
        if metrics is None:
            metrics = metrics_provider()
            service_metrics[state.target_service or "system"] = metrics
        injected_before_snapshot = any(entry.phase == "fault_injector" for entry in state.experiment_log)
        baseline_service_metrics = state.baseline_service_metrics
        if not injected_before_snapshot and not baseline_service_metrics:
            baseline_service_metrics = dict(service_metrics)
        analysis = system_intelligence_agent.analyze_system_state(
            service_metrics,
            recent_logs=state.incident_analysis.get("logs") if isinstance(state.incident_analysis, dict) else None,
            target_service=state.target_service,
            baseline_metrics=baseline_service_metrics,
        )
        status = system_intelligence_agent.observe(metrics)
        log_entry = state.experiment_log + [
            _log(cycle_count, "system_intelligence",
                 overall_status=analysis.get("overall_status"),
                 health_status=status.value,
                 degraded_services=analysis.get("degraded_services", []),
                 metrics=metrics.model_dump(mode="json"))
        ]
        metrics_line = (
            f"Target {state.target_service}: p50 {metrics.p50_latency_ms:.1f} ms, "
            f"p95 {metrics.p95_latency_ms:.1f} ms, p99 {metrics.p99_latency_ms:.1f} ms; "
            f"errors {metrics.error_rate * 100:.2f}%; CPU {metrics.cpu_utilization * 100:.1f}%; "
            f"memory {metrics.memory_utilization * 100:.1f}%; pod restarts {metrics.pod_restarts}."
            if metrics.metrics_available else
            f"Target {state.target_service}: telemetry unavailable; missing signals: "
            f"{', '.join(metrics.missing_signals) or 'fresh target metrics'}. Values are not interpreted as zero."
        )
        system_events = [
            f"Result: target is {state.target_service}; current system status is {analysis.get('overall_status', 'unknown').upper()}.",
            f"System health: {analysis.get('overall_status', 'unknown').upper()}.",
            f"Services monitored: {analysis.get('monitored_services_count', 0)}; telemetry available for {analysis.get('metrics_available_count', 0)}.",
            metrics_line,
        ]
        if analysis.get("reasoning_summary"):
            source = analysis.get("decision_source", "deterministic")
            if source == "llm" and analysis.get("model"):
                tokens_info = f", tokens: in={analysis.get('prompt_tokens', '?')}/out={analysis.get('completion_tokens', '?')}" if analysis.get("prompt_tokens") else ""
                lat_info = f", {analysis.get('latency_seconds', 0.0):.2f}s" if analysis.get("latency_seconds") else ""
                source_lbl = f"Model ({analysis.get('model')}{lat_info}{tokens_info})"
            elif source == "deterministic_fallback":
                reason = fallback_reason_summary(analysis.get("fallback_reason"))
                source_lbl = f"Deterministic Fallback ({reason})"
            else:
                source_lbl = "Deterministic Baseline"
            confidence_suffix = (
                f" (Confidence: {analysis['confidence']:.2f})"
                if source == "llm" and isinstance(analysis.get("confidence"), (int, float))
                else ""
            )
            system_events.insert(1, f"Assessment [{source_lbl}]: {analysis['reasoning_summary']}{confidence_suffix}")
        if analysis.get("unavailable_services"):
            system_events.append(
                "Telemetry unavailable for: " + ", ".join(analysis["unavailable_services"])
                + "; excluded from health scoring."
            )
        if analysis.get("degraded_services"):
            system_events.append(
                "Services over health thresholds: " + ", ".join(
                    f"{item.get('service')} ({item.get('status')}, p99 {item.get('p99_latency_ms', 0):.1f} ms)"
                    for item in analysis["degraded_services"]
                ) + "."
            )
        else:
            system_events.append("No service crossed the composite health-score thresholds.")
        system_events.append(
            "Hand-off to Incident Investigator: target metrics, available service snapshots, and telemetry gaps."
        )
        emit_progress(
            1, "System Intelligence Agent", "COMPLETED", cycle_count,
            "System health snapshot is ready for diagnosis.", system_events,
            sys_model,
        )
        return {
            "cycle_count": cycle_count,
            "current_metrics": metrics,
            "service_metrics": service_metrics,
            "baseline_service_metrics": baseline_service_metrics,
            "target_service": state.target_service,
            "health_status": status,
            "incident_analysis": {**state.incident_analysis, "system_intelligence": analysis},
            "experiment_log": log_entry,
        }

    def incident_investigator_node(state: GraphState):
        check_cancelled()
        cycle_count = state.cycle_count
        injected_at_start = any(entry.phase == "fault_injector" for entry in state.experiment_log)
        inv_model = model_info_for(incident_investigator_agent)
        emit_progress(
            2, "Incident Investigator Agent", "RUNNING", cycle_count,
            "Input: Phase 1 telemetry and dependency graph. Action: isolate root cause, formulate causal hypotheses, and compute blast radius.",
            (["Reasoning model isolates root-cause candidates and evaluates fault propagation pathways."]
             if inv_model else
             ["Deterministic dependency graph traversal and telemetry correlation identify candidate root causes."]),
            inv_model,
        )
        service_metrics = state.service_metrics or (
            all_service_metrics_provider() if all_service_metrics_provider else {
                state.target_service or "system": state.current_metrics
            }
        )
        has_injected_fault = any(entry.phase == "fault_injector" for entry in state.experiment_log)
        injected_fault = state.fault_reports[-1] if has_injected_fault and state.fault_reports else None
        correlation = incident_investigator_agent.correlate_telemetry(
            service_metrics,
            incident_target=injected_fault.target_service if injected_fault else None,
            system_intelligence_analysis=state.incident_analysis.get("system_intelligence"),
            baseline_metrics=state.baseline_service_metrics,
            fault_category=injected_fault.fault_category.value if injected_fault else None,
        )
        log_entry = state.experiment_log + [
            _log(cycle_count, "incident_investigator",
                 root_cause_service=correlation.get("root_cause_service"),
                 blast_radius=correlation.get("blast_radius_fraction"))
        ]
        within_budget = correlation.get("within_safety_budget", True)
        terminated_reason = state.terminated_reason
        if not within_budget:
            radius = float(correlation.get("blast_radius_fraction", 0.0))
            ceiling = float(correlation.get("safety_budget_fraction", 0.30))
            injected = any(entry.phase == "fault_injector" for entry in state.experiment_log)
            if injected:
                reason = (
                    f"Observed blast radius after injection was {radius:.1%}, above the "
                    f"{ceiling:.1%} limit; no further injection is allowed and recovery will continue."
                )
                terminated_reason = "post_injection_blast_radius_exceeded"
                decision = "ALERT"
            else:
                reason = (
                    f"Safety gate denied fault injection: observed baseline blast radius "
                    f"{radius:.1%} exceeds the {ceiling:.1%} limit."
                )
                terminated_reason = "safety_gate_blast_radius_exceeded"
                decision = "DENIED"
            log_entry.append(_log(cycle_count, "safety_gate", decision=decision, reason=reason))

        # A fault experiment must start from a measurable, steady baseline.
        # Otherwise a pre-existing incident can be amplified or misattributed
        # to the planned injection. Post-injection findings still route to
        # recovery so this gate never prevents cleanup of an active fault.
        baseline_gate = {"allowed": True, "reasons": []}
        if not injected_at_start:
            system_report = state.incident_analysis.get("system_intelligence", {})
            degraded = system_report.get("degraded_services", []) if isinstance(system_report, dict) else []
            target_metrics = state.service_metrics.get(state.target_service) if state.target_service else None
            reasons = []
            if target_metrics is None or not target_metrics.metrics_available:
                reasons.append(f"target telemetry for '{state.target_service or 'unknown'}' is unavailable")
            if degraded:
                names = sorted({str(item.get("service", "unknown")) for item in degraded})
                reasons.append("pre-existing degraded service(s): " + ", ".join(names))
            if reasons:
                baseline_gate = {"allowed": False, "reasons": reasons}
                reason = "Live experiment blocked by baseline safety gate: " + "; ".join(reasons)
                terminated_reason = "unsafe_or_unobservable_baseline"
                log_entry.append(_log(cycle_count, "baseline_safety_gate", decision="DENIED", reason=reason))
        radius = float(correlation.get("blast_radius_fraction", 0.0) or 0.0)
        affected = correlation.get("affected_services", [])
        anomaly_services = correlation.get("telemetry_anomaly_services", [])
        num = correlation.get("blast_radius_numerator", len(affected))
        den = correlation.get("blast_radius_denominator", max(len(dependency_graph), 1))
        anomaly_count = correlation.get("telemetry_anomaly_count", len(anomaly_services))
        anomaly_frac = float(correlation.get("telemetry_anomaly_fraction", 0.0) or 0.0)
        ceiling = float(correlation.get("safety_budget_fraction", 0.30))

        investigator_events = [
            f"Root-cause candidate: {correlation.get('root_cause_service') or 'not isolated'}.",
            f"Active telemetry anomaly footprint: {anomaly_count} of {correlation.get('observed_service_count', len(service_metrics))} available services ({', '.join(anomaly_services) or 'none'}); anomaly footprint: {anomaly_frac:.1%}.",
            f"Authoritative topology blast radius (reverse dependency closure): {radius:.1%} ({num}/{den} services: {', '.join(affected) or 'none'}); configured ceiling: {ceiling:.1%}.",
            "Evidence: " + str(correlation.get("evidence", "No supporting telemetry summary was recorded.")),
        ]
        source = correlation.get("decision_source", "deterministic")
        if source == "llm" and correlation.get("model"):
            tokens_info = f", tokens: in={correlation.get('prompt_tokens', '?')}/out={correlation.get('completion_tokens', '?')}" if correlation.get("prompt_tokens") else ""
            lat_info = f", {correlation.get('latency_seconds', 0.0):.2f}s" if correlation.get("latency_seconds") else ""
            investigator_events.insert(1, f"Model Diagnosis [{correlation.get('model')}{lat_info}{tokens_info}]: {correlation.get('evidence')} (Confidence: {correlation.get('confidence_score', 0.85):.2f})")
        elif source == "deterministic_fallback":
            reason = fallback_reason_summary(correlation.get("fallback_reason"))
            investigator_events.insert(1, f"Deterministic Diagnosis [Fallback]: {correlation.get('evidence')} ({reason})")
        if correlation.get("hypotheses"):
            for h in correlation["hypotheses"][:2]:
                cand = h.get("candidate_service")
                lik = h.get("likelihood", "MEDIUM")
                supp = h.get("supporting_evidence") or h.get("evidence", "")
                investigator_events.append(f"Hypothesis [{lik}]: {cand} - {supp}")
        if correlation.get("likely_causal_path"):
            investigator_events.append("Likely propagation: " + " -> ".join(correlation["likely_causal_path"]))
        for detail in correlation.get("anomaly_details", []):
            investigator_events.append(
                f"{detail.get('service')}: p99 {detail.get('p99_latency_ms', 0):.1f} ms, "
                f"errors {detail.get('error_rate', 0) * 100:.2f}%; "
                + ", ".join(detail.get("reasons", [])) + "."
            )
        if not within_budget and injected_at_start:
            investigator_events.append("Observed blast radius exceeded budget; no more faults will be injected and recovery continues.")
        elif not within_budget:
            investigator_events.append("Safety gate denied injection because the baseline blast radius exceeds budget.")
        else:
            investigator_events.append("Safety decision: within budget; no further fault will be injected.")
        if not baseline_gate["allowed"] and not injected_at_start:
            investigator_events.append("Baseline safety gate: " + "; ".join(baseline_gate["reasons"]) + ".")
        investigator_events.append(
            "Result: " + (f"{correlation.get('root_cause_service')} is the leading cause candidate; impact is {radius:.1%}." if correlation.get("root_cause_service") else f"no single root cause was isolated; impact estimate is {radius:.1%}.")
        )
        if injected_at_start:
            investigator_events.append(
                "Hand-off to Recovery: post-injection evidence and affected-service set; further fault injection is disabled."
            )
        elif within_budget:
            investigator_events.append(
                "Hand-off to Experiment Planner: diagnosis, affected services, and blast-radius estimate for authorization."
            )
        else:
            investigator_events.append("Hand-off: safety gate denied planning; no fault will be injected.")
        investigator_status = "BLOCKED" if (not within_budget or not baseline_gate["allowed"]) and not injected_at_start else "COMPLETED"
        emit_progress(
            2, "Incident Investigator Agent", investigator_status, cycle_count,
            "Causal diagnosis and safety assessment are complete.", investigator_events,
            inv_model,
        )
        return {
            "cycle_count": cycle_count,
            "incident_analysis": {**state.incident_analysis, "incident_investigator": correlation},
            "baseline_safety_gate": baseline_gate,
            "experiment_log": log_entry,
            "terminated_reason": terminated_reason,
        }

    def experiment_planner_node(state: GraphState):
        check_cancelled()
        cycle_count = state.cycle_count
        planner_model = model_info_for(experiment_planner_agent)
        emit_progress(
            3, "Experiment Planner Agent", "RUNNING", cycle_count,
            "Input: Phase 2 diagnosis plus the selected scenario. Action: propose a bounded fault plan, then apply topology and safety checks.",
            (["The model proposes parameters; graph-derived impact and policy guardrails make the authorization decision."]
             if planner_model else
             ["Scenario parameters are deterministic; graph-derived impact and policy guardrails decide authorization."]),
            planner_model,
        )
        fault = experiment_planner_agent.plan_experiment(
            dependency_graph=dependency_graph,
            experiment_history=state.fault_reports,
            namespace=namespace,
            incident_analysis=state.incident_analysis,
            target_service=state.target_service,
            category=scenario_category,
            parameters=scenario_parameters,
        )
        impact = incident_investigator_agent.estimate_experiment_impact(
            fault.target_service, fault.predicted_propagation
        )
        fault.predicted_propagation = [
            service for service in impact["affected_services"] if service != fault.target_service
        ]
        # The planner's model may suggest propagation paths, but the numeric
        # safety gate must use the graph-derived reverse dependency closure.
        # Keeping a model-provided fraction here could veto a safe, verified
        # topology estimate (or otherwise make authorization nondeterministic).
        fault.blast_radius_fraction = impact["blast_radius_fraction"]
        auth = system_intelligence_agent.authorize_experiment(fault, state.blast_radius_budget_remaining)
        budget = state.blast_radius_budget_remaining
        if auth.decision == AuthorizationDecision.APPROVED:
            budget = system_intelligence_agent.consume_budget(budget, fault)
        plan_events = [
            "Result: " + ("the plan passed authorization and is eligible for controlled injection." if auth.decision == AuthorizationDecision.APPROVED else "the plan was denied; no fault will be injected."),
            f"Plan: {fault.fault_category.value} on {fault.target_service}.",
            f"Topology impact estimate: {impact['blast_radius_fraction']:.1%}; affected services: {', '.join(impact['affected_services']) or 'none'}.",
            f"Authorization: {auth.decision.value}. {auth.reason}",
        ]
        if fault.decision_source == "llm":
            plan_events.append("Reasoning model returned a proposal; the scenario target and safety authorization remain policy constrained.")
        if fault.decision_source == "deterministic_fallback":
            plan_events.append("Planner used deterministic fallback: " + fallback_reason_summary(fault.fallback_reason))
        if auth.decision == AuthorizationDecision.APPROVED:
            plan_events.append("Hand-off: the approved plan goes to the fault injector; afterward, fresh telemetry returns to Phase 1.")
        emit_progress(
            3, "Experiment Planner Agent",
            "RUNNING" if auth.decision == AuthorizationDecision.APPROVED else "BLOCKED",
            cycle_count,
            "Plan authorized; controlled injection is next." if auth.decision == AuthorizationDecision.APPROVED else "Plan was not authorized; no fault will be injected.",
            plan_events,
        )
        log_entry = state.experiment_log + [
            _log(cycle_count, "experiment_planner",
                 target_service=fault.target_service,
                 decision=auth.decision.value,
                 fault_category=fault.fault_category.value,
                 blast_radius_fraction=fault.blast_radius_fraction,
                 affected_services=impact["affected_services"],
                 dependency_service_count=impact["dependency_service_count"],
                 authorization_reason=auth.reason,
                 decision_source=fault.decision_source,
                 fallback_reason=fault.fallback_reason)
        ]
        return {
            "cycle_count": cycle_count,
            "fault_reports": state.fault_reports + [fault],
            "experiment_authorizations": state.experiment_authorizations + [auth],
            "blast_radius_budget_remaining": budget,
            "experiment_log": log_entry,
        }

    def fault_injector_node(state: GraphState):
        check_cancelled()
        cycle_count = state.cycle_count
        last_fault = state.fault_reports[-1]
        simulated = execution_mode == "simulated"
        emit_progress(
            3, "Experiment Planner Agent", "RUNNING", cycle_count,
            (f"Applying simulated {last_fault.fault_category.value} to {last_fault.target_service} in the in-memory simulator."
             if simulated else
             f"Injecting {last_fault.fault_category.value} into {last_fault.target_service} in namespace {namespace}."),
            (["Action: change simulator state only; no cluster resource is created."] if simulated else
             ["Action: apply the approved scenario through the configured chaos harness."]),
        )
        try:
            receipt = fault_injector(last_fault)
            if execution_mode == "live":
                if not isinstance(receipt, dict):
                    raise RuntimeError("Live fault injector returned no resource receipt; injection cannot be verified.")
                metadata = receipt.get("metadata") or {}
                resource_created = bool(receipt.get("resource_created")) or bool(metadata.get("name")) or bool(receipt.get("drift_injected"))
                activated = bool(receipt.get("activation_verified")) or bool(receipt.get("drift_injected"))
                if not resource_created or not activated:
                    raise RuntimeError(
                        "Live fault injection was not verified active by Chaos Mesh; "
                        "the run is inconclusive and will not claim fault impact or recovery."
                    )
        except Exception as exc:
            emit_progress(
                3, "Experiment Planner Agent", "REVIEW", cycle_count,
                "Fault injection failed; recovery and validation cannot be claimed.", [str(exc)],
            )
            raise
        log_entry = state.experiment_log + [
            _log(
                cycle_count,
                "fault_injector",
                target_service=last_fault.target_service,
                fault_category=last_fault.fault_category.value,
                resource_created=(bool(receipt.get("resource_created") or (receipt.get("metadata") or {}).get("name") or receipt.get("drift_injected")) if execution_mode == "live" and isinstance(receipt, dict) else False),
                activation_verified=(
                    bool(receipt.get("activation_verified") or receipt.get("drift_injected"))
                    if execution_mode == "live" and isinstance(receipt, dict) else execution_mode == "simulated"
                ),
                activation_evidence=(receipt.get("activation_evidence") if isinstance(receipt, dict) else "simulated fault applied" if execution_mode == "simulated" else None),
                resource_kind=(receipt.get("kind") if isinstance(receipt, dict) else None),
                resource_name=((receipt.get("metadata") or {}).get("name") if isinstance(receipt, dict) else None),
                receipt=receipt if isinstance(receipt, dict) else None,
            )
        ]
        emit_progress(
            3, "Experiment Planner Agent", "COMPLETED", cycle_count,
            ("Result: simulated fault was applied to in-memory state; no Kubernetes or Chaos Mesh resource was created."
             if simulated else "Result: fault injection was recorded by the configured harness."),
            ["Hand-off: fresh post-injection telemetry goes to System Intelligence, then to Incident Investigator before recovery."],
        )
        # Re-enter System Intelligence to observe the fault before diagnosis.
        return {"cycle_count": cycle_count, "experiment_log": log_entry}

    def recovery_node(state: GraphState):
        check_cancelled()
        cycle_count = state.cycle_count
        fault = state.fault_reports[-1] if state.fault_reports else None
        recovery_model = model_info_for(recovery_agent)
        emit_progress(
            4, "Recovery Agent", "RUNNING", cycle_count,
            ("Input: simulated post-injection diagnosis and the approved scenario. Action: select a permitted simulated remediation and apply it to the in-memory fault simulator."
             if execution_mode == "simulated" else
             "Input: Phase 2 post-injection diagnosis and the approved scenario. Action: select a permitted remediation and apply it through the configured executor."),
            (["The recommendation is checked against local policy; the simulator operation is recorded separately from the proposal. No Kubernetes API is called in simulation mode."]
             if execution_mode == "simulated" else
             ["The recommendation is checked against local policy; the selected recovery path records Kubernetes execution evidence."]),
            recovery_model,
        )
        affected = [fault.target_service] if fault else []
        diag = system_intelligence_agent.build_diagnostic_request(
            state.current_metrics,
            affected_services=affected,
            related_fault_message_id=fault.message_id if fault else None,
        )
        prev_action = state.healing_confirmations[-1].action_taken if state.healing_confirmations else None
        diag.investigation_context = {
            "fault_category": fault.fault_category.value if fault else "unknown",
            "target_service": fault.target_service if fault else state.target_service,
            "namespace": namespace,
            "fault_injected": any(entry.phase == "fault_injector" for entry in state.experiment_log),
            "recovery_attempt": recovery_attempt_count(state) + 1,
            "previous_action": prev_action,
        }
        proposal = recovery_agent.diagnose_and_propose(diag)
        proposed_category = getattr(proposal.get("remediation_category"), "value", proposal.get("remediation_category"))
        proposed_action = proposal.get("action_command", "")
        remediation_category = getattr(proposal.get("remediation_category"), "value", proposal.get("remediation_category"))
        recovery_events = [
            f"Selected remediation category: {remediation_category or 'not specified'}.",
            f"Selected proposal: {proposal.get('action_command', 'no command proposed')}.",
        ]
        if execution_mode == "simulated":
            recovery_events.append("Execution path: simulator-only state transition; no Kubernetes resource or command is executed.")
        elif remediation_category == RemediationCategory.DYNAMIC.value:
            recovery_events.append("Execution path: dynamic commands pass the namespace and command safety validator before the constrained command executor runs them.")
        else:
            recovery_events.append("Execution path: the proposal is allowlist-checked, then the standard recovery is applied through typed Kubernetes API helpers; the proposal text is not run as a shell command.")
        if proposal.get("_decision_source") == "llm" and proposal.get("_model"):
            tokens_info = f", tokens: in={proposal.get('_prompt_tokens', '?')}/out={proposal.get('_completion_tokens', '?')}" if proposal.get("_prompt_tokens") else ""
            lat_info = f", {proposal.get('_latency_seconds', 0.0):.2f}s" if proposal.get("_latency_seconds") else ""
            recovery_events.append(f"Model Recommendation [{proposal.get('_model')}{lat_info}{tokens_info}]: {proposal.get('action_command', 'no command proposed')}")
        elif proposal.get("_decision_source") == "deterministic_fallback":
            recovery_events.append("Recovery used deterministic fallback: " + fallback_reason_summary(proposal.get("_fallback_reason")))
        if proposal.get("top_strategy_citation"):
            cit = proposal["top_strategy_citation"]
            doc_id = cit.get("doc_id") or cit.get("source_id") or cit.get("title") or cit.get("policy") or "grounded runbook"
            mode_lbl = cit.get("execution_mode", "curated").upper()
            status_lbl = cit.get("validation_status", "ACTIVE")
            recovery_events.append(f"Grounded citation: [{doc_id}] (Mode: {mode_lbl}, Status: {status_lbl}).")
        if recovery_attempt_count(state):
            recovery_events.append(
                f"This is recovery attempt {recovery_attempt_count(state) + 1} of {MAX_RECOVERY_ATTEMPTS}; an automatic retry is bounded."
            )
        emit_progress(
            4, "Recovery Agent", "RUNNING", cycle_count,
            "Remediation recommendation selected; validating and applying it.", recovery_events,
        )
        if remediation_category is not None:
            try:
                enforce_remediation_whitelist(str(remediation_category))
            except Exception:
                proposal["remediation_category"] = RemediationCategory.RESTART_BASED
                remediation_category = RemediationCategory.RESTART_BASED.value
        action_command = str(proposal.get("action_command", ""))
        if action_command:
            validator = ManifestValidator()
            is_valid, reason = validator.validate_command(action_command)
            if not is_valid:
                confirmation = HealingConfirmation(
                    message_id=f"heal-blocked-{cycle_count}",
                    related_diagnostic_request_id=diag.message_id,
                    remediation_category=RemediationCategory.RESTART_BASED,
                    action_taken="BLOCKED",
                    dry_run_validated=False,
                    success=False,
                    root_cause_summary=proposal.get("root_cause_summary", ""),
                    reasoning_trace=proposal.get("reasoning_trace", ""),
                    secondary_effects_observed=[reason],
                )
                log_entry = state.experiment_log + [
                    _log(
                        cycle_count, "recovery", category="blocked", success=False, reason=reason,
                        proposed_category=proposed_category, proposed_action=proposed_action,
                        authorization_decision="DENIED", authorized_category=None,
                        executor_operation=None, executor_success=False,
                    )
                ]
                emit_progress(
                    4, "Recovery Agent", "BLOCKED", cycle_count,
                    "Remediation was blocked by command validation.", [reason],
                )
                return {
                    "cycle_count": cycle_count,
                    "diagnostic_requests": state.diagnostic_requests + [diag],
                    "healing_confirmations": state.healing_confirmations + [confirmation],
                    "experiment_log": log_entry,
                }
        cleanup_result = None
        if experiment_stopper is not None:
            cleanup_result = experiment_stopper()
            if execution_mode == "live" and (
                not isinstance(cleanup_result, dict) or cleanup_result.get("verified") is not True
            ):
                raise RuntimeError("Live fault cleanup was not verified; recovery cannot be claimed.")
        confirmation = recovery_agent.execute(core_v1, apps_v1, diag, proposal, namespace)
        log_entry = state.experiment_log + [
            _log(cycle_count, "recovery",
                 category=confirmation.remediation_category.value,
                 success=confirmation.success,
                 proposed_category=proposed_category,
                 proposed_action=proposed_action,
                 authorization_decision=(
                     "DENIED" if confirmation.action_taken == "BLOCKED"
                     or confirmation.action_taken.startswith("BLOCKED:") else "APPROVED"
                 ),
                 authorized_category=(
                     None if confirmation.action_taken == "BLOCKED"
                     or confirmation.action_taken.startswith("BLOCKED:")
                     else confirmation.remediation_category.value
                 ),
                 executor_operation=confirmation.action_taken,
                 executor_success=confirmation.success,
                 decision_source=proposal.get("_decision_source", "llm"),
                 fallback_reason=proposal.get("_fallback_reason"),
                 provider=proposal.get("_provider"),
                 model=proposal.get("_model"),
                 latency_seconds=proposal.get("_latency_seconds"),
                 prompt_tokens=proposal.get("_prompt_tokens"),
                 completion_tokens=proposal.get("_completion_tokens"),
                 attempted=proposal.get("_attempted"),
                 attempt_count=proposal.get("_attempt_count"),
                 retry_count=proposal.get("_retry_count"),
                 structured_output_valid=proposal.get("_structured_output_valid"))
        ]
        if cleanup_result is not None:
            log_entry.append(_log(
                cycle_count, "fault_cleanup",
                attempted=cleanup_result.get("attempted") if isinstance(cleanup_result, dict) else None,
                verified=cleanup_result.get("verified") if isinstance(cleanup_result, dict) else None,
                resource_removed=cleanup_result.get("resource_removed") if isinstance(cleanup_result, dict) else None,
            ))
        healing_events = [
            f"Result: remediation execution {'reported success' if confirmation.success else 'did not confirm success'}.",
            (f"Simulator operation: {confirmation.action_taken}." if execution_mode == "simulated" else
             f"Actual execution evidence: {confirmation.action_taken}."),
        ]
        healing_events.extend(str(item) for item in confirmation.secondary_effects_observed)
        healing_events.append("Hand-off to Validation: collect fresh service metrics and check every recovery threshold.")
        emit_progress(
            4, "Recovery Agent", "COMPLETED" if confirmation.success else "REVIEW",
            cycle_count,
            ("Simulated recovery operation completed; service recovery is not confirmed until simulated validation passes."
             if execution_mode == "simulated" else
             "Kubernetes recovery action has completed; service recovery is not confirmed until validation passes."),
            healing_events,
        )
        return {
            "cycle_count": cycle_count,
            "diagnostic_requests": state.diagnostic_requests + [diag],
            "healing_confirmations": state.healing_confirmations + [confirmation],
            "fault_cleanup": cleanup_result if isinstance(cleanup_result, dict) else state.fault_cleanup,
            "experiment_log": log_entry,
        }

    def validation_node(state: GraphState):
        check_cancelled()
        cycle_count = state.cycle_count
        val_model = model_info_for(validation_agent)
        emit_progress(
            5, "Validation Agent", "RUNNING", cycle_count,
            ("Input: simulator operation evidence and a fresh simulated metrics sample. Action: compare simulated latency, errors, and health score with configured limits."
             if execution_mode == "simulated" else
             "Input: Recovery's execution evidence and a fresh service-metrics sample. Action: compare latency, errors, and health score with the configured limits."),
            (["Model interpretation uses simulated telemetry; deterministic SLO thresholds decide the simulated recovery verdict."]
             if execution_mode == "simulated" and val_model else
             ["Reasoning model assesses post-remediation operational stability; deterministic SLO thresholds decide final recovery verdict."]
             if val_model else
             ["Validation uses observed run telemetry and health thresholds; deterministic math decides final recovery verdict."]),
            val_model,
        )
        if execution_mode == "live" and observation_window_seconds > 0:
            emit_progress(
                5, "Validation Agent", "RUNNING", cycle_count,
                f"Waiting {observation_window_seconds:.0f}s for fresh post-recovery Prometheus samples.",
                ["Recovery is not considered verified from pre-recovery or stale samples."],
                val_model,
            )
            deadline = time.monotonic() + observation_window_seconds
            while time.monotonic() < deadline:
                check_cancelled()
                time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
        post_recovery_metrics = metrics_provider()
        healing_action = state.healing_confirmations[-1].action_taken if state.healing_confirmations else None
        related_metrics = {}
        fault = state.fault_reports[-1] if state.fault_reports else None
        if execution_mode == "live" and all_service_metrics_provider is not None and fault is not None:
            impact = incident_investigator_agent.estimate_experiment_impact(fault.target_service)
            impacted = impact.get("affected_services", []) if isinstance(impact, dict) else []
            try:
                fresh_service_metrics = all_service_metrics_provider()
                related_metrics = {
                    service: fresh_service_metrics.get(service, MetricsSnapshot(metrics_available=False))
                    for service in impacted if service != fault.target_service
                }
            except Exception as exc:
                logger.warning("Could not verify affected services after recovery: %s", exc)
                related_metrics = {
                    service: MetricsSnapshot(metrics_available=False)
                    for service in impacted if service != fault.target_service
                }
        result = validation_agent.evaluate_impact(
            post_recovery_metrics,
            baseline_metrics=state.current_metrics,
            remediation_summary=healing_action,
            related_service_metrics=related_metrics,
            require_freshness=execution_mode == "live",
        )
        fault_removal_verified = state.fault_cleanup.get("verified") is True if execution_mode == "live" else True
        result["fault_removal_verified"] = fault_removal_verified
        if not fault_removal_verified:
            result["failed_criteria"].append("fault removal was not verified")
            result["verification_passed"] = False
            result["is_steady"] = False
        recovery_attempts = recovery_attempt_count(state)
        result["recovery_attempts"] = recovery_attempts
        result["max_recovery_attempts"] = MAX_RECOVERY_ATTEMPTS
        new_status = HealthStatus.STEADY if result.get("verification_passed") else HealthStatus.RECOVERING
        log_entry = state.experiment_log + [
            _log(cycle_count, "validation",
                 verification_passed=result.get("verification_passed"),
                 status=result.get("status"),
                 health_score=result.get("health_score"),
                 recovery_attempts=recovery_attempts,
                 fault_removal_verified=fault_removal_verified,
                 related_services_checked=result.get("related_services_checked", []),
                 failed_criteria=result.get("failed_criteria", []))
        ]
        validation_events = [
            f"Result: {'all configured recovery checks passed.' if result.get('verification_passed') else 'recovery is not verified because one or more checks failed.'}",
            f"p99 latency: {result.get('p99_latency_ms', 0):.1f} ms (limit {result.get('latency_p99_threshold_ms', 400.0):.1f} ms) - {'PASS' if result.get('latency_healthy') else 'FAIL'}.",
            f"Error rate: {result.get('error_rate', 0) * 100:.2f}% (limit {result.get('error_rate_threshold', 0.01) * 100:.2f}%) - {'PASS' if result.get('error_rate_healthy') else 'FAIL'}.",
            f"Health score: {result.get('health_score', 0):.1f}/100 (minimum {result.get('health_score_threshold', 95.0):.1f}) - {'PASS' if result.get('health_score_healthy') else 'FAIL'}.",
        ]
        source = result.get("decision_source", "deterministic")
        if result.get("llm_interpretation"):
            if source == "llm" and result.get("model"):
                tokens_info = f", tokens: in={result.get('prompt_tokens', '?')}/out={result.get('completion_tokens', '?')}" if result.get("prompt_tokens") else ""
                lat_info = f", {result.get('latency_seconds', 0.0):.2f}s" if result.get("latency_seconds") else ""
                validation_events.insert(1, f"Model Analysis ({result.get('model')}{lat_info}{tokens_info}): {result['llm_interpretation']} (Recovery Quality: {result.get('recovery_quality', 'COMPLETE')}, Regression Risk: {result.get('regression_risk', 'LOW')})")
            elif source == "deterministic_fallback":
                reason = fallback_reason_summary(result.get("fallback_reason"))
                validation_events.insert(1, f"Deterministic Analysis [Fallback]: {result['llm_interpretation']} ({reason})")
            else:
                validation_events.insert(1, f"Deterministic Assessment: {result['llm_interpretation']}")
        if result.get("operational_notes"):
            for note in result["operational_notes"]:
                validation_events.append(f"Operational Note: {note}")
        if result.get("failed_criteria"):
            validation_events.append("Failed check details: " + "; ".join(result["failed_criteria"]) + ".")
        if not result.get("verification_passed") and recovery_attempts < MAX_RECOVERY_ATTEMPTS:
            validation_events.append(
                f"Hand-off: one bounded recovery retry remains ({recovery_attempts}/{MAX_RECOVERY_ATTEMPTS} attempts used)."
            )
        elif not result.get("verification_passed"):
            result["retry_limit_reached"] = True
            validation_events.append(
                f"Automatic recovery stopped after {recovery_attempts}/{MAX_RECOVERY_ATTEMPTS} attempts; no further automated remediation will be issued. Recovery is NOT VERIFIED."
            )
            validation_events.append("Hand-off to Orchestrator: report the failed checks and leave the incident open for operator review.")
        else:
            validation_events.append("Hand-off: verified result to the orchestrator for final incident summary.")
        emit_progress(
            5, "Validation Agent", "COMPLETED" if result.get("verification_passed") else "REVIEW",
            cycle_count,
            (("Simulated post-incident checks passed." if execution_mode == "simulated" else "All post-incident checks passed.")
             if result.get("verification_passed") else "Post-incident checks did not all pass."),
            [f"Validation state: {result.get('status', 'unknown')}."] + validation_events,
            val_model,
        )
        return {
            "cycle_count": cycle_count,
            "health_status": new_status,
            "current_metrics": post_recovery_metrics,
            "validation_result": result,
            "recovered": bool(result.get("verification_passed")),
            "experiment_log": log_entry,
            "terminated_reason": (
                "recovery_attempt_limit_reached"
                if result.get("retry_limit_reached") else state.terminated_reason
            ),
        }

    def route_after_system(state: GraphState):
        if state.cycle_count >= state.max_cycles:
            return "end"
        if state.recovered:
            return "end"
        injected = any(entry.phase == "fault_injector" for entry in state.experiment_log)
        if injected:
            return "investigate"
        # The investigator is a mandatory pre-injection safety gate, even
        # when the target's baseline status is RECOVERING. That status can be
        # produced by hysteresis when all-service telemetry reports an
        # unrelated degraded dependency; it does not mean this scenario has
        # injected a fault or reached the recovery stage.
        return "investigate"

    def route_after_investigation(state: GraphState):
        injected = any(entry.phase == "fault_injector" for entry in state.experiment_log)
        if injected:
            # Once injection has started, safety findings must trigger cleanup
            # and remediation rather than exiting before the recovery agents.
            return "recover"
        if not state.baseline_safety_gate.get("allowed", True):
            return "end"
        if state.incident_analysis.get("incident_investigator", {}).get("within_safety_budget", True):
            return "plan"
        return "end"

    def route_after_planner(state: GraphState):
        decision = state.experiment_authorizations[-1].decision if state.experiment_authorizations else AuthorizationDecision.APPROVED
        if decision == AuthorizationDecision.APPROVED:
            return "inject"
        return "end"

    def route_after_validation(state: GraphState):
        if state.validation_result.get("verification_passed"):
            return "end"
        if recovery_attempt_count(state) >= MAX_RECOVERY_ATTEMPTS:
            return "end"
        if state.cycle_count >= state.max_cycles:
            return "end"
        return "recover"

    graph = StateGraph(GraphState)
    graph.add_node("system_intelligence", system_intelligence_node)
    graph.add_node("incident_investigator", incident_investigator_node)
    graph.add_node("experiment_planner", experiment_planner_node)
    graph.add_node("fault_injector", fault_injector_node)
    graph.add_node("recovery", recovery_node)
    graph.add_node("validation", validation_node)
    graph.add_edge(START, "system_intelligence")
    graph.add_conditional_edges("system_intelligence", route_after_system, {
        "investigate": "incident_investigator",
        "plan": "experiment_planner",
        "validate": "validation",
        "end": END,
    })
    graph.add_conditional_edges("incident_investigator", route_after_investigation, {
        "plan": "experiment_planner",
        "recover": "recovery",
        "end": END,
    })
    graph.add_conditional_edges("experiment_planner", route_after_planner, {
        "inject": "fault_injector",
        "end": END,
    })
    graph.add_edge("fault_injector", "system_intelligence")
    graph.add_edge("recovery", "validation")
    graph.add_conditional_edges("validation", route_after_validation, {
        "system": "system_intelligence",
        "recover": "recovery",
        "end": END,
    })
    return graph.compile()
