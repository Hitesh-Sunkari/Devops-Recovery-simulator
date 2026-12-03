"""
Runtime Adapters (Phase 3.1).

Defines an abstract RuntimeAdapter interface and concrete implementations:
  - KubernetesRuntimeAdapter
  - DockerComposeRuntimeAdapter
  - ProcessRuntimeAdapter

Enforces:
  - Explicit reporting of supported vs unsupported capabilities
  - Reporting of missing prerequisites
  - Strict prohibition of automatic deployment or unverified live chaos
  - Non-Kubernetes repositories are recognized without assuming Kubernetes
"""
from __future__ import annotations

import abc
import logging
import shutil
import subprocess
from typing import Dict, List, Optional

from src.onboarding.models import AdapterReadiness, RepositoryCapabilities, RuntimeType
from src.state.schemas import FaultCategory, RemediationCategory

logger = logging.getLogger("onboarding.runtime_adapter")


class RuntimeAdapter(abc.ABC):
    """Abstract base class for infrastructure runtime adapters."""

    @property
    @abc.abstractmethod
    def adapter_name(self) -> str:
        """Human-readable name of the adapter."""
        pass

    @property
    @abc.abstractmethod
    def runtime_type(self) -> RuntimeType:
        """Categorical runtime type."""
        pass

    @abc.abstractmethod
    def check_readiness(
        self,
        capabilities: Optional[RepositoryCapabilities] = None,
        target_namespace: Optional[str] = None,
    ) -> AdapterReadiness:
        """Inspect active host/cluster environment and report readiness."""
        pass

    @abc.abstractmethod
    def get_supported_fault_categories(self) -> List[str]:
        """List fault categories this runtime adapter can physically induce."""
        pass

    @abc.abstractmethod
    def get_supported_remediations(self) -> List[str]:
        """List recovery categories this runtime adapter can execute."""
        pass


class KubernetesRuntimeAdapter(RuntimeAdapter):
    """Adapter for Kubernetes clusters (e.g. Kind, Minikube, GKE, EKS) with Chaos Mesh."""

    @property
    def adapter_name(self) -> str:
        return "Kubernetes Cluster Adapter"

    @property
    def runtime_type(self) -> RuntimeType:
        return RuntimeType.KUBERNETES

    def get_supported_fault_categories(self) -> List[str]:
        return [
            FaultCategory.POD_TERMINATION.value,
            FaultCategory.NETWORK_LATENCY.value,
            FaultCategory.RESOURCE_EXHAUSTION.value,
            FaultCategory.PACKET_LOSS.value,
            FaultCategory.CONFIGURATION_DRIFT.value,
            FaultCategory.EMERGENT.value,
        ]

    def get_supported_remediations(self) -> List[str]:
        return [
            RemediationCategory.RESTART_BASED.value,
            RemediationCategory.CONFIGURATION_BASED.value,
            RemediationCategory.HORIZONTAL_SCALING.value,
            RemediationCategory.DYNAMIC.value,
        ]

    def check_readiness(
        self,
        capabilities: Optional[RepositoryCapabilities] = None,
        target_namespace: Optional[str] = None,
    ) -> AdapterReadiness:
        caps = capabilities or RepositoryCapabilities()
        ns = target_namespace or "chaos-demo"
        missing_prereqs: List[str] = []
        unsupported_reasons: List[str] = []

        # 1. Check kubectl binary
        kubectl_path = shutil.which("kubectl")
        if not kubectl_path:
            missing_prereqs.append("kubectl CLI tool is not installed or not in PATH.")

        # 2. Check cluster connectivity via Python client
        cluster_connected = False
        node_count = 0
        try:
            from src.tools.kubernetes_tools import load_kube_clients
            core_v1, _ = load_kube_clients()
            nodes = core_v1.list_node(_request_timeout=(1.0, 1.0)).items
            node_count = len(nodes)
            cluster_connected = node_count > 0
        except Exception as exc:
            unsupported_reasons.append(f"Kubernetes cluster connection check failed: {exc}")

        if not cluster_connected and kubectl_path:
            unsupported_reasons.append("Kubernetes cluster has 0 active nodes or API server is unreachable.")

        # 3. Check if repository has Kubernetes manifests
        if not caps.has_k8s_support:
            unsupported_reasons.append(
                "Repository does not contain Kubernetes manifests (deployments, services, or Helm charts)."
            )

        is_ready = bool(cluster_connected and node_count > 0 and caps.has_k8s_support)
        live_chaos_permitted = is_ready  # Still requires verified telemetry before run

        return AdapterReadiness(
            adapter_name=self.adapter_name,
            runtime_type=self.runtime_type,
            is_ready=is_ready,
            environment_connected=cluster_connected,
            active_nodes=node_count,
            namespace_or_context=ns,
            supported_fault_categories=self.get_supported_fault_categories(),
            supported_remediations=self.get_supported_remediations(),
            missing_prerequisites=missing_prereqs,
            unsupported_reasons=unsupported_reasons,
            live_chaos_permitted=live_chaos_permitted,
        )


