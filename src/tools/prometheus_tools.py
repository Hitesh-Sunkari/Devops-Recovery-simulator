"""
Thin wrapper around the Prometheus HTTP API for metric collection.

Uses `prometheus_api_client`'s PrometheusConnect under the hood but exposes
narrow, purpose-built functions (rather than raw PromQL everywhere) so agent
code and tests stay readable. Every function accepts an injected client.

IMPORTANT — Metric naming:
  Online Boutique with an Istio sidecar exposes Istio-native metric names:
    - istio_requests_total{destination_service_name="..."}
    - istio_request_duration_milliseconds_bucket{destination_service_name="..."}

  Without Istio (plain Kubernetes + app-native instrumentation):
    - http_requests_total{service="..."}
    - http_request_duration_seconds_bucket{service="..."}

  Set CHAOS_METRIC_SCHEME=istio / app_native / auto in .env.  AUTO (default)
  probes Prometheus once at startup and picks whichever is present.
"""
from __future__ import annotations
import logging
from typing import Dict, Any, Optional

from prometheus_api_client import PrometheusConnect

from src.config import PROMETHEUS, K8S, MetricScheme
from src.state.schemas import MetricsSnapshot

logger = logging.getLogger(__name__)

# Module-level cache so auto-detection runs only once per process.
_detected_scheme: Optional[MetricScheme] = None


def get_prometheus_client(url: str = PROMETHEUS.url) -> PrometheusConnect:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    # Create a session with ZERO retries and short timeouts to prevent
    # multi-minute hangs when Prometheus port-forward is not running.
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=Retry(total=0))
    session.mount("http://", adapter)
    session.mount("https://", adapter)

    prom = PrometheusConnect(url=url, disable_ssl=True)
    # Monkey-patch the internal session so the library doesn't do its own retries
    prom._session = session
    # Set a short default timeout (2s connect, 3s read)
    prom._session.timeout = (2, 3)
    return prom


def _instant_query(prom: PrometheusConnect, promql: str) -> float:
    """Execute PromQL instant query. Fails fast with zero delay if Prometheus is unreachable."""
    try:
        result = prom.custom_query(query=promql)
        if not result:
            return 0.0
        return float(result[0]["value"][1])
    except (KeyError, IndexError, ValueError, TypeError):
        return 0.0
    except Exception as e:
        logger.debug("Prometheus query offline/failed: %s -> %s", promql, e)
        return 0.0


# --------------------------------------------------------------------------- #
# Auto-detection
# --------------------------------------------------------------------------- #

def detect_metric_scheme(prom: PrometheusConnect) -> MetricScheme:
    """Probe Prometheus to decide whether Istio or app-native metrics exist."""
    global _detected_scheme
    if _detected_scheme is not None:
        return _detected_scheme

    configured = PROMETHEUS.metric_scheme
    if configured != MetricScheme.AUTO:
        _detected_scheme = configured
        logger.info("Metric scheme forced via config: %s", _detected_scheme.value)
        return _detected_scheme

    # Probe: does istio_requests_total exist?
    try:
        istio_probe = prom.custom_query(query='count(istio_requests_total)')
        if istio_probe and float(istio_probe[0]["value"][1]) > 0:
            _detected_scheme = MetricScheme.ISTIO
            logger.info("Auto-detected metric scheme: ISTIO (istio_requests_total found)")
            return _detected_scheme
    except Exception:
        pass

    # Probe: does http_requests_total exist?
    try:
        http_probe = prom.custom_query(query='count(http_requests_total)')
        if http_probe and float(http_probe[0]["value"][1]) > 0:
            _detected_scheme = MetricScheme.APP_NATIVE
            logger.info("Auto-detected metric scheme: APP_NATIVE (http_requests_total found)")
            return _detected_scheme
    except Exception:
        pass

    # Fallback: Istio is the most common setup for Online Boutique + service mesh
    _detected_scheme = MetricScheme.ISTIO
    logger.warning(
        "Could not auto-detect metric scheme (neither istio_requests_total nor "
        "http_requests_total returned data). Defaulting to ISTIO. "
        "Set CHAOS_METRIC_SCHEME explicitly in .env if this is wrong."
    )
    return _detected_scheme


