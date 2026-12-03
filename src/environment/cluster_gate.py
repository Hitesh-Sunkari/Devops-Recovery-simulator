"""
Cluster Identity and Operator Approval Gate (Phase 3.3).

Enforces:
  - Explicit operator action before any resource creation
  - Cluster context verification (rejects production / unapproved contexts)
  - Pre-flight permission verification without granting cluster-admin
  - Unique namespace identifier generation (chaos-sandbox-<run-id>)
  - Audit logging of approval, operator identity, timestamp, and intended scope
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from src.environment.models import (
    ClusterContextInfo,
    DisposableEnvironmentRecord,
    LifecycleState,
    SafetyBudget,
)

logger = logging.getLogger("environment.cluster_gate")


class ClusterGate:
    """Verifies cluster identity and enforces operator authorization."""

    def __init__(self, budget: Optional[SafetyBudget] = None):
        self.budget = budget or SafetyBudget()

    def inspect_current_context(
        self,
        core_v1: Optional[Any] = None,
        custom_context: Optional[str] = None,
    ) -> ClusterContextInfo:
        """
        Inspect current Kubernetes context from kubeconfig or in-cluster config.
        Checks context safety, cluster name, and API endpoint.
        """
        from kubernetes import config as k8s_config
        from kubernetes.client.rest import ApiException

        context_name = "unknown"
        cluster_name = "unknown"
        server_endpoint = "unknown"

        try:
            contexts, active = k8s_config.list_kube_config_contexts()
            if custom_context:
                matched = [c for c in contexts if c.get("name") == custom_context]
                current = matched[0] if matched else {"name": custom_context, "context": {"cluster": custom_context}}
            else:
                current = active or (contexts[0] if contexts else {})
            context_name = current.get("name", custom_context or "unknown")
            context_dict = current.get("context", {})
            cluster_name = context_dict.get("cluster", context_name)
        except Exception:
            # In-cluster or fallback
            context_name = custom_context or "in-cluster"
            cluster_name = custom_context or "in-cluster"

        # Check production pattern rejection
        is_safe = True
        rejection_reason = None
        lower_context = context_name.lower()
        lower_cluster = cluster_name.lower()

        for pat in self.budget.disallowed_context_patterns:
            if re.search(r"\b" + re.escape(pat) + r"\b", lower_context) or pat in lower_context or pat in lower_cluster:
                is_safe = False
                rejection_reason = (
                    f"Context '{context_name}' or cluster '{cluster_name}' matches "
                    f"disallowed pattern '{pat}'. Automated or sandboxed deployment into "
                    f"production/live clusters is strictly prohibited."
                )
                break

        # Check reachable API endpoint and permissions if core_v1 is provided
        permissions_ok = False
        supported_apis: List[str] = []
        if core_v1:
            try:
                # Test basic API server reachability via list_namespace or get_api_resources
                api_client = getattr(core_v1, "api_client", None)
                if api_client and hasattr(api_client, "configuration"):
                    server_endpoint = api_client.configuration.host or "configured_api_server"
                else:
                    server_endpoint = "configured_api_server"

                # Check read permission
                core_v1.list_namespace(_request_timeout=(1.0, 1.0))
                permissions_ok = True
                supported_apis.append("core/v1")
            except Exception as exc:
                permissions_ok = False
                if is_safe:
                    rejection_reason = f"Cluster API server check failed: {exc}"

        return ClusterContextInfo(
            context_name=context_name,
            cluster_name=cluster_name,
            api_endpoint=server_endpoint,
            is_safe_disposable=bool(is_safe and rejection_reason is None),
            rejection_reason=rejection_reason,
            permissions_verified=permissions_ok,
            supported_apis=supported_apis,
        )

    def request_approval(
        self,
        repo_url: str,
        repo_commit: str,
        context_info: ClusterContextInfo,
        operator_identity: str,
        operator_notes: str = "",
    ) -> Tuple[bool, Optional[DisposableEnvironmentRecord], str]:
        """
        Validates operator approval request.
        Must explicitly reject production/unapproved contexts or missing operator identity.
        """
        if not operator_identity or not operator_identity.strip():
            return False, None, "Operator approval rejected: operator_identity is required."

        if not context_info.is_safe_disposable:
            return False, None, f"Operator approval rejected: {context_info.rejection_reason}"

        run_id = uuid.uuid4().hex[:8]
        namespace = f"{self.budget.allowed_namespace_prefix}{run_id}"

        record = DisposableEnvironmentRecord(
            run_id=run_id,
            namespace=namespace,
            state=LifecycleState.APPROVED,
            cluster_info=context_info,
            repo_url=repo_url,
            repo_commit=repo_commit,
            safety_budget=self.budget,
            operator_identity=operator_identity.strip(),
            operator_notes=operator_notes,
            approved_at=datetime.now(timezone.utc).isoformat(),
        )

        logger.info(
            "Operator '%s' approved disposable sandbox run '%s' for namespace '%s' on cluster '%s' (%s)",
            operator_identity, run_id, namespace, context_info.cluster_name, context_info.context_name
        )
        return True, record, "Operator approval granted and audited."
