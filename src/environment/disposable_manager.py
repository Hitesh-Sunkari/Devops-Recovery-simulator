"""
Disposable Environment Lifecycle Manager (Phase 3.3).

Implements the tracked FSM:
  REQUESTED -> APPROVED -> PROVISIONING -> DEPLOYING -> TELEMETRY_CHECK -> READY
  or FAILED -> CLEANUP_PENDING -> CLEANED.

Enforces:
  - ResourceQuotas and LimitRanges on the sandbox namespace
  - Strict ownership tagging (chaos.devops.io/run-id)
  - Safe rollback upon deployment failure
  - Ownership-isolated cleanup: never deletes a namespace without verified run-id ownership
  - Detection of remaining/orphaned resources
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from kubernetes import client as k8s_client
from kubernetes.client.rest import ApiException

from src.environment.models import (
    DisposableEnvironmentRecord,
    LifecycleState,
    ManifestValidationResult,
    SafetyBudget,
)
from src.environment.manifest_sanitizer import ManifestSanitizer
from src.environment.telemetry_bootstrap import TelemetryBootstrapper

logger = logging.getLogger("environment.disposable_manager")


class DisposableEnvironmentManager:
    """Manages the full lifecycle of disposable Kubernetes environments."""

    def __init__(
        self,
        core_v1: Optional[Any] = None,
        apps_v1: Optional[Any] = None,
        budget: Optional[SafetyBudget] = None,
        kubeconfig_path: Optional[str] = None,
        context: Optional[str] = None,
    ):
        self.core_v1 = core_v1
        self.apps_v1 = apps_v1
        self.budget = budget or SafetyBudget()
        self.kubeconfig_path = kubeconfig_path
        self.context = context
        self.sanitizer = ManifestSanitizer(self.budget)
        self.telemetry_bootstrapper = TelemetryBootstrapper()
        self._active_records: Dict[str, DisposableEnvironmentRecord] = {}

    def _ensure_clients(self) -> None:
        if self.core_v1 is None or self.apps_v1 is None:
            try:
                from src.tools.kubernetes_tools import load_kube_clients
                c1, a1 = load_kube_clients(kubeconfig_path=self.kubeconfig_path, context=self.context)
                if self.core_v1 is None:
                    self.core_v1 = c1
                if self.apps_v1 is None:
                    self.apps_v1 = a1
            except Exception as e:
                logger.warning("Could not load kubernetes clients: %s", e)

    def get_record(self, run_id: str) -> Optional[DisposableEnvironmentRecord]:
        return self._active_records.get(run_id)

    def provision_namespace(
        self,
        record: DisposableEnvironmentRecord,
    ) -> Tuple[bool, str]:
        """
        Transitions from APPROVED to PROVISIONING.
        Creates the isolated sandbox namespace with ResourceQuota and LimitRange.
        """
        if record.state != LifecycleState.APPROVED:
            return False, f"Cannot provision: environment is in state '{record.state.value}', expected APPROVED."

        record.transition(LifecycleState.PROVISIONING)
        self._ensure_clients()
        ns_name = record.namespace

        try:
            # 1. Create Namespace
            ns_body = {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {
                    "name": ns_name,
                    "labels": {
                        "app.kubernetes.io/managed-by": "devops-recovery-simulator",
                        "chaos.devops.io/run-id": record.run_id,
                        "chaos.devops.io/ephemeral": "true",
                    },
                },
            }
            self.core_v1.create_namespace(body=ns_body)
            record.owned_resources.append({"kind": "Namespace", "name": ns_name, "namespace": ""})

            # 2. Create ResourceQuota
            quota_body = {
                "apiVersion": "v1",
                "kind": "ResourceQuota",
                "metadata": {
                    "name": f"{ns_name}-quota",
                    "namespace": ns_name,
                    "labels": {
                        "app.kubernetes.io/managed-by": "devops-recovery-simulator",
                        "chaos.devops.io/run-id": record.run_id,
                    },
                },
                "spec": {
                    "hard": {
                        "requests.cpu": f"{self.budget.max_cpu_cores}",
                        "requests.memory": f"{int(self.budget.max_memory_gib)}Gi",
                        "limits.cpu": f"{self.budget.max_cpu_cores * 1.5}",
                        "limits.memory": f"{int(self.budget.max_memory_gib * 1.5)}Gi",
                        "pods": f"{self.budget.max_pods}",
                    }
                },
            }
            self.core_v1.create_namespaced_resource_quota(namespace=ns_name, body=quota_body)
            record.owned_resources.append({"kind": "ResourceQuota", "name": f"{ns_name}-quota", "namespace": ns_name})

            # 3. Create LimitRange
            limit_range_body = {
                "apiVersion": "v1",
                "kind": "LimitRange",
                "metadata": {
                    "name": f"{ns_name}-limits",
                    "namespace": ns_name,
                    "labels": {
                        "app.kubernetes.io/managed-by": "devops-recovery-simulator",
                        "chaos.devops.io/run-id": record.run_id,
                    },
                },
                "spec": {
                    "limits": [
                        {
                            "type": "Container",
                            "default": {"cpu": "500m", "memory": "512Mi"},
                            "defaultRequest": {"cpu": "100m", "memory": "128Mi"},
                        }
                    ]
                },
            }
            self.core_v1.create_namespaced_limit_range(namespace=ns_name, body=limit_range_body)
            record.owned_resources.append({"kind": "LimitRange", "name": f"{ns_name}-limits", "namespace": ns_name})

            self._active_records[record.run_id] = record
            return True, f"Namespace '{ns_name}' successfully provisioned with ResourceQuota and LimitRange."

        except Exception as exc:
            record.transition(LifecycleState.FAILED, reason=f"Provisioning failed: {exc}")
            self.cleanup_environment(record)
            return False, f"Namespace provisioning failed: {exc}"

    def deploy_manifests(
        self,
        record: DisposableEnvironmentRecord,
        manifest_yaml: str,
        dry_run_first: bool = True,
    ) -> Tuple[bool, str]:
        """
        Transitions to DEPLOYING and applies sanitized manifests.
        If validation or deployment fails, triggers safe rollback.
        """
        if record.state != LifecycleState.PROVISIONING:
            return False, f"Cannot deploy: environment state is '{record.state.value}', expected PROVISIONING."

        record.transition(LifecycleState.DEPLOYING)
        self._ensure_clients()

        # Sanitize and validate manifests
        val_res = self.sanitizer.sanitize_and_validate(manifest_yaml, record.namespace)
        if not val_res.is_safe:
            msg = f"Manifest rejected by security policy: {'; '.join(val_res.violations)}"
            record.transition(LifecycleState.FAILED, reason=msg)
            self.cleanup_environment(record)
            return False, msg

        applied_resources: List[Dict[str, str]] = []

        try:
            for doc in val_res.accepted_resources:
                kind = doc.get("kind")
                name = doc.get("metadata", {}).get("name")
                ns = record.namespace

                # Ensure ownership label is attached
                if "labels" not in doc["metadata"]:
                    doc["metadata"]["labels"] = {}
                doc["metadata"]["labels"]["chaos.devops.io/run-id"] = record.run_id

                if kind == "Deployment":
                    if dry_run_first:
                        self.apps_v1.create_namespaced_deployment(namespace=ns, body=doc, dry_run="All")
                    self.apps_v1.create_namespaced_deployment(namespace=ns, body=doc)
                    applied_resources.append({"kind": "Deployment", "name": name, "namespace": ns})
                elif kind == "Service":
                    if dry_run_first:
                        self.core_v1.create_namespaced_service(namespace=ns, body=doc, dry_run="All")
                    self.core_v1.create_namespaced_service(namespace=ns, body=doc)
                    applied_resources.append({"kind": "Service", "name": name, "namespace": ns})
                elif kind == "ConfigMap":
                    self.core_v1.create_namespaced_config_map(namespace=ns, body=doc)
                    applied_resources.append({"kind": "ConfigMap", "name": name, "namespace": ns})
                elif kind == "Secret":
                    self.core_v1.create_namespaced_secret(namespace=ns, body=doc)
                    applied_resources.append({"kind": "Secret", "name": name, "namespace": ns})
                elif kind == "StatefulSet":
                    self.apps_v1.create_namespaced_stateful_set(namespace=ns, body=doc)
                    applied_resources.append({"kind": "StatefulSet", "name": name, "namespace": ns})

            record.owned_resources.extend(applied_resources)
            record.transition(LifecycleState.TELEMETRY_CHECK)
            return True, f"Successfully deployed {len(applied_resources)} workload resources into '{record.namespace}'."

        except Exception as exc:
            msg = f"Deployment execution failed: {exc}"
            record.transition(LifecycleState.FAILED, reason=msg)
            self.cleanup_environment(record)
            return False, msg

    def verify_telemetry(
        self,
        record: DisposableEnvironmentRecord,
        target_service: str,
        traffic_generator_enabled: bool = False,
    ) -> Tuple[bool, str]:
        """
        Transitions to READY (or FAILED) after evaluating telemetry baseline.
        """
        if record.state != LifecycleState.TELEMETRY_CHECK:
            return False, f"Cannot verify telemetry: state is '{record.state.value}', expected TELEMETRY_CHECK."

        summary = self.telemetry_bootstrapper.verify_baseline(
            target_service=target_service,
            namespace=record.namespace,
            traffic_generator_enabled=traffic_generator_enabled,
        )
        record.telemetry_summary = summary

        # Deployment succeeded, but live chaos readiness depends on baseline sufficiency
        if summary.baseline_sufficient and summary.target_verified:
            record.transition(LifecycleState.READY)
            return True, f"Environment and telemetry are READY for target '{target_service}'."
        else:
            # Telemetry is incomplete, but deployment itself is intact
            record.transition(LifecycleState.READY, reason="Deployment ready; telemetry incomplete (live chaos gated)")
            return True, f"Deployment ready in '{record.namespace}', but live chaos is BLOCKED: {'; '.join(summary.details)}"

    def cleanup_environment(
        self,
        record: DisposableEnvironmentRecord,
    ) -> Tuple[bool, str]:
        """
        Safely deletes only resources demonstrably owned by this run_id.
        Never deletes a namespace without verifying the ownership label.
        """
        record.transition(LifecycleState.CLEANUP_PENDING)
        self._ensure_clients()
        ns_name = record.namespace
        run_id = record.run_id

        errors: List[str] = []

        try:
            # 1. Verify namespace ownership label before deletion
            try:
                ns_obj = self.core_v1.read_namespace(name=ns_name)
                ns_labels = getattr(ns_obj.metadata, "labels", {}) or {}
                owner_run_id = ns_labels.get("chaos.devops.io/run-id")
                if owner_run_id != run_id:
                    msg = (
                        f"Refusing to delete namespace '{ns_name}': ownership label "
                        f"chaos.devops.io/run-id='{owner_run_id}' does not match run_id='{run_id}'."
                    )
                    logger.error(msg)
                    record.transition(LifecycleState.FAILED, reason=msg)
                    return False, msg
            except ApiException as e:
                if e.status == 404:
                    record.cleanup_verified = True
                    record.transition(LifecycleState.CLEANED)
                    return True, f"Namespace '{ns_name}' already removed."
                raise

            # 2. Delete namespace
            self.core_v1.delete_namespace(name=ns_name)
            record.cleanup_verified = True
            record.transition(LifecycleState.CLEANED)
            logger.info("Successfully initiated deletion of owned sandbox namespace '%s'", ns_name)
            return True, f"Sandbox environment '{ns_name}' successfully cleaned up."

        except Exception as exc:
            msg = f"Cleanup failed: {exc}"
            errors.append(msg)
            record.failure_reason = msg
            logger.exception("Failed to clean up sandbox environment '%s'", ns_name)
            return False, msg

    def detect_orphaned_sandboxes(self) -> List[Dict[str, Any]]:
        """
        Discovers namespaces matching sandbox prefix and reports ownership metadata.
        Safe discovery: does NOT delete unverified namespaces.
        """
        self._ensure_clients()
        orphans: List[Dict[str, Any]] = []
        try:
            ns_list = self.core_v1.list_namespace().items
            for ns in ns_list:
                name = ns.metadata.name
                if name.startswith(self.budget.allowed_namespace_prefix):
                    labels = ns.metadata.labels or {}
                    run_id = labels.get("chaos.devops.io/run-id", "unknown")
                    is_active = run_id in self._active_records
                    orphans.append({
                        "namespace": name,
                        "run_id": run_id,
                        "managed_by": labels.get("app.kubernetes.io/managed-by", "unknown"),
                        "is_active_session": is_active,
                        "created_at": str(ns.metadata.creation_timestamp),
                    })
        except Exception as exc:
            logger.error("Failed to query orphaned sandboxes: %s", exc)
        return orphans