def reset_detected_scheme() -> None:
    """Test helper: clear the cached auto-detection so tests can re-probe."""
    global _detected_scheme
    _detected_scheme = None


# --------------------------------------------------------------------------- #
# Latency
# --------------------------------------------------------------------------- #

def get_latency_percentiles(
    prom: PrometheusConnect, service: str, window: str = "5m",
    scheme: Optional[MetricScheme] = None,
) -> Dict[str, float]:
    scheme = scheme or detect_metric_scheme(prom)

    if scheme == MetricScheme.ISTIO:
        # Istio records durations in milliseconds.
        base = (
            'histogram_quantile(QUANTILE, sum(rate('
            'istio_request_duration_milliseconds_bucket'
            '{destination_service_name="SERVICE"}[WINDOW]'
            ')) by (le))'
        )
        base = base.replace("SERVICE", service).replace("WINDOW", window)
        return {
            "p50_latency_ms": _instant_query(prom, base.replace("QUANTILE", "0.50")),
            "p95_latency_ms": _instant_query(prom, base.replace("QUANTILE", "0.95")),
            "p99_latency_ms": _instant_query(prom, base.replace("QUANTILE", "0.99")),
        }
    else:
        # App-native: durations in seconds -> multiply by 1000.
        base = (
            'histogram_quantile(QUANTILE, sum(rate('
            'http_request_duration_seconds_bucket'
            '{service="SERVICE"}[WINDOW]'
            ')) by (le))'
        )
        base = base.replace("SERVICE", service).replace("WINDOW", window)
        return {
            "p50_latency_ms": _instant_query(prom, base.replace("QUANTILE", "0.50")) * 1000,
            "p95_latency_ms": _instant_query(prom, base.replace("QUANTILE", "0.95")) * 1000,
            "p99_latency_ms": _instant_query(prom, base.replace("QUANTILE", "0.99")) * 1000,
        }


# --------------------------------------------------------------------------- #
# Success / error rates
# --------------------------------------------------------------------------- #

def get_success_and_error_rate(
    prom: PrometheusConnect, service: str, window: str = "5m",
    scheme: Optional[MetricScheme] = None,
) -> Dict[str, float]:
    scheme = scheme or detect_metric_scheme(prom)

    if scheme == MetricScheme.ISTIO:
        total = _instant_query(
            prom,
            f'sum(rate(istio_requests_total{{destination_service_name="{service}"}}[{window}]))',
        )
        errors = _instant_query(
            prom,
            f'sum(rate(istio_requests_total{{destination_service_name="{service}",response_code=~"5.."}}[{window}]))',
        )
    else:
        total = _instant_query(
            prom,
            f'sum(rate(http_requests_total{{service="{service}"}}[{window}]))',
        )
        errors = _instant_query(
            prom,
            f'sum(rate(http_requests_total{{service="{service}",status=~"5.."}}[{window}]))',
        )

    error_rate = (errors / total) if total > 0 else 0.0
    return {"success_rate": max(0.0, 1.0 - error_rate), "error_rate": error_rate}


# --------------------------------------------------------------------------- #
# Resource utilization (same regardless of metric scheme)
# --------------------------------------------------------------------------- #

def get_resource_utilization(prom: PrometheusConnect, namespace: str = K8S.namespace) -> Dict[str, float]:
    cpu = _instant_query(
        prom,
        f'sum(rate(container_cpu_usage_seconds_total{{namespace="{namespace}"}}[5m])) / '
        f'sum(kube_pod_container_resource_limits{{namespace="{namespace}", resource="cpu"}})',
    )
    mem = _instant_query(
        prom,
        f'sum(container_memory_working_set_bytes{{namespace="{namespace}"}}) / '
        f'sum(kube_pod_container_resource_limits{{namespace="{namespace}", resource="memory"}})',
    )
    return {"cpu_utilization": min(1.0, cpu), "memory_utilization": min(1.0, mem)}


