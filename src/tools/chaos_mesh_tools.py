"""
Wrapper around Chaos Mesh v2.6+ Custom Resources via the Kubernetes
CustomObjectsApi.

IMPORTANT: Chaos Mesh CRD plural names are irregular (not a naive `+s`).
Getting these wrong is a bug we hit during earlier development, so they are
centralized in src/config.py::ChaosMeshConfig.plurals and referenced from
here only -- never hardcoded inline.
"""
from __future__ import annotations
from datetime import datetime, timezone
import logging
import re
import time
import uuid
from typing import Dict, Any, Optional

from kubernetes.client.rest import ApiException

from src.config import CHAOS_MESH
from src.state.schemas import FaultCategory

logger = logging.getLogger(__name__)


def _experiment_name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _resource_metadata(name: str, namespace: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    metadata: Dict[str, Any] = {"name": name, "namespace": namespace}
    if run_id:
        metadata["labels"] = {
            "app.kubernetes.io/managed-by": "devops-recovery-simulator",
            "chaos.devops.io/run-id": str(run_id),
        }
    return metadata


def create_pod_chaos(
    custom_api,
    target_labels: Dict[str, str],
    namespace: str = CHAOS_MESH.namespace,
    action: str = "pod-kill",
    duration: str = "30s",
    **kwargs: Any,
) -> Dict[str, Any]:
    name = _experiment_name("pod-chaos")
    manifest = {
        "apiVersion": f"{CHAOS_MESH.group}/{CHAOS_MESH.version}",
        "kind": "PodChaos",
        "metadata": _resource_metadata(name, namespace, kwargs.get("run_id")),
        "spec": {
            "action": action,  # pod-kill | pod-failure | container-kill
            "mode": kwargs.get("mode", "one"),
            "selector": {"namespaces": [namespace], "labelSelectors": target_labels},
            "duration": duration,
        },
    }
    return custom_api.create_namespaced_custom_object(
        group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
        plural=CHAOS_MESH.plurals["pod_chaos"], body=manifest,
    )


def create_network_chaos(
    custom_api,
    target_labels: Dict[str, str],
    namespace: str = CHAOS_MESH.namespace,
    latency_ms: int = 100,
    jitter_ms: int = 10,
    loss_percent: Optional[float] = None,
    duration: str = "60s",
    **kwargs: Any,
) -> Dict[str, Any]:
    """Handles both latency injection and packet-loss (loss_percent set)."""
    name = _experiment_name("network-chaos")
    action = "loss" if (loss_percent is not None or kwargs.get("loss_percent") is not None) else "delay"
    loss_val = loss_percent if loss_percent is not None else kwargs.get("loss_percent", 20)
    spec: Dict[str, Any] = {
        "action": action,
        "mode": kwargs.get("mode", "one"),
        "selector": {"namespaces": [namespace], "labelSelectors": target_labels},
        "duration": duration,
    }
    if action == "delay":
        spec["delay"] = {"latency": f"{latency_ms}ms", "jitter": f"{jitter_ms}ms"}
    else:
        spec["loss"] = {"loss": f"{loss_val}", "correlation": "25"}

    manifest = {
        "apiVersion": f"{CHAOS_MESH.group}/{CHAOS_MESH.version}",
        "kind": "NetworkChaos",
        "metadata": _resource_metadata(name, namespace, kwargs.get("run_id")),
        "spec": spec,
    }
    return custom_api.create_namespaced_custom_object(
        group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
        plural=CHAOS_MESH.plurals["network_chaos"], body=manifest,
    )


def create_stress_chaos(
    custom_api,
    target_labels: Dict[str, str],
    namespace: str = CHAOS_MESH.namespace,
    cpu_workers: int = 2,
    cpu_load_percent: int = 90,
    memory_size: str = "256MB",
    duration: str = "60s",
    **kwargs: Any,
) -> Dict[str, Any]:
    name = _experiment_name("stress-chaos")
    manifest = {
        "apiVersion": f"{CHAOS_MESH.group}/{CHAOS_MESH.version}",
        "kind": "StressChaos",
        "metadata": _resource_metadata(name, namespace, kwargs.get("run_id")),
        "spec": {
            "mode": kwargs.get("mode", "one"),
            "selector": {"namespaces": [namespace], "labelSelectors": target_labels},
            "stressors": {
                "cpu": {"workers": cpu_workers, "load": cpu_load_percent},
                "memory": {"workers": 1, "size": memory_size},
            },
            "duration": duration,
        },
    }
    return custom_api.create_namespaced_custom_object(
        group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
        plural=CHAOS_MESH.plurals["stress_chaos"], body=manifest,
    )


def create_http_chaos(
    custom_api,
    target_labels: Dict[str, str],
    namespace: str = CHAOS_MESH.namespace,
    abort: bool = False,
    abort_code: int = 503,
    delay_ms: int = 0,
    replace_body: Optional[str] = None,
    replace_headers: Optional[Dict[str, str]] = None,
    duration: str = "60s",
    **kwargs: Any,
) -> Dict[str, Any]:
    """HTTPChaos: manipulate HTTP requests/responses (abort, delay, replace)."""
    name = _experiment_name("http-chaos")
    spec: Dict[str, Any] = {
        "mode": kwargs.get("mode", "one"),
        "selector": {"namespaces": [namespace], "labelSelectors": target_labels},
        "target": "Request",
        "duration": duration,
    }
    if abort:
        spec["abort"] = True
        spec["code"] = abort_code
    if delay_ms > 0:
        spec["delay"] = f"{delay_ms}ms"
    if replace_body is not None:
        spec["replace"] = spec.get("replace", {})
        spec["replace"]["body"] = replace_body
    if replace_headers:
        spec["replace"] = spec.get("replace", {})
        spec["replace"]["headers"] = replace_headers

    manifest = {
        "apiVersion": f"{CHAOS_MESH.group}/{CHAOS_MESH.version}",
        "kind": "HTTPChaos",
        "metadata": _resource_metadata(name, namespace, kwargs.get("run_id")),
        "spec": spec,
    }
    return custom_api.create_namespaced_custom_object(
        group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
        plural=CHAOS_MESH.plurals["http_chaos"], body=manifest,
    )


def create_dns_chaos(
    custom_api,
    target_labels: Dict[str, str],
    namespace: str = CHAOS_MESH.namespace,
    action: str = "error",
    dns_patterns: Optional[list] = None,
    duration: str = "60s",
    **kwargs: Any,
) -> Dict[str, Any]:
    """DNSChaos: DNS resolution failures (error, random)."""
    name = _experiment_name("dns-chaos")
    spec: Dict[str, Any] = {
        "action": action,  # error | random
        "mode": kwargs.get("mode", "one"),
        "selector": {"namespaces": [namespace], "labelSelectors": target_labels},
        "duration": duration,
    }
    if dns_patterns:
        spec["patterns"] = dns_patterns

    manifest = {
        "apiVersion": f"{CHAOS_MESH.group}/{CHAOS_MESH.version}",
        "kind": "DNSChaos",
        "metadata": _resource_metadata(name, namespace, kwargs.get("run_id")),
        "spec": spec,
    }
    return custom_api.create_namespaced_custom_object(
        group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
        plural=CHAOS_MESH.plurals["dns_chaos"], body=manifest,
    )


def create_io_chaos(
    custom_api,
    target_labels: Dict[str, str],
    namespace: str = CHAOS_MESH.namespace,
    action: str = "latency",
    delay_ms: int = 100,
    errno: int = 0,
    path: str = "/",
    percent: int = 100,
    duration: str = "60s",
    **kwargs: Any,
) -> Dict[str, Any]:
    """IOChaos: filesystem I/O faults (latency, fault, attrOverride)."""
    name = _experiment_name("io-chaos")
    spec: Dict[str, Any] = {
        "action": action,  # latency | fault | attrOverride
        "mode": kwargs.get("mode", "one"),
        "selector": {"namespaces": [namespace], "labelSelectors": target_labels},
        "volumePath": path,
        "percent": percent,
        "duration": duration,
    }
    if action == "latency":
        spec["delay"] = f"{delay_ms}ms"
    if action == "fault" and errno:
        spec["errno"] = errno

    manifest = {
        "apiVersion": f"{CHAOS_MESH.group}/{CHAOS_MESH.version}",
        "kind": "IOChaos",
        "metadata": _resource_metadata(name, namespace, kwargs.get("run_id")),
        "spec": spec,
    }
    return custom_api.create_namespaced_custom_object(
        group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
        plural=CHAOS_MESH.plurals["io_chaos"], body=manifest,
    )


def create_time_chaos(
    custom_api,
    target_labels: Dict[str, str],
    namespace: str = CHAOS_MESH.namespace,
    time_offset: str = "5s",
    clock_ids: Optional[list] = None,
    duration: str = "60s",
    **kwargs: Any,
) -> Dict[str, Any]:
    """TimeChaos: clock skew injection."""
    name = _experiment_name("time-chaos")
    spec: Dict[str, Any] = {
        "mode": kwargs.get("mode", "one"),
        "selector": {"namespaces": [namespace], "labelSelectors": target_labels},
        "timeOffset": time_offset,
        "duration": duration,
    }
    if clock_ids:
        spec["clockIds"] = clock_ids

    manifest = {
        "apiVersion": f"{CHAOS_MESH.group}/{CHAOS_MESH.version}",
        "kind": "TimeChaos",
        "metadata": _resource_metadata(name, namespace, kwargs.get("run_id")),
        "spec": spec,
    }
    return custom_api.create_namespaced_custom_object(
        group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
        plural=CHAOS_MESH.plurals["time_chaos"], body=manifest,
    )


# --------------------------------------------------------------------------- #
# Emergent chaos type dispatch (for LLM-discovered novel fault types)
# --------------------------------------------------------------------------- #

# Maps the LLM's chosen chaos_type string to the corresponding builder function
_EMERGENT_DISPATCH = {
    "HTTPChaos": create_http_chaos,
    "DNSChaos": create_dns_chaos,
    "IOChaos": create_io_chaos,
    "TimeChaos": create_time_chaos,
    "PodChaos": create_pod_chaos,
    "NetworkChaos": create_network_chaos,
    "StressChaos": create_stress_chaos,
}


def inject_emergent_fault(
    custom_api,
    target_labels: Dict[str, str],
    chaos_type: str,
    namespace: str = CHAOS_MESH.namespace,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Inject an emergent (LLM-discovered) fault using the specified Chaos Mesh CRD type.

    Unlike the structured inject_fault() dispatch, this function accepts any
    Chaos Mesh CRD type the LLM proposes, validated against _EMERGENT_DISPATCH.
    """
    builder = _EMERGENT_DISPATCH.get(chaos_type)
    if builder is None:
        raise ValueError(
            f"Unknown chaos type '{chaos_type}'. "
            f"Supported: {sorted(_EMERGENT_DISPATCH.keys())}"
        )
    return builder(custom_api, target_labels, namespace, **kwargs)


def inject_fault(custom_api, fault_category: FaultCategory, target_labels: Dict[str, str],
                  namespace: str = CHAOS_MESH.namespace, apps_v1=None, **kwargs) -> Dict[str, Any]:
    """Dispatch table mapping the Adversary's chosen FaultCategory to the
    correct Chaos Mesh CR or Kubernetes patch."""
    from src.tools import kubernetes_tools
    target_service = target_labels.get("app", "cartservice")

    # Handle EMERGENT faults via the exploratory dispatch
    if fault_category == FaultCategory.EMERGENT:
        chaos_type = kwargs.pop("chaos_type", "HTTPChaos")
        return inject_emergent_fault(custom_api, target_labels, chaos_type, namespace, **kwargs)

    dispatch = {
        FaultCategory.POD_TERMINATION: lambda: create_pod_chaos(custom_api, target_labels, namespace, **kwargs),
        FaultCategory.NETWORK_LATENCY: lambda: create_network_chaos(custom_api, target_labels, namespace, **kwargs),
        FaultCategory.RESOURCE_EXHAUSTION: lambda: create_stress_chaos(custom_api, target_labels, namespace, **kwargs),
        FaultCategory.PACKET_LOSS: lambda: create_network_chaos(custom_api, target_labels, namespace, loss_percent=kwargs.pop("loss_percent", 20), **kwargs),
        FaultCategory.CONFIGURATION_DRIFT: lambda: _inject_configuration_drift_or_raise(
            kubernetes_tools, apps_v1, target_service, namespace
        ),
    }
    if fault_category not in dispatch:
        raise ValueError(f"No dispatch for fault category: {fault_category}")
    return dispatch[fault_category]()


def _inject_configuration_drift_or_raise(kubernetes_tools, apps_v1, target_service, namespace):
    if not kubernetes_tools.inject_configuration_drift(apps_v1, target_service, namespace=namespace):
        raise RuntimeError(f"Configuration drift was not injected: deployment {namespace}/{target_service} could not be patched")
    return {"drift_injected": True}


def delete_experiment(custom_api, crd_kind_plural: str, name: str, namespace: str = CHAOS_MESH.namespace) -> bool:
    try:
        custom_api.delete_namespaced_custom_object(
            group=CHAOS_MESH.group, version=CHAOS_MESH.version, namespace=namespace,
            plural=crd_kind_plural, name=name,
        )
        return True
    except ApiException as e:
        if e.status == 404:
            return False
        raise


def wait_for_experiment_activation(
    custom_api,
    crd_kind_plural: str,
    name: str,
    namespace: str = CHAOS_MESH.namespace,
    timeout_seconds: float = 15.0,
    poll_seconds: float = 0.5,
) -> Dict[str, Any]:
    """Wait until Chaos Mesh confirms selection and injection on target pods."""
    deadline = time.monotonic() + timeout_seconds
    last_status: Dict[str, Any] = {}
    while True:
        obj = custom_api.get_namespaced_custom_object(
            group=CHAOS_MESH.group,
            version=CHAOS_MESH.version,
            namespace=namespace,
            plural=crd_kind_plural,
            name=name,
        )
        status = obj.get("status") or {}
        conditions = {
            str(condition.get("type")): condition
            for condition in status.get("conditions", [])
            if isinstance(condition, dict)
        }
        selected = conditions.get("Selected", {}).get("status") == "True"
        injected = conditions.get("AllInjected", {}).get("status") == "True"
        phase = (status.get("experiment") or {}).get("phase")
        last_status = {
            "selected": selected,
            "all_injected": injected,
            "phase": phase,
            "conditions": conditions,
        }
        if selected and injected:
            return last_status
        if time.monotonic() >= deadline:
            details = ", ".join(
                f"{name}={condition.get('status')} ({condition.get('reason') or condition.get('message') or 'no reason'})"
                for name, condition in conditions.items()
            ) or f"phase={phase or 'not reported'}"
            raise TimeoutError(
                f"Chaos Mesh {crd_kind_plural}/{name} was created but not confirmed active "
                f"within {timeout_seconds:.1f}s: {details}"
            )
        time.sleep(min(poll_seconds, max(0.0, deadline - time.monotonic())))


def wait_for_experiment_removal(
    custom_api,
    crd_kind_plural: str,
    name: str,
    namespace: str = CHAOS_MESH.namespace,
    timeout_seconds: float = 15.0,
    poll_seconds: float = 0.5,
) -> bool:
    """Verify the named Chaos Mesh object is absent after requesting deletion."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            custom_api.get_namespaced_custom_object(
                group=CHAOS_MESH.group,
                version=CHAOS_MESH.version,
                namespace=namespace,
                plural=crd_kind_plural,
                name=name,
            )
        except ApiException as exc:
            if exc.status == 404:
                return True
            raise
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(poll_seconds, max(0.0, deadline - time.monotonic())))


