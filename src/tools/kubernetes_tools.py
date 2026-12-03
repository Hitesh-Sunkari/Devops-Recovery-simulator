"""
Thin, testable wrapper around the Kubernetes Python client.

Every function accepts an injected `core_v1` / `apps_v1` client (or falls back
to loading one from kubeconfig) so tests can pass a MagicMock instead of
talking to a real cluster.
"""
from __future__ import annotations
import logging
import subprocess
import time
from typing import Optional, List, Dict, Any

from kubernetes import client, config as k8s_config
from kubernetes.client.rest import ApiException

from src.config import K8S

logger = logging.getLogger(__name__)


def load_kube_clients(kubeconfig_path: Optional[str] = None, context: Optional[str] = None):
    """Load kubeconfig (current, custom file, or specified context) and return (core_v1, apps_v1)."""
    cfg_path = kubeconfig_path or K8S.kubeconfig_path
    ctx = context or K8S.context
    try:
        if cfg_path:
            if ctx:
                k8s_config.load_kube_config(config_file=cfg_path, context=ctx)
            else:
                k8s_config.load_kube_config(config_file=cfg_path)
        elif ctx:
            k8s_config.load_kube_config(context=ctx)
        else:
            k8s_config.load_kube_config()
    except Exception:
        k8s_config.load_incluster_config()

    try:
        conf = client.Configuration.get_default_copy()
        conf.retries = 0
        api_client = client.ApiClient(conf)
        return client.CoreV1Api(api_client), client.AppsV1Api(api_client)
    except Exception:
        return client.CoreV1Api(), client.AppsV1Api()


def list_pods(core_v1, namespace: str = K8S.namespace, label_selector: str = "") -> List[Dict[str, Any]]:
    resp = core_v1.list_namespaced_pod(namespace=namespace, label_selector=label_selector)
    return [
        {
            "name": p.metadata.name,
            "phase": p.status.phase,
            "ready": any(
                condition.type == "Ready" and condition.status == "True"
                for condition in (p.status.conditions or [])
            ),
            "restart_count": sum(cs.restart_count for cs in (p.status.container_statuses or [])),
            "labels": p.metadata.labels or {},
        }
        for p in resp.items
    ]


def delete_pod(core_v1, pod_name: str, namespace: str = K8S.namespace) -> bool:
    """Graceful pod deletion -- exercises the same recovery path as a crash
    (liveness-probe restart) rather than force-killing the node."""
    try:
        core_v1.delete_namespaced_pod(name=pod_name, namespace=namespace, grace_period_seconds=5)
        return True
    except ApiException as e:
        if e.status == 404:
            return False
        raise


def get_deployment_replicas(apps_v1, name: str, namespace: str = K8S.namespace) -> Optional[int]:
    try:
        dep = apps_v1.read_namespaced_deployment(name=name, namespace=namespace)
        return dep.spec.replicas
    except ApiException as e:
        if e.status == 404:
            return None
        raise


def scale_deployment(apps_v1, name: str, replicas: int, namespace: str = K8S.namespace) -> bool:
    body = {"spec": {"replicas": replicas}}
    try:
        apps_v1.patch_namespaced_deployment_scale(name=name, namespace=namespace, body=body)
        return True
    except ApiException as e:
        if e.status == 404:
            return False
        raise