def get_pod_restarts(
    prom: PrometheusConnect,
    service: str = "",
    namespace: str = K8S.namespace,
    window: str = "5m",
) -> int:
    if service:
        val = _instant_query(
            prom,
            f'sum(increase(kube_pod_container_status_restarts_total{{namespace="{namespace}",pod=~"{service}.*"}}[{window}]))',
        )
    else:
        val = _instant_query(
            prom,
            f'sum(increase(kube_pod_container_status_restarts_total{{namespace="{namespace}"}}[{window}]))',
        )
    return int(val)


# --------------------------------------------------------------------------- #
# Aggregate
# --------------------------------------------------------------------------- #

def collect_metrics_snapshot(
    prom: PrometheusConnect,
    service: str,
    namespace: str = K8S.namespace,
    window: str = "5m",
) -> MetricsSnapshot:
    """Aggregate everything Sentinel needs into a single validated snapshot."""
    latency = get_latency_percentiles(prom, service, window)
    rates = get_success_and_error_rate(prom, service, window)
    resources = get_resource_utilization(prom, namespace)
    restarts = get_pod_restarts(prom, service, namespace, window)
    return MetricsSnapshot(
        p50_latency_ms=latency["p50_latency_ms"],
        p95_latency_ms=latency["p95_latency_ms"],
        p99_latency_ms=latency["p99_latency_ms"],
        success_rate=rates["success_rate"],
        error_rate=rates["error_rate"],
        cpu_utilization=resources["cpu_utilization"],
        memory_utilization=resources["memory_utilization"],
        pod_restarts=restarts,
    )


# --------------------------------------------------------------------------- #
# Multi-service snapshot (for LLM anomaly discovery)
# --------------------------------------------------------------------------- #

def collect_all_services_snapshot(
    prom: PrometheusConnect,
    services: list[str],
    namespace: str = K8S.namespace,
    window: str = "5m",
) -> Dict[str, MetricsSnapshot]:
    """Collect metrics for ALL services in the dependency graph.

    The anomaly discovery agent needs a holistic view across every service
    to detect cross-service correlations, cascading failures, and patterns
    that single-service monitoring would miss.
    """
    snapshots = {}
    for svc in services:
        try:
            snapshots[svc] = collect_metrics_snapshot(prom, svc, namespace, window)
        except Exception as e:
            logger.warning("Failed to collect metrics for service '%s': %s", svc, e)
            snapshots[svc] = MetricsSnapshot()  # healthy defaults
    return snapshots


def format_metrics_for_llm(
    all_metrics: Dict[str, MetricsSnapshot],
    dependency_graph: Dict[str, list[str]] | None = None,
) -> str:
    """Format multi-service metrics into a human-readable text block that can
    be fed to the anomaly discovery LLM. Includes health scores and flags
    services that are outside normal operating bounds.
    """
    lines = ["=== CLUSTER METRICS SNAPSHOT ===\n"]
    for svc, m in sorted(all_metrics.items()):
        score = m.health_score()
        flag = " ⚠️ ANOMALOUS" if score < 70 else ""
        lines.append(f"Service: {svc} (health_score={score:.1f}){flag}")
        lines.append(f"  latency: p50={m.p50_latency_ms:.1f}ms  p95={m.p95_latency_ms:.1f}ms  p99={m.p99_latency_ms:.1f}ms")
        lines.append(f"  rates:   success={m.success_rate:.4f}  error={m.error_rate:.4f}")
        lines.append(f"  resources: cpu={m.cpu_utilization:.2%}  memory={m.memory_utilization:.2%}")
        lines.append(f"  restarts: {m.pod_restarts}")
        lines.append("")

    if dependency_graph:
        lines.append("=== SERVICE DEPENDENCY GRAPH ===")
        for svc, deps in sorted(dependency_graph.items()):
            lines.append(f"  {svc} -> {deps}")
        lines.append("")

    return "\n".join(lines)