def cleanup_expired_experiments(
    custom_api,
    namespace: str = CHAOS_MESH.namespace,
    grace_seconds: int = 120,
) -> list[str]:
    """Remove expired experiment CRs created by this simulator in one namespace.

    Chaos Mesh can leave completed PodChaos objects in phase ``Injected``
    because pod-kill is not reversible. Their CRs must still be removed or a
    later run can inherit stale experiment state. Only simulator-generated
    names are considered, and objects are retained until their configured
    duration plus a grace period has elapsed.
    """
    prefixes = {
        "pod_chaos": "pod-chaos-",
        "network_chaos": "network-chaos-",
        "stress_chaos": "stress-chaos-",
        "http_chaos": "http-chaos-",
        "dns_chaos": "dns-chaos-",
        "io_chaos": "io-chaos-",
        "time_chaos": "time-chaos-",
    }

    def duration_seconds(value: str) -> Optional[int]:
        match = re.fullmatch(r"\s*(\d+)\s*([smh])\s*", str(value or ""))
        if not match:
            return None
        amount = int(match.group(1))
        return amount * {"s": 1, "m": 60, "h": 3600}[match.group(2)]

    now = datetime.now(timezone.utc)
    removed: list[str] = []
    for resource_type, prefix in prefixes.items():
        plural = CHAOS_MESH.plurals[resource_type]
        response = custom_api.list_namespaced_custom_object(
            group=CHAOS_MESH.group,
            version=CHAOS_MESH.version,
            namespace=namespace,
            plural=plural,
        )
        for item in response.get("items", []):
            metadata = item.get("metadata", {})
            name = str(metadata.get("name", ""))
            if not name.startswith(prefix):
                continue
            labels = metadata.get("labels", {}) or {}
            if (
                labels.get("app.kubernetes.io/managed-by") != "devops-recovery-simulator"
                or not labels.get("chaos.devops.io/run-id")
            ):
                logger.info("Leaving simulator-like Chaos Mesh object %s without matching ownership labels", name)
                continue
            created_text = metadata.get("creationTimestamp")
            duration = duration_seconds(item.get("spec", {}).get("duration"))
            if not created_text or duration is None:
                continue
            try:
                created = datetime.fromisoformat(str(created_text).replace("Z", "+00:00"))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if (now - created).total_seconds() <= duration + grace_seconds:
                continue
            delete_experiment(custom_api, plural, name, namespace)
            removed.append(f"{resource_type}/{name}")
    return removed

