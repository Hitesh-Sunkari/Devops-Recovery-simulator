"""
Runtime Inventory Discovery (Phase 3.2).

Performs read-only inspection of Kubernetes clusters and local Docker daemons:
  - Discovers namespaces, Deployments, StatefulSets, Services, Pods, and replica readiness.
  - Discovers running Docker containers, image tags, labels, networks, and health status.
  - Validates required Chaos Mesh CRDs (podchaos, networkchaos, stresschaos) via read-only API calls.
  - Separately reports API connectivity, inaccessible namespaces, and missing prerequisites.
  - Distinguishes runtime workloads from static declarations in repo files.

INVARIANTS:
  - STRICTLY READ-ONLY. Never executes repository code, scripts, image builds, or resource mutations.
  - Safe error containment for disconnected environments, 403 Forbidden permissions, and timeouts.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from kubernetes.client.rest import ApiException

from src.config import CHAOS_MESH, K8S
from src.onboarding.models import (
    DockerContainerSummary,
    KubernetesResourceSummary,
    RuntimeInventory,
    RuntimeType,
)

logger = logging.getLogger("onboarding.runtime_inventory")


class KubernetesInventoryProber:
    """Read-only discovery of Kubernetes cluster workloads, namespaces, and Chaos Mesh CRDs."""

    def __init__(
        self,
        core_v1=None,
        apps_v1=None,
        custom_api=None,
        target_namespace: Optional[str] = None,
    ) -> None:
        self._core_v1 = core_v1
        self._apps_v1 = apps_v1
        self._custom_api = custom_api
        self.target_namespace = target_namespace or K8S.namespace

    def _ensure_clients(self) -> Tuple[Any, Any, Any]:
        """Lazy load Kubernetes clients if not injected."""
        core_v1 = self._core_v1
        apps_v1 = self._apps_v1
        custom_api = self._custom_api

        if core_v1 is None or apps_v1 is None or custom_api is None:
            try:
                from src.tools.kubernetes_tools import load_kube_clients
                from kubernetes import client as k8s_client
                c1, a1 = load_kube_clients()
                core_v1 = core_v1 or c1
                apps_v1 = apps_v1 or a1
                custom_api = custom_api or k8s_client.CustomObjectsApi()
            except Exception as e:
                logger.debug("Failed loading default Kubernetes clients: %s", e)
        return core_v1, apps_v1, custom_api

    def probe(self, namespaces_to_inspect: Optional[List[str]] = None) -> RuntimeInventory:
        """Execute read-only Kubernetes cluster discovery."""
        core_v1, apps_v1, custom_api = self._ensure_clients()

        if core_v1 is None or apps_v1 is None:
            return RuntimeInventory(
                runtime_type=RuntimeType.KUBERNETES,
                connected=False,
                missing_prerequisites=["Kubernetes Python client or kubeconfig unavailable."],
                errors=["Cluster API connection could not be established."],
            )

        all_namespaces: List[str] = []
        accessible_namespaces: List[str] = []
        inaccessible_namespaces: List[str] = []
        deployments: List[KubernetesResourceSummary] = []
        statefulsets: List[KubernetesResourceSummary] = []
        services: List[KubernetesResourceSummary] = []
        pods_summary: List[Dict[str, Any]] = []
        missing_prereqs: List[str] = []
        errors: List[str] = []

        # 1. Inspect cluster connectivity and namespaces
        cluster_live = False
        try:
            ns_list = core_v1.list_namespace(_request_timeout=(1.0, 1.0))
            all_namespaces = [item.metadata.name for item in ns_list.items]
            cluster_live = True
        except ApiException as e:
            if e.status in (401, 403):
                inaccessible_namespaces.append("cluster-scoped (namespace list forbidden)")
                all_namespaces = [self.target_namespace]
                cluster_live = True
            else:
                return RuntimeInventory(
                    runtime_type=RuntimeType.KUBERNETES,
                    connected=False,
                    errors=[f"Kubernetes API unreachable: {e.reason} ({e.status})"],
                )
        except Exception as exc:
            return RuntimeInventory(
                runtime_type=RuntimeType.KUBERNETES,
                connected=False,
                errors=[f"Kubernetes cluster connection failed: {exc}"],
            )

        if not cluster_live:
            return RuntimeInventory(
                runtime_type=RuntimeType.KUBERNETES,
                connected=False,
                errors=["Kubernetes cluster API is not responding."],
            )

        # Namespaces to inspect: user requested, target namespace, and default
        target_ns_set = set(namespaces_to_inspect or [self.target_namespace])
        if self.target_namespace in all_namespaces:
            target_ns_set.add(self.target_namespace)

        # 2. Inspect workloads in target namespace(s)
        for ns in target_ns_set:
            try:
                # Probe Deployments
                dep_resp = apps_v1.list_namespaced_deployment(namespace=ns, _request_timeout=(1.0, 1.0))
                for dep in dep_resp.items:
                    spec = getattr(dep, "spec", None)
                    status = getattr(dep, "status", None)
                    meta = getattr(dep, "metadata", None)
                    desired = int(getattr(spec, "replicas", 1) or 1)
                    ready = int(getattr(status, "ready_replicas", 0) or 0)
                    labels = dict(getattr(meta, "labels", None) or {})
                    selectors = dict(getattr(getattr(spec, "selector", None), "match_labels", None) or {})
                    deployments.append(KubernetesResourceSummary(
                        name=meta.name,
                        kind="Deployment",
                        namespace=ns,
                        replicas=desired,
                        ready_replicas=ready,
                        labels=labels,
                        selectors=selectors,
                        status=f"{ready}/{desired} ready",
                    ))

                # Probe StatefulSets
                sts_resp = apps_v1.list_namespaced_stateful_set(namespace=ns, _request_timeout=(1.0, 1.0))
                for sts in sts_resp.items:
                    spec = getattr(sts, "spec", None)
                    status = getattr(sts, "status", None)
                    meta = getattr(sts, "metadata", None)
                    desired = int(getattr(spec, "replicas", 1) or 1)
                    ready = int(getattr(status, "ready_replicas", 0) or 0)
                    labels = dict(getattr(meta, "labels", None) or {})
                    selectors = dict(getattr(getattr(spec, "selector", None), "match_labels", None) or {})
                    statefulsets.append(KubernetesResourceSummary(
                        name=meta.name,
                        kind="StatefulSet",
                        namespace=ns,
                        replicas=desired,
                        ready_replicas=ready,
                        labels=labels,
                        selectors=selectors,
                        status=f"{ready}/{desired} ready",
                    ))

                # Probe Services
                svc_resp = core_v1.list_namespaced_service(namespace=ns, _request_timeout=(1.0, 1.0))
                for svc in svc_resp.items:
                    spec = getattr(svc, "spec", None)
                    meta = getattr(svc, "metadata", None)
                    selectors = dict(getattr(spec, "selector", None) or {})
                    labels = dict(getattr(meta, "labels", None) or {})
                    services.append(KubernetesResourceSummary(
                        name=meta.name,
                        kind="Service",
                        namespace=ns,
                        replicas=1,
                        ready_replicas=1,
                        labels=labels,
                        selectors=selectors,
                        status="Active",
                    ))

                # Probe Pods
                pod_resp = core_v1.list_namespaced_pod(namespace=ns, _request_timeout=(1.0, 1.0))
                for p in pod_resp.items:
                    meta = getattr(p, "metadata", None)
                    status = getattr(p, "status", None)
                    phase = getattr(status, "phase", "Unknown")
                    is_ready = any(
                        c.type == "Ready" and c.status == "True"
                        for c in (getattr(status, "conditions", None) or [])
                    )
                    restarts = sum(
                        cs.restart_count for cs in (getattr(status, "container_statuses", None) or [])
                    )
                    pods_summary.append({
                        "name": meta.name,
                        "namespace": ns,
                        "phase": phase,
                        "ready": is_ready,
                        "restart_count": restarts,
                        "labels": dict(getattr(meta, "labels", None) or {}),
                    })

                accessible_namespaces.append(ns)
            except ApiException as e:
                if e.status in (401, 403):
                    inaccessible_namespaces.append(f"{ns} (access forbidden)")
                elif e.status == 404:
                    missing_prereqs.append(f"Target namespace '{ns}' does not exist on cluster.")
                else:
                    errors.append(f"Error querying namespace '{ns}': {e.reason} ({e.status})")
            except Exception as exc:
                errors.append(f"Workload inspection in namespace '{ns}' failed: {exc}")

        # 3. Read-only verification of Chaos Mesh CRDs
        chaos_mesh_installed = False
        detected_crds: List[str] = []
        required_plurals = ["podchaos", "networkchaos", "stresschaos"]

        if custom_api is not None:
            for plural in required_plurals:
                try:
                    # Read-only query for objects (limit=1) to verify CRD registration and read permission
                    custom_api.list_namespaced_custom_object(
                        group=CHAOS_MESH.group,
                        version=CHAOS_MESH.version,
                        namespace=self.target_namespace,
                        plural=plural,
                        limit=1,
                        _request_timeout=(1.5, 1.5),
                    )
                    detected_crds.append(plural)
                except ApiException as e:
                    if e.status == 404:
                        missing_prereqs.append(f"Chaos Mesh CRD '{plural}.{CHAOS_MESH.group}' is not installed.")
                    elif e.status in (401, 403):
                        missing_prereqs.append(f"Permission denied reading Chaos Mesh CRD '{plural}'.")
                    else:
                        logger.debug("CRD check for %s returned %s", plural, e)
                except Exception:
                    pass

            chaos_mesh_installed = len(detected_crds) == len(required_plurals)

        # 4. Check for disposable environment markers
        is_disposable = False
        disposable_notes = ""
        ns_lower = self.target_namespace.lower()
        if any(token in ns_lower for token in ("demo", "test", "staging", "chaos", "sandbox", "tmp")):
            is_disposable = True
            disposable_notes = (
                f"Target namespace '{self.target_namespace}' matches safe/disposable naming conventions. "
                "Automatic production fault isolation active."
            )
        else:
            disposable_notes = (
                f"Target namespace '{self.target_namespace}' does not appear disposable. "
                "Strict approval required before any chaos experiment."
            )

        return RuntimeInventory(
            runtime_type=RuntimeType.KUBERNETES,
            connected=True,
            namespaces=all_namespaces,
            accessible_namespaces=accessible_namespaces,
            inaccessible_namespaces=inaccessible_namespaces,
            deployments=deployments,
            statefulsets=statefulsets,
            services=services,
            pods=pods_summary,
            chaos_mesh_installed=chaos_mesh_installed,
            chaos_mesh_crds=detected_crds,
            permissions_ok=len(inaccessible_namespaces) == 0,
            is_disposable_env=is_disposable,
            disposable_env_notes=disposable_notes,
            missing_prerequisites=missing_prereqs,
            errors=errors,
        )


class DockerInventoryProber:
    """Read-only discovery of local Docker containers, networks, and health status."""

    def __init__(self, docker_cmd: str = "docker") -> None:
        self.docker_cmd = docker_cmd

    def probe(self) -> RuntimeInventory:
        """Execute read-only Docker container discovery via CLI JSON output."""
        docker_path = shutil.which(self.docker_cmd)
        if not docker_path:
            return RuntimeInventory(
                runtime_type=RuntimeType.DOCKER_COMPOSE,
                connected=False,
                missing_prerequisites=["Docker CLI tool is not installed or not in PATH."],
            )

        containers: List[DockerContainerSummary] = []
        errors: List[str] = []

        try:
            # Query running containers using docker ps with JSON format
            cmd = [docker_path, "ps", "--format", "{{json .}}", "--no-trunc"]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=5,
                shell=False,
            )
            if result.returncode != 0:
                return RuntimeInventory(
                    runtime_type=RuntimeType.DOCKER_COMPOSE,
                    connected=False,
                    errors=[f"Docker daemon query failed (exit code {result.returncode}): {result.stderr.strip()}"],
                )

            # Parse each JSON line
            for line in result.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    cdata = json.loads(line)
                    raw_labels = cdata.get("Labels", "")
                    labels_dict: Dict[str, str] = {}
                    if isinstance(raw_labels, str) and raw_labels:
                        for pair in raw_labels.split(","):
                            if "=" in pair:
                                k, v = pair.split("=", 1)
                                labels_dict[k.strip()] = v.strip()
                    elif isinstance(raw_labels, dict):
                        labels_dict = raw_labels

                    networks = [n.strip() for n in cdata.get("Networks", "").split(",") if n.strip()]
                    ports = [p.strip() for p in cdata.get("Ports", "").split(",") if p.strip()]

                    containers.append(DockerContainerSummary(
                        id=str(cdata.get("ID", ""))[:12],
                        name=str(cdata.get("Names", "")).lstrip("/"),
                        image=str(cdata.get("Image", "")),
                        status=str(cdata.get("Status", "")),
                        state=str(cdata.get("State", "")),
                        health=self._parse_health(str(cdata.get("Status", ""))),
                        labels=labels_dict,
                        networks=networks,
                        ports=ports,
                    ))
                except Exception as parse_err:
                    logger.debug("Failed parsing docker container line: %s", parse_err)

        except subprocess.TimeoutExpired:
            return RuntimeInventory(
                runtime_type=RuntimeType.DOCKER_COMPOSE,
                connected=False,
                errors=["Docker CLI query timed out after 5 seconds."],
            )
        except Exception as exc:
            return RuntimeInventory(
                runtime_type=RuntimeType.DOCKER_COMPOSE,
                connected=False,
                errors=[f"Failed inspecting Docker daemon: {exc}"],
            )

        return RuntimeInventory(
            runtime_type=RuntimeType.DOCKER_COMPOSE,
            connected=True,
            containers=containers,
            permissions_ok=True,
            is_disposable_env=True,
            disposable_env_notes="Local Docker container sandbox.",
            errors=errors,
        )

    def _parse_health(self, status_str: str) -> str:
        s = status_str.lower()
        if "healthy" in s and "unhealthy" not in s:
            return "healthy"
        if "unhealthy" in s:
            return "unhealthy"
        if "starting" in s:
            return "starting"
        return "unknown"


def probe_runtime_inventory(
    target_namespace: Optional[str] = None,
    preferred_runtime: Optional[RuntimeType] = None,
    core_v1=None,
    apps_v1=None,
    custom_api=None,
) -> RuntimeInventory:
    """
    Unified entry point to discover runtime resources.
    Tries Kubernetes first (or if requested); falls back to Docker Compose; or returns unconnected report.
    """
    if preferred_runtime == RuntimeType.DOCKER_COMPOSE:
        prober = DockerInventoryProber()
        return prober.probe()

    # Default: Try Kubernetes
    k8s_prober = KubernetesInventoryProber(
        core_v1=core_v1,
        apps_v1=apps_v1,
        custom_api=custom_api,
        target_namespace=target_namespace,
    )
    k8s_inv = k8s_prober.probe()
    if k8s_inv.connected:
        return k8s_inv

    # If Kubernetes is unreachable and no explicit preference was set, probe Docker
    if preferred_runtime is None:
        docker_prober = DockerInventoryProber()
        docker_inv = docker_prober.probe()
        if docker_inv.connected and len(docker_inv.containers) > 0:
            return docker_inv

    return k8s_inv