def recover_deployment_readiness(
    core_v1,
    apps_v1,
    name: str,
    namespace: str = K8S.namespace,
    timeout_seconds: float = 60.0,
    poll_interval_seconds: float = 2.0,
    wait_before_replacing_unready_seconds: float = 20.0,
) -> tuple[bool, str]:
    """Wait for a Deployment to restore its desired replicas after an incident.

    Kubernetes controllers normally replace a pod removed by PodChaos. Give
    that self-healing path time to work first. If readiness remains below the
    desired replica count, delete at most one unready pod and continue waiting;
    never remove healthy replicas as a group.
    """
    started = time.monotonic()
    deadline = started + max(timeout_seconds, 0.0)
    replacement_requested = False
    last_ready = 0
    desired = 0

    while True:
        deployment = apps_v1.read_namespaced_deployment(name=name, namespace=namespace)
        spec = getattr(deployment, "spec", None)
        status = getattr(deployment, "status", None)
        metadata = getattr(deployment, "metadata", None)
        desired = int(getattr(spec, "replicas", 0) or 0)
        last_ready = int(getattr(status, "ready_replicas", 0) or 0)
        updated = int(getattr(status, "updated_replicas", 0) or 0)
        generation = int(getattr(metadata, "generation", 0) or 0)
        observed = int(getattr(status, "observed_generation", 0) or 0)

        if desired > 0 and last_ready >= desired and updated >= desired and observed >= generation:
            if replacement_requested:
                return True, f"Replaced one unready pod; Deployment is ready ({last_ready}/{desired} replicas)."
            return True, f"Kubernetes restored the Deployment ({last_ready}/{desired} replicas ready)."

        now = time.monotonic()
        if (
            not replacement_requested
            and now - started >= wait_before_replacing_unready_seconds
            and now < deadline
        ):
            pods = list_pods(core_v1, namespace=namespace, label_selector=f"app={name}")
            unready = [pod for pod in pods if not pod["ready"] and pod["phase"] != "Succeeded"]
            if unready:
                # Replace only one pod per recovery attempt to preserve any
                # available replicas and let the Deployment controller refill it.
                core_v1.delete_namespaced_pod(
                    name=unready[0]["name"], namespace=namespace, grace_period_seconds=5
                )
                replacement_requested = True

        if now >= deadline:
            action = "one unready pod was replaced" if replacement_requested else "no pod was deleted"
            return False, (
                f"Deployment did not become ready within {timeout_seconds:.0f}s: "
                f"{last_ready}/{desired} replicas ready; {action}."
            )
        time.sleep(min(poll_interval_seconds, max(deadline - now, 0.0)))


def dry_run_apply(apps_v1, manifest: dict, namespace: str = K8S.namespace) -> tuple[bool, str]:
    """
    Optional server-side dry-run helper for Deployment patches. The standard
    five-agent recovery path currently uses typed recovery helpers and does not
    call this function automatically.
    """
    try:
        if manifest.get("kind") == "Deployment":
            apps_v1.patch_namespaced_deployment(
                name=manifest["metadata"]["name"],
                namespace=namespace,
                body=manifest,
                dry_run="All",
            )
        else:
            return False, f"dry_run_apply: unsupported kind '{manifest.get('kind')}'"
        return True, "dry-run accepted by API server"
    except ApiException as e:
        return False, f"dry-run rejected: {e.reason} ({e.status})"


def rollback_helm_release(release_name: str, namespace: str = K8S.namespace, revision: Optional[int] = None) -> tuple[bool, str]:
    """
    Roll back a Helm release to the last-known-good revision (or a specific
    one if provided). Shelled out deliberately -- Helm has no first-class
    Python client -- but the command is built from validated arguments only
    (no string interpolation of LLM free-text).
    """
    cmd = ["helm", "rollback", release_name]
    if revision is not None:
        cmd.append(str(revision))
    cmd += ["-n", namespace]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return result.returncode == 0, (result.stdout + result.stderr)
    except FileNotFoundError:
        return False, "helm binary not found on PATH"
    except subprocess.TimeoutExpired:
        return False, "helm rollback timed out"