class DockerComposeRuntimeAdapter(RuntimeAdapter):
    """Adapter for local Docker Compose application stacks."""

    @property
    def adapter_name(self) -> str:
        return "Docker Compose Adapter"

    @property
    def runtime_type(self) -> RuntimeType:
        return RuntimeType.DOCKER_COMPOSE

    def get_supported_fault_categories(self) -> List[str]:
        # Compose supports container kill/restart and resource throttling natively
        return [
            FaultCategory.POD_TERMINATION.value,     # docker compose restart/kill
            FaultCategory.RESOURCE_EXHAUSTION.value, # docker update --cpus
        ]

    def get_supported_remediations(self) -> List[str]:
        return [
            RemediationCategory.RESTART_BASED.value,
            RemediationCategory.HORIZONTAL_SCALING.value,
        ]

    def check_readiness(
        self,
        capabilities: Optional[RepositoryCapabilities] = None,
        target_namespace: Optional[str] = None,
    ) -> AdapterReadiness:
        caps = capabilities or RepositoryCapabilities(has_compose_support=True)
        missing_prereqs: List[str] = []
        unsupported_reasons: List[str] = []

        docker_path = shutil.which("docker")
        if not docker_path:
            missing_prereqs.append("docker CLI is not installed or not in PATH.")

        docker_running = False
        if docker_path:
            try:
                res = subprocess.run(
                    ["docker", "info"],
                    capture_output=True,
                    timeout=5,
                    shell=False,
                )
                docker_running = res.returncode == 0
            except Exception:
                docker_running = False

        if not docker_running:
            unsupported_reasons.append("Docker daemon is not running or socket is inaccessible.")

        if not caps.has_compose_support:
            unsupported_reasons.append("Repository does not contain docker-compose.yml or compose.yaml.")

        # Network latency and packet loss require external sidecars (e.g. pumba/tc) in Compose
        unsupported_reasons.append(
            "Kernel netem faults (network_latency, packet_loss) are not supported on standard Docker Compose without Chaos sidecars."
        )

        is_ready = bool(docker_running and capabilities.has_compose_support)

        return AdapterReadiness(
            adapter_name=self.adapter_name,
            runtime_type=self.runtime_type,
            is_ready=is_ready,
            environment_connected=docker_running,
            active_nodes=1 if docker_running else 0,
            namespace_or_context="local_docker",
            supported_fault_categories=self.get_supported_fault_categories(),
            supported_remediations=self.get_supported_remediations(),
            missing_prerequisites=missing_prereqs,
            unsupported_reasons=unsupported_reasons,
            live_chaos_permitted=False,  # Phase 3.1 safely fences live execution to Kubernetes
        )


class ProcessRuntimeAdapter(RuntimeAdapter):
    """Adapter for bare process/standalone applications (fallback)."""

    @property
    def adapter_name(self) -> str:
        return "Standalone Process Adapter"

    @property
    def runtime_type(self) -> RuntimeType:
        return RuntimeType.PROCESS

    def get_supported_fault_categories(self) -> List[str]:
        return [FaultCategory.POD_TERMINATION.value]  # SIGTERM / process kill

    def get_supported_remediations(self) -> List[str]:
        return [RemediationCategory.RESTART_BASED.value]

    def check_readiness(
        self,
        capabilities: Optional[RepositoryCapabilities] = None,
        target_namespace: Optional[str] = None,
    ) -> AdapterReadiness:
        return AdapterReadiness(
            adapter_name=self.adapter_name,
            runtime_type=self.runtime_type,
            is_ready=True,
            environment_connected=True,
            active_nodes=1,
            namespace_or_context="host_os",
            supported_fault_categories=self.get_supported_fault_categories(),
            supported_remediations=self.get_supported_remediations(),
            missing_prerequisites=[],
            unsupported_reasons=[
                "Process-level isolation cannot simulate network partitions or cgroup exhaustion safely.",
                "Live fault injection is restricted to sandboxed container environments.",
            ],
            live_chaos_permitted=False,
        )


def select_runtime_adapter(
    capabilities: Optional[RepositoryCapabilities] = None,
    repo_root: Optional[Path | str] = None,
) -> RuntimeAdapter:
    """
    Select the appropriate runtime adapter based on repository manifests.

    Prioritizes:
      1. Kubernetes if Kubernetes/Helm/Kustomize manifests are present.
      2. Docker Compose if compose manifests are present.
      3. Standalone Process adapter as fallback.
    """
    caps = capabilities or RepositoryCapabilities()
    if caps.has_k8s_support:
        return KubernetesRuntimeAdapter()
    if caps.has_compose_support:
        return DockerComposeRuntimeAdapter()
    return ProcessRuntimeAdapter()
