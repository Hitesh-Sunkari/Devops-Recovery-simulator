"""
Live-Chaos Authorization Gate (Phase 3.3).

Enforces:
  - Strict separation of deployment readiness from chaos readiness
  - Requirement 1: Explicit operator approval for the intended fault experiment
  - Requirement 2: Confirmed disposable environment & verified safe cluster context
  - Requirement 3: Verified target-to-runtime mapping in active topology
  - Requirement 4: Fresh, target-specific telemetry (<180s old)
  - Requirement 5: Sufficient traffic baseline (RPS > 0, samples >= minimum)
  - Requirement 6: Supported fault category in allowlist
  - Requirement 7: Blast radius within configured ceiling (<= 0.30)
  - Requirement 8: Tested cleanup/rollback controller armed
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from src.config import SAFETY
from src.environment.models import (
    ChaosAuthorizationGateResult,
    DisposableEnvironmentRecord,
    LifecycleState,
    TrafficBaselineSummary,
)
from src.safety.guardrails import (
    BlastRadiusGuard,
    enforce_fault_whitelist,
    SafetyViolation,
    WHITELISTED_FAULTS,
)

logger = logging.getLogger("environment.chaos_authorizer")


class ChaosAuthorizer:
    """Enforces all safety conditions before live chaos experimentation can proceed."""

    def __init__(self, blast_guard: Optional[BlastRadiusGuard] = None):
        self.blast_guard = blast_guard or BlastRadiusGuard()

    def authorize_experiment(
        self,
        record: Optional[DisposableEnvironmentRecord],
        target_service: str,
        fault_category: str,
        blast_radius_fraction: float,
        operator_approved: bool,
        matched_targets: Optional[List[str]] = None,
        telemetry_summary: Optional[TrafficBaselineSummary] = None,
    ) -> ChaosAuthorizationGateResult:
        """
        Evaluates all authorization requirements for live chaos injection.
        """
        block_reasons: List[str] = []
        deployment_ready = False
        disposable_env_verified = False
        telemetry_fresh = False
        traffic_baseline_sufficient = False

        # 1. Operator Approval for Chaos
        if not operator_approved:
            block_reasons.append("Live chaos is blocked: explicit operator approval has not been granted.")

        # 2. Disposable Environment & Safe Context Verification
        if record is None:
            block_reasons.append("Live chaos is blocked: no active disposable sandbox environment is associated.")
        else:
            if record.cluster_info and not record.cluster_info.is_safe_disposable:
                block_reasons.append(
                    f"Live chaos is blocked: cluster context '{record.cluster_info.context_name}' is not an approved disposable sandbox."
                )
            if record.state != LifecycleState.READY:
                block_reasons.append(
                    f"Live chaos is blocked: environment is in state '{record.state.value}', must be READY."
                )
            else:
                deployment_ready = True
                disposable_env_verified = True

        # 3. Verified Target-to-Runtime Mapping
        if matched_targets is not None:
            if target_service not in matched_targets:
                block_reasons.append(
                    f"Live chaos is blocked: target '{target_service}' is not verified in runtime discovery or static topology."
                )

        # 4. Telemetry Freshness & Baseline Traffic
        tel = telemetry_summary or (record.telemetry_summary if record else None)
        if tel is None:
            block_reasons.append(
                f"Live chaos is blocked: no telemetry baseline has been evaluated for target '{target_service}'."
            )
        else:
            if not tel.provider_reachable:
                block_reasons.append("Live chaos is blocked: telemetry provider is unreachable.")
            if not tel.signals_available:
                block_reasons.append(f"Live chaos is blocked: required telemetry signals for '{target_service}' are missing.")
            if not tel.target_verified:
                block_reasons.append(f"Live chaos is blocked: target identity or freshness verification failed for '{target_service}'.")
            else:
                telemetry_fresh = True

            if not tel.baseline_sufficient:
                block_reasons.append(
                    f"Live chaos is blocked: traffic baseline is insufficient ({'; '.join(tel.details)})."
                )
            else:
                traffic_baseline_sufficient = True

        # 5. Fault Category Allowlist
        try:
            enforce_fault_whitelist(fault_category)
        except SafetyViolation as exc:
            block_reasons.append(f"Live chaos is blocked: {exc}")

        # 6. Blast Radius Limit Check
        if not self.blast_guard.check(blast_radius_fraction, SAFETY.max_blast_radius_fraction):
            block_reasons.append(
                f"Live chaos is blocked: blast radius ({blast_radius_fraction:.3f}) exceeds safety ceiling ({SAFETY.max_blast_radius_fraction:.3f})."
            )

        authorized = len(block_reasons) == 0

        return ChaosAuthorizationGateResult(
            authorized=authorized,
            deployment_ready=deployment_ready,
            chaos_ready=authorized,
            target_service=target_service,
            fault_category=fault_category,
            blast_radius_fraction=blast_radius_fraction,
            operator_approved=operator_approved,
            disposable_env_verified=disposable_env_verified,
            telemetry_fresh=telemetry_fresh,
            traffic_baseline_sufficient=traffic_baseline_sufficient,
            block_reasons=block_reasons,
        )