def inject_configuration_drift(apps_v1, deployment_name: str, namespace: str = K8S.namespace) -> bool:
    """Inject configuration drift by setting an invalid PORT / CHAOS_DRIFT env var."""
    body = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "env": [{"name": "CHAOS_DRIFT_INJECTED", "value": "true"}, {"name": "PORT", "value": "99999"}],
                        }
                    ]
                }
            }
        }
    }
    try:
        apps_v1.patch_namespaced_deployment(name=deployment_name, namespace=namespace, body=body)
        return True
    except ApiException as e:
        if e.status == 404:
            logger.error("Configuration drift target deployment %s/%s was not found", namespace, deployment_name)
        else:
            logger.exception("Failed to inject configuration drift into %s/%s", namespace, deployment_name)
        return False
    except Exception:
        logger.exception("Failed to inject configuration drift into %s/%s", namespace, deployment_name)
        return False


def revert_configuration_drift(
    apps_v1,
    deployment_name: str,
    namespace: str = K8S.namespace,
    baseline_env: Optional[List[Dict[str, str]]] = None,
) -> tuple[bool, str]:
    """
    Restore deployment configuration to known-good baseline, removing injected drift
    and restoring verified environment variables.
    """
    clean_env = baseline_env if baseline_env is not None else [{"name": "PORT", "value": "8080"}]
    patch_body = {
        "kind": "Deployment",
        "metadata": {"name": deployment_name, "namespace": namespace},
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "env": clean_env,
                        }
                    ]
                }
            }
        }
    }
    # Optional server-side dry run verification
    try:
        ok_dry, dry_msg = dry_run_apply(apps_v1, patch_body, namespace=namespace)
        if not ok_dry:
            logger.warning("Dry-run warning for config revert patch %s/%s: %s", namespace, deployment_name, dry_msg)
    except Exception:
        pass

    try:
        apps_v1.patch_namespaced_deployment(name=deployment_name, namespace=namespace, body=patch_body)
        return True, f"Reverted configuration drift for {deployment_name}; restored baseline environment."
    except Exception as exc:
        logger.exception("Failed to revert configuration drift on %s/%s: %s", namespace, deployment_name, exc)
        return False, f"Configuration revert failed: {exc}"


def get_pod_health(core_v1, namespace: str = K8S.namespace) -> Dict[str, Any]:
    pods = list_pods(core_v1, namespace=namespace)
    total = len(pods)
    running = sum(1 for p in pods if p["phase"] == "Running")
    total_restarts = sum(p["restart_count"] for p in pods)
    return {
        "total_pods": total,
        "running_pods": running,
        "total_restarts": total_restarts,
        "unhealthy_pods": [p["name"] for p in pods if p["phase"] != "Running"],
    }


def get_namespaced_events(core_v1, namespace: str = K8S.namespace, limit: int = 10) -> List[Dict[str, Any]]:
    """Retrieve recent Kubernetes events for the namespace."""
    if core_v1 is None:
        return []
    try:
        events = core_v1.list_namespaced_event(namespace=namespace)
        items = events.items if hasattr(events, "items") else []
        res = []
        for e in sorted(items, key=lambda x: str(getattr(x, "last_timestamp", None) or getattr(x, "event_time", None) or ""), reverse=True)[:limit]:
            res.append({
                "type": getattr(e, "type", "Normal"),
                "reason": getattr(e, "reason", "Unknown"),
                "message": getattr(e, "message", ""),
                "object": getattr(getattr(e, "involved_object", None), "name", ""),
                "kind": getattr(getattr(e, "involved_object", None), "kind", ""),
            })
        return res
    except Exception as exc:
        logger.debug("Failed to list namespaced events for %s: %s", namespace, exc)
        return []


def get_pod_logs(core_v1, pod_name: str, namespace: str = K8S.namespace, tail_lines: int = 25) -> List[str]:
    """Retrieve recent pod logs for diagnostic context."""
    if core_v1 is None:
        return []
    try:
        logs_str = core_v1.read_namespaced_pod_log(name=pod_name, namespace=namespace, tail_lines=tail_lines)
        return logs_str.splitlines() if isinstance(logs_str, str) else []
    except Exception as exc:
        logger.debug("Failed to fetch logs for pod %s: %s", pod_name, exc)
        return []
