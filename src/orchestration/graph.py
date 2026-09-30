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

A hard `max_cycles` check runs at the TOP of every pass through
`sentinel_monitor` -- the single node every path loops back through -- which
is what guarantees termination and is the direct fix for the infinite-loop
routing bug found during earlier integration testing (every branch of the
graph re-enters this one node, so one guard is sufficient and cannot be
bypassed by any routing path).
"""
from __future__ import annotations
import logging
from typing import Callable, Dict, List, Optional

from langgraph.graph import StateGraph, END, START

from src.agents.adversary import AdversaryAgent
from src.agents.remediation import RemediationAgent
from src.agents.sentinel import SentinelAgent
from src.config import ANOMALY_DISCOVERY
from src.state.schemas import (
    GraphState, HealthStatus, MetricsSnapshot, AuthorizationDecision, FaultReport,
    AnomalyReport,
)

logger = logging.getLogger(__name__)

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



