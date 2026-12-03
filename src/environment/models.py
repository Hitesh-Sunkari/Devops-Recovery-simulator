"""
Models and Data Contracts for Phase 3.3 — Disposable Environment Provisioning
and Safe Chaos Pipeline.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class LifecycleState(str, Enum):
    """Explicit tracked states of a disposable environment run."""
    REQUESTED = "REQUESTED"
    APPROVED = "APPROVED"
    PROVISIONING = "PROVISIONING"
    DEPLOYING = "DEPLOYING"
    TELEMETRY_CHECK = "TELEMETRY_CHECK"
    READY = "READY"
    FAILED = "FAILED"
    CLEANUP_PENDING = "CLEANUP_PENDING"
    CLEANED = "CLEANED"


@dataclass
class SafetyBudget:
    """Configured limits for disposable sandbox environments."""
    max_cpu_cores: float = 4.0
    max_memory_gib: float = 8.0
    max_pods: int = 25
    max_execution_time_seconds: int = 1800  # 30 min maximum run
    allowed_namespace_prefix: str = "chaos-sandbox-"
    disallowed_context_patterns: List[str] = field(
        default_factory=lambda: [
            "prod", "production", "live", "main", "corp", "real", "stage-prod"
        ]
    )
    allowed_resource_kinds: List[str] = field(
        default_factory=lambda: [
            "Namespace", "ResourceQuota", "LimitRange", "Deployment", "Service",
            "StatefulSet", "ConfigMap", "Secret", "ServiceAccount", "NetworkPolicy",
            "PodDisruptionBudget"
        ]
    )


@dataclass
class ClusterContextInfo:
    """Identifies and audits the selected Kubernetes cluster context."""
    context_name: str
    cluster_name: str
    api_endpoint: str
    is_safe_disposable: bool = False
    rejection_reason: Optional[str] = None
    permissions_verified: bool = False
    supported_apis: List[str] = field(default_factory=list)
    timestamp: str = field(default_factory=_iso_now)


@dataclass
class ManifestValidationResult:
    """Outcome of validating repository manifests against security constraints."""
    is_safe: bool = True
    total_documents: int = 0
    accepted_resources: List[Dict[str, Any]] = field(default_factory=list)
    rejected_resources: List[Dict[str, Any]] = field(default_factory=list)
    violations: List[str] = field(default_factory=list)
    estimated_cpu_cores: float = 0.0
    estimated_memory_gib: float = 0.0
    estimated_pods: int = 0
    budget_exceeded: bool = False


@dataclass
class TrafficBaselineSummary:
    """Evaluates telemetry readiness and traffic baseline over an observation window."""
    provider_reachable: bool = False
    signals_available: bool = False
    target_verified: bool = False
    baseline_sufficient: bool = False
    request_rate_rps: float = 0.0
    sample_count: int = 0
    freshness_seconds: float = 0.0
    observation_window_seconds: int = 30
    traffic_generator_enabled: bool = False
    details: List[str] = field(default_factory=list)


@dataclass
class DisposableEnvironmentRecord:
    """Persistent audit record for a single disposable sandbox lifecycle."""
    run_id: str
    namespace: str
    state: LifecycleState = LifecycleState.REQUESTED
    cluster_info: Optional[ClusterContextInfo] = None
    repo_url: str = ""
    repo_commit: str = ""
    safety_budget: SafetyBudget = field(default_factory=SafetyBudget)
    operator_identity: str = ""
    operator_notes: str = ""
    approved_at: Optional[str] = None
    created_at: str = field(default_factory=_iso_now)
    updated_at: str = field(default_factory=_iso_now)
    owned_resources: List[Dict[str, str]] = field(default_factory=list)
    telemetry_summary: Optional[TrafficBaselineSummary] = None
    failure_reason: Optional[str] = None
    cleanup_verified: bool = False
    remaining_resources: List[str] = field(default_factory=list)

    def transition(self, new_state: LifecycleState, reason: Optional[str] = None) -> None:
        self.state = new_state
        self.updated_at = _iso_now()
        if reason:
            if self.failure_reason:
                self.failure_reason += f" | {reason}"
            else:
                self.failure_reason = reason


@dataclass
class ChaosAuthorizationGateResult:
    """Live-Chaos authorization decision separating deployment readiness from chaos."""
    authorized: bool = False
    deployment_ready: bool = False
    chaos_ready: bool = False
    target_service: str = ""
    fault_category: str = ""
    blast_radius_fraction: float = 0.0
    operator_approved: bool = False
    disposable_env_verified: bool = False
    telemetry_fresh: bool = False
    traffic_baseline_sufficient: bool = False
    block_reasons: List[str] = field(default_factory=list)
    timestamp: str = field(default_factory=_iso_now)


class ExperimentOutcome(str, Enum):
    """Explicit evidence-based outcomes of a controlled failure experiment."""
    RECOVERED = "RECOVERED"
    INJECTION_FAILED = "INJECTION_FAILED"
    ANOMALY_NOT_OBSERVED = "ANOMALY_NOT_OBSERVED"
    RECOVERY_FAILED = "RECOVERY_FAILED"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


@dataclass
class EndToEndExperimentRecord:
    """Complete audit record of an end-to-end sandbox experiment and recovery."""
    experiment_id: str
    target_service: str
    fault_category: str
    run_id: str = ""
    namespace: str = "chaos-demo"
    mode: str = "live"
    is_simulated: bool = False
    outcome: ExperimentOutcome = ExperimentOutcome.BLOCKED
    repo_url: str = ""
    repo_commit: str = ""
    operator_identity: str = ""
    pre_fault_telemetry: Optional[Dict[str, Any]] = None
    fault_telemetry: Optional[Dict[str, Any]] = None
    post_recovery_telemetry: Optional[Dict[str, Any]] = None
    fault_resource_created: bool = False
    fault_activation_verified: bool = False
    fault_injected: bool = False
    anomaly_observed: bool = False
    recovery_action: Optional[str] = None
    validation_passed: bool = False
    ttr_seconds: Optional[float] = None
    start_time: str = field(default_factory=_iso_now)
    end_time: Optional[str] = None
    cleanup_verified: bool = False
    fault_cleanup_verified: bool = False
    persistence_verified: bool = False
    persistence_errors: List[str] = field(default_factory=list)
    agent_results: Dict[str, Any] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    trace_summary: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "run_id": self.run_id,
            "namespace": self.namespace,
            "target_service": self.target_service,
            "fault_category": self.fault_category,
            "mode": self.mode,
            "is_simulated": self.is_simulated,
            "outcome": self.outcome.value if hasattr(self.outcome, "value") else str(self.outcome),
            "repo_url": self.repo_url,
            "repo_commit": self.repo_commit,
            "operator_identity": self.operator_identity,
            "pre_fault_telemetry": self.pre_fault_telemetry,
            "fault_telemetry": self.fault_telemetry,
            "post_recovery_telemetry": self.post_recovery_telemetry,
            "fault_resource_created": self.fault_resource_created,
            "fault_activation_verified": self.fault_activation_verified,
            "fault_injected": self.fault_injected,
            "anomaly_observed": self.anomaly_observed,
            "recovery_action": self.recovery_action,
            "validation_passed": self.validation_passed,
            "ttr_seconds": self.ttr_seconds,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "cleanup_verified": self.cleanup_verified,
            "fault_cleanup_verified": self.fault_cleanup_verified,
            "persistence_verified": self.persistence_verified,
            "persistence_errors": self.persistence_errors,
            "agent_results": self.agent_results,
            "errors": self.errors,
            "trace_summary": self.trace_summary,
        }

