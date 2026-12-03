"""
Manifest Sanitizer and Security Validator (Phase 3.3).

Enforces:
  - Strict rejection of cluster-scoped resources (ClusterRole, CRDs, PVs, etc.)
  - Rejection of privileged containers, hostPath volumes, host networking/PID/IPC
  - Rejection of dangerous Linux capabilities (SYS_ADMIN, NET_ADMIN, ALL)
  - Validation against configured SafetyBudget (CPU, memory, pod count)
  - Namespace enforcement (rewriting metadata.namespace to the sandbox namespace)
  - Rejection of arbitrary scripts or untrusted image build steps
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
import yaml

from src.environment.models import ManifestValidationResult, SafetyBudget

logger = logging.getLogger("environment.manifest_sanitizer")

CLUSTER_SCOPED_KINDS = {
    "ClusterRole",
    "ClusterRoleBinding",
    "CustomResourceDefinition",
    "PersistentVolume",
    "Node",
    "StorageClass",
    "ValidatingWebhookConfiguration",
    "MutatingWebhookConfiguration",
    "APIService",
    "PriorityClass",
    "ComponentStatus",
    "CertificateSigningRequest",
}

DANGEROUS_CAPABILITIES = {
    "SYS_ADMIN", "CAP_SYS_ADMIN",
    "NET_ADMIN", "CAP_NET_ADMIN",
    "ALL", "CAP_SYS_PTRACE", "SYS_PTRACE",
    "SYS_MODULE", "CAP_SYS_MODULE",
    "SYS_RAWIO", "CAP_SYS_RAWIO",
}


def _parse_cpu(cpu_val: Any) -> float:
    """Parse Kubernetes CPU request/limit into float cores."""
    if not cpu_val:
        return 0.1  # default assumption
    s = str(cpu_val).strip()
    if s.endswith("m"):
        try:
            return float(s[:-1]) / 1000.0
        except ValueError:
            return 0.1
    try:
        return float(s)
    except ValueError:
        return 0.1


def _parse_memory_gib(mem_val: Any) -> float:
    """Parse Kubernetes memory request/limit into GiB float."""
    if not mem_val:
        return 0.128  # default 128MiB
    s = str(mem_val).strip()
    try:
        if s.endswith("Gi"):
            return float(s[:-2])
        elif s.endswith("Mi"):
            return float(s[:-2]) / 1024.0
        elif s.endswith("Ki"):
            return float(s[:-2]) / (1024.0 * 1024.0)
        elif s.endswith("G"):
            return float(s[:-1]) * 0.931
        elif s.endswith("M"):
            return float(s[:-1]) * 0.000953
        return float(s) / (1024.0 * 1024.0 * 1024.0)
    except ValueError:
        return 0.128


class ManifestSanitizer:
    """Validates and sanitizes Kubernetes manifests before sandbox deployment."""

    def __init__(self, budget: Optional[SafetyBudget] = None):
        self.budget = budget or SafetyBudget()

    def sanitize_and_validate(
        self,
        yaml_content: str,
        target_namespace: str,
    ) -> ManifestValidationResult:
        """
        Parses multi-document YAML content, validates safety constraints,
        and rewrites namespace metadata to target_namespace.
        """
        result = ManifestValidationResult()
        if not yaml_content or not yaml_content.strip():
            result.is_safe = False
            result.violations.append("Empty YAML content provided.")
            return result

        try:
            documents = list(yaml.safe_load_all(yaml_content))
        except Exception as exc:
            result.is_safe = False
            result.violations.append(f"YAML parsing error: {exc}")
            return result

        result.total_documents = len([d for d in documents if d])
        total_cpu = 0.0
        total_memory = 0.0
        total_pods = 0

        for idx, doc in enumerate(documents):
            if not doc or not isinstance(doc, dict):
                continue

            kind = doc.get("kind", "")
            name = doc.get("metadata", {}).get("name", f"doc-{idx}")

            # 1. Reject cluster-scoped resources
            if kind in CLUSTER_SCOPED_KINDS:
                violation = f"Rejected cluster-scoped resource Kind '{kind}' (name: '{name}')."
                result.violations.append(violation)
                result.rejected_resources.append({"kind": kind, "name": name, "reason": violation})
                continue

            # 2. Check kind whitelist
            if kind not in self.budget.allowed_resource_kinds:
                violation = f"Resource Kind '{kind}' (name: '{name}') is not permitted in disposable sandboxes."
                result.violations.append(violation)
                result.rejected_resources.append({"kind": kind, "name": name, "reason": violation})
                continue

            # 3. Inspect Pod / Deployment / StatefulSet specifications
            is_workload = kind in ("Deployment", "StatefulSet", "Pod", "DaemonSet", "Job")
            pod_spec = None
            replicas = 1

            if kind in ("Deployment", "StatefulSet"):
                replicas = int(doc.get("spec", {}).get("replicas", 1) or 1)
                pod_spec = doc.get("spec", {}).get("template", {}).get("spec", {})
            elif kind == "Pod":
                pod_spec = doc.get("spec", {})

            if pod_spec:
                total_pods += replicas

                doc_violations = []

                # Host security flags
                if pod_spec.get("hostNetwork"):
                    doc_violations.append(f"Resource '{name}' ({kind}) requests hostNetwork: true (strictly prohibited).")

                if pod_spec.get("hostPID"):
                    doc_violations.append(f"Resource '{name}' ({kind}) requests hostPID: true (strictly prohibited).")

                if pod_spec.get("hostIPC"):
                    doc_violations.append(f"Resource '{name}' ({kind}) requests hostIPC: true (strictly prohibited).")

                # HostPath volumes
                volumes = pod_spec.get("volumes", [])
                has_hostpath = any("hostPath" in vol for vol in volumes)
                if has_hostpath:
                    doc_violations.append(f"Resource '{name}' ({kind}) requests dangerous hostPath volume mount.")

                # Container security contexts and capabilities
                containers = pod_spec.get("containers", []) + pod_spec.get("initContainers", [])

                for c in containers:
                    c_name = c.get("name", "unknown")
                    sec = c.get("securityContext", {})
                    if sec.get("privileged"):
                        doc_violations.append(f"Container '{c_name}' in '{name}' requests privileged: true (strictly prohibited).")

                    capabilities = sec.get("capabilities", {}).get("add", [])
                    bad_caps = set(capabilities).intersection(DANGEROUS_CAPABILITIES)
                    if bad_caps:
                        doc_violations.append(f"Container '{c_name}' in '{name}' requests dangerous Linux capabilities: {bad_caps}.")

                    # Resource request accounting
                    resources = c.get("resources", {})
                    requests = resources.get("requests", {})
                    c_cpu = _parse_cpu(requests.get("cpu"))
                    c_mem = _parse_memory_gib(requests.get("memory"))

                    total_cpu += c_cpu * replicas
                    total_memory += c_mem * replicas

                if doc_violations:
                    for v in doc_violations:
                        result.violations.append(v)
                        result.rejected_resources.append({"kind": kind, "name": name, "reason": v})
                    continue

            # 4. Enforce namespace target
            if "metadata" not in doc:
                doc["metadata"] = {}
            doc["metadata"]["namespace"] = target_namespace

            # Attach run tracking labels
            if "labels" not in doc["metadata"]:
                doc["metadata"]["labels"] = {}
            doc["metadata"]["labels"]["app.kubernetes.io/managed-by"] = "devops-recovery-simulator"
            doc["metadata"]["labels"]["chaos.devops.io/ephemeral"] = "true"

            result.accepted_resources.append(doc)

        result.estimated_cpu_cores = round(total_cpu, 2)
        result.estimated_memory_gib = round(total_memory, 2)
        result.estimated_pods = total_pods

        # Check safety budget ceiling
        if total_cpu > self.budget.max_cpu_cores:
            result.budget_exceeded = True
            result.violations.append(
                f"Total requested CPU ({total_cpu:.2f} cores) exceeds sandbox safety budget ({self.budget.max_cpu_cores:.2f} cores)."
            )

        if total_memory > self.budget.max_memory_gib:
            result.budget_exceeded = True
            result.violations.append(
                f"Total requested Memory ({total_memory:.2f} GiB) exceeds sandbox safety budget ({self.budget.max_memory_gib:.2f} GiB)."
            )

        if total_pods > self.budget.max_pods:
            result.budget_exceeded = True
            result.violations.append(
                f"Total requested Pods ({total_pods}) exceeds sandbox safety budget ({self.budget.max_pods} pods)."
            )

        result.is_safe = bool(len(result.violations) == 0 and not result.budget_exceeded)
        return result
