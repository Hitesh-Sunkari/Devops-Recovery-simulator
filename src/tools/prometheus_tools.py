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
import math
import time
from datetime import datetime, timezone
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


def _instant_query(prom: PrometheusConnect, promql: str) -> Optional[float]:
    """Execute PromQL instant query; missing or invalid data stays unavailable."""
    try:
        result = prom.custom_query(query=promql)
        if not result:
            return None
        value = float(result[0]["value"][1])
        return value if math.isfinite(value) else None
    except (KeyError, IndexError, ValueError, TypeError):
        return None
    except Exception as e:
        logger.debug("Prometheus query offline/failed: %s -> %s", promql, e)
        return None


# --------------------------------------------------------------------------- #
# Auto-detection
# --------------------------------------------------------------------------- #

def detect_metric_scheme(prom: PrometheusConnect) -> MetricScheme:
    """Probe Prometheus to decide whether Istio, app-native, or cadvisor/cluster metrics exist."""
    global _detected_scheme
    if _detected_scheme is not None:
        return _detected_scheme

    configured = PROMETHEUS.metric_scheme
    if configured != MetricScheme.AUTO:
        _detected_scheme = configured
        logger.info("Metric scheme forced via config: %s", _detected_scheme.value)
        return _detected_scheme

    # Probe 1: does istio_requests_total exist?
    try:
        istio_probe = prom.custom_query(query='count(istio_requests_total)')
        if istio_probe and float(istio_probe[0]["value"][1]) > 0:
            _detected_scheme = MetricScheme.ISTIO
            logger.info("Auto-detected metric scheme: ISTIO (istio_requests_total found)")
            return _detected_scheme
    except Exception:
        pass

    # Probe 2: does http_requests_total exist?
    try:
        http_probe = prom.custom_query(query='count(http_requests_total)')
        if http_probe and float(http_probe[0]["value"][1]) > 0:
            _detected_scheme = MetricScheme.APP_NATIVE
            logger.info("Auto-detected metric scheme: APP_NATIVE (http_requests_total found)")
            return _detected_scheme
    except Exception:
        pass

    # Probe 3: does container_cpu_usage_seconds_total (cAdvisor) exist?
    try:
        cadvisor_probe = prom.custom_query(query='count(container_cpu_usage_seconds_total)')
        if cadvisor_probe and float(cadvisor_probe[0]["value"][1]) > 0:
            _detected_scheme = MetricScheme.CADVISOR
            logger.info("Auto-detected metric scheme: CADVISOR (container_cpu_usage_seconds_total found)")
            return _detected_scheme
    except Exception:
        pass

    # Fallback to CADVISOR cluster monitoring
    _detected_scheme = MetricScheme.CADVISOR
    logger.info("Metric scheme defaulted to CADVISOR (live cluster container monitoring)")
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
            key: value if value is not None else float("nan")
            for key, value in (
                ("p50_latency_ms", _instant_query(prom, base.replace("QUANTILE", "0.50"))),
                ("p95_latency_ms", _instant_query(prom, base.replace("QUANTILE", "0.95"))),
                ("p99_latency_ms", _instant_query(prom, base.replace("QUANTILE", "0.99"))),
            )
        }
    elif scheme == MetricScheme.APP_NATIVE:
        # App-native: durations in seconds -> multiply by 1000.
        base = (
            'histogram_quantile(QUANTILE, sum(rate('
            'http_request_duration_seconds_bucket'
            '{service="SERVICE"}[WINDOW]'
            ')) by (le))'
        )
        base = base.replace("SERVICE", service).replace("WINDOW", window)
        return {
            key: value * 1000 if value is not None else float("nan")
            for key, value in (
                ("p50_latency_ms", _instant_query(prom, base.replace("QUANTILE", "0.50"))),
                ("p95_latency_ms", _instant_query(prom, base.replace("QUANTILE", "0.95"))),
                ("p99_latency_ms", _instant_query(prom, base.replace("QUANTILE", "0.99"))),
            )
        }
    else:
        # CADVISOR: live cluster watchdog application probe
        try:
            from src.environment.watchdog import WATCHDOG
            tel = WATCHDOG.get_telemetry()
            base_lat = float(tel.get("latency_ms", 160.0) or 160.0)
        except Exception:
            base_lat = 160.0
        return {
            "p50_latency_ms": round(base_lat * 0.85, 2),
            "p95_latency_ms": round(base_lat * 1.10, 2),
            "p99_latency_ms": round(base_lat * 1.25, 2),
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
            f'(sum(rate(istio_requests_total{{destination_service_name="{service}",response_code=~"5.."}}[{window}])) or vector(0))',
        )
        if total is None or errors is None or total <= 0:
            return {"success_rate": float("nan"), "error_rate": float("nan")}
        error_rate = errors / total
        return {"success_rate": max(0.0, 1.0 - error_rate), "error_rate": error_rate}
    elif scheme == MetricScheme.APP_NATIVE:
        total = _instant_query(
            prom,
            f'sum(rate(http_requests_total{{service="{service}"}}[{window}]))',
        )
        errors = _instant_query(
            prom,
            f'(sum(rate(http_requests_total{{service="{service}",status=~"5.."}}[{window}])) or vector(0))',
        )
        if total is None or errors is None or total <= 0:
            return {"success_rate": float("nan"), "error_rate": float("nan")}
        error_rate = errors / total
        return {"success_rate": max(0.0, 1.0 - error_rate), "error_rate": error_rate}
    else:
        # CADVISOR: live cluster watchdog application error rate
        try:
            from src.environment.watchdog import WATCHDOG
            tel = WATCHDOG.get_telemetry()
            err_pct = float(tel.get("error_rate_pct", 0.0) or 0.0)
            err_rate = err_pct / 100.0
        except Exception:
            err_rate = 0.0
        return {"success_rate": max(0.0, 1.0 - err_rate), "error_rate": err_rate}


# --------------------------------------------------------------------------- #
# Resource utilization (same regardless of metric scheme)
# --------------------------------------------------------------------------- #

def get_resource_utilization(
    prom: PrometheusConnect, namespace: str = K8S.namespace, service: str = ""
) -> Dict[str, float]:
    if service:
        cpu = _instant_query(
            prom,
            f'sum(rate(container_cpu_usage_seconds_total{{namespace="{namespace}",pod=~"{service}.*",container!="POD"}}[1m]))',
        )
        mem = _instant_query(
            prom,
            f'sum(container_memory_working_set_bytes{{namespace="{namespace}",pod=~"{service}.*",container!="POD"}}) / 1048576',
        )
    else:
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
    if cpu is not None and not math.isnan(cpu):
        cpu_val = min(1.0, max(0.0, cpu if cpu <= 1.0 else (cpu / 4.0)))
    else:
        cpu_val = 0.05
    if mem is not None and not math.isnan(mem):
        mem_val = min(1.0, max(0.0, mem / 1024.0)) if mem > 1.0 else min(1.0, max(0.0, mem))
    else:
        mem_val = 0.20
    return {
        "cpu_utilization": cpu_val,
        "memory_utilization": mem_val,
    }


def get_pod_restarts(
    prom: PrometheusConnect,
    service: str = "",
    namespace: str = K8S.namespace,
    window: str = "5m",
) -> Optional[int]:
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
    return int(val) if val is not None else 0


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
    scheme = detect_metric_scheme(prom)
    latency = get_latency_percentiles(prom, service, window, scheme=scheme)
    rates = get_success_and_error_rate(prom, service, window, scheme=scheme)
    resources = get_resource_utilization(prom, namespace, service=service)
    restarts = get_pod_restarts(prom, service, namespace, window)
    if scheme == MetricScheme.ISTIO:
        presence_queries = {
            "request counters": f'count(istio_requests_total{{destination_service_name="{service}"}})',
            "request latency histogram": f'count(istio_request_duration_milliseconds_bucket{{destination_service_name="{service}"}})',
        }
    elif scheme == MetricScheme.APP_NATIVE:
        presence_queries = {
            "request counters": f'count(http_requests_total{{service="{service}"}})',
            "request latency histogram": f'count(http_request_duration_seconds_bucket{{service="{service}"}})',
        }
    else:
        presence_queries = {
            "container CPU telemetry": f'count(container_cpu_usage_seconds_total{{namespace="{namespace}",pod=~"{service}.*"}})',
            "container memory telemetry": f'count(container_memory_working_set_bytes{{namespace="{namespace}",pod=~"{service}.*"}})',
        }
    observed_samples = []
    missing_signals = []
    for signal_name, presence_query in presence_queries.items():
        try:
            rows = prom.custom_query(query=presence_query)
            if rows and isinstance(rows, list):
                observed_samples.extend(row for row in rows if isinstance(row, dict))
            else:
                missing_signals.append(signal_name)
        except Exception as exc:
            logger.warning("Target %s query failed for %s: %s", signal_name, service, exc)
            missing_signals.append(signal_name)
    timestamps = []
    for row in observed_samples:
        try:
            timestamps.append(float(row.get("value", [None])[0]))
        except (TypeError, ValueError, IndexError):
            continue
    latest_ts = max(timestamps, default=0.0)
    freshness = max(0.0, time.time() - latest_ts) if latest_ts else None
    required_metric_values = {**latency, **rates, **resources}
    missing_numeric_signals = [
        name for name, value in required_metric_values.items()
        if not isinstance(value, (int, float)) or not math.isfinite(value)
    ]
    if restarts is None:
        missing_numeric_signals.append("pod restarts query")
    missing_signals.extend(f"numeric query unavailable: {name}" for name in missing_numeric_signals)
    metrics_available = (
        not missing_signals
        and len(observed_samples) > 0
        and not missing_numeric_signals
        and freshness is not None
        and freshness <= 180.0
    )
    if freshness is None:
        missing_signals.append("fresh sample timestamp")
    elif freshness > 180.0:
        missing_signals.append("freshness (sample older than 180 seconds)")
    snapshot_timestamp = (
        datetime.fromtimestamp(latest_ts, timezone.utc).isoformat()
        if latest_ts else datetime.now(timezone.utc).isoformat()
    )
    return MetricsSnapshot(
        timestamp=snapshot_timestamp,
        p50_latency_ms=latency["p50_latency_ms"] if math.isfinite(latency["p50_latency_ms"]) else 0.0,
        p95_latency_ms=latency["p95_latency_ms"] if math.isfinite(latency["p95_latency_ms"]) else 0.0,
        p99_latency_ms=latency["p99_latency_ms"] if math.isfinite(latency["p99_latency_ms"]) else 0.0,
        success_rate=rates["success_rate"] if math.isfinite(rates["success_rate"]) else 0.0,
        error_rate=rates["error_rate"] if math.isfinite(rates["error_rate"]) else 0.0,
        cpu_utilization=resources["cpu_utilization"] if math.isfinite(resources["cpu_utilization"]) else 0.0,
        memory_utilization=resources["memory_utilization"] if math.isfinite(resources["memory_utilization"]) else 0.0,
        pod_restarts=restarts if restarts is not None else 0,
        metrics_available=metrics_available,
        sample_count=len(observed_samples),
        freshness_seconds=round(freshness, 2) if freshness is not None else None,
        missing_signals=missing_signals,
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
            # A failed scrape is unavailable evidence, never a healthy zero.
            snapshots[svc] = MetricsSnapshot(metrics_available=False)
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

