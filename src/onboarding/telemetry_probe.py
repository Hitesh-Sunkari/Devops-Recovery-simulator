"""
Telemetry Readiness Probe (Phase 3.1 & Phase 3.2).

Verifies telemetry across 4 strictly decoupled stages:
  1. Configuration Detected: Static presence of Prometheus/OTel/Istio configs
  2. Provider Reachable: Telemetry backend (Prometheus/OTel) responds over HTTP
  3. Signals Available: Active metric series are currently being ingested
  4. Target Telemetry Verified: Specific microservice metrics exist in Prometheus
     with label alignment, recent timestamps, and freshness verification.

ACADEMIC INTEGRITY INVARIANT:
  Missing telemetry MUST NOT count as a healthy service.
  If adequate telemetry is unavailable, onboarding succeeds for static/code analysis,
  but live chaos experimentation remains strictly blocked.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from src.config import PROMETHEUS
from src.onboarding.models import (
    RepositoryCapabilities,
    TargetTelemetryVerification,
    TelemetryReadiness,
)

logger = logging.getLogger("onboarding.telemetry_probe")

# Stale metric threshold in seconds (3 minutes)
STALE_THRESHOLD_SECONDS = 180.0


class TelemetryProbe:
    """Probes telemetry infrastructure without running repository application code."""

    def __init__(self, prometheus_url: str = PROMETHEUS.url) -> None:
        self.prometheus_url = prometheus_url

    def probe(
        self,
        repo_root: Optional[Any] = None,
        capabilities: Optional[RepositoryCapabilities] = None,
        detected_services: Optional[List[str]] = None,
        target_services: Optional[List[str]] = None,
        namespace: str = "chaos-demo",
        **kwargs,
    ) -> TelemetryReadiness:
        """Convenience evaluation alias accepting repo_root and detected_services."""
        caps = capabilities or RepositoryCapabilities()
        svcs = target_services or detected_services or []
        return self.probe_readiness(capabilities=caps, target_services=svcs, namespace=namespace)

    def probe_readiness(
        self,
        capabilities: RepositoryCapabilities,
        target_services: Optional[List[str]] = None,
        namespace: str = "chaos-demo",
    ) -> TelemetryReadiness:
        """
        Evaluate telemetry readiness across all 4 explicit stages.
        """
        notes: List[str] = []
        active_providers: List[str] = []
        monitored_services: List[str] = []
        unmonitored_services: List[str] = []
        target_verifications: Dict[str, TargetTelemetryVerification] = {}

        # Stage 1: Static Configuration Detected
        config_detected = capabilities.has_telemetry_config or len(capabilities.detected_telemetry_types) > 0
        if config_detected:
            notes.append(f"Stage 1 PASS: Telemetry configuration detected in repository ({', '.join(capabilities.detected_telemetry_types)}).")
        else:
            notes.append("Stage 1 NOTICE: No explicit telemetry configuration manifests found in repository.")

        # Stage 2: Provider Reachable (HTTP health check)
        provider_reachable = False
        prom_client = None
        try:
            from src.tools import prometheus_tools
            prom_client = prometheus_tools.get_prometheus_client(self.prometheus_url)
            # Lightweight probe: query up metric
            up_probe = prom_client.custom_query(query="up")
            provider_reachable = bool(up_probe is not None)
            if provider_reachable:
                active_providers.append("prometheus")
                notes.append(f"Stage 2 PASS: Prometheus instance at {self.prometheus_url} is online and reachable.")
            else:
                notes.append(f"Stage 2 FAIL: Prometheus at {self.prometheus_url} returned empty response.")
        except Exception as exc:
            notes.append(f"Stage 2 FAIL: Prometheus at {self.prometheus_url} is unreachable ({exc}).")

        # Stage 3: Signals Available (Scrape verification)
        signals_available = False
        if provider_reachable and prom_client:
            try:
                signal_checks = (
                    "count(istio_requests_total)",
                    "count(http_requests_total)",
                    "count(istio_tcp_connections_opened_total)",
                    f'count(container_cpu_usage_seconds_total{{namespace="{namespace}"}})',
                )
                for query in signal_checks:
                    res = prom_client.custom_query(query=query)
                    if res and float(res[0]["value"][1]) > 0:
                        signals_available = True
                        break
                if signals_available:
                    notes.append("Stage 3 PASS: Active telemetry signals are being ingested into Prometheus.")
                else:
                    notes.append("Stage 3 FAIL: Prometheus is reachable but holds 0 active microservice or container metrics.")
            except Exception as exc:
                notes.append(f"Stage 3 FAIL: Signal query failed: {exc}")

        # Stage 4: Target-Specific Telemetry Verified with Freshness Check
        target_telemetry_verified = False
        services_to_check = target_services or capabilities.detected_services

        if signals_available and prom_client and services_to_check:
            now_ts = time.time()
            for svc in services_to_check:
                verif = self.verify_target(svc, namespace=namespace, prom_client=prom_client, current_time=now_ts)
                target_verifications[svc] = verif

                if verif.verified:
                    monitored_services.append(svc)
                else:
                    unmonitored_services.append(svc)

            target_telemetry_verified = len(monitored_services) > 0 and len(unmonitored_services) == 0
            if len(monitored_services) > 0:
                notes.append(
                    f"Stage 4 PASS: Telemetry verified and fresh for {len(monitored_services)} target service(s): {', '.join(monitored_services)}."
                )
            if unmonitored_services:
                notes.append(
                    f"Stage 4 WARNING: {len(unmonitored_services)} service(s) unverified or stale: {', '.join(unmonitored_services)}."
                )
        elif services_to_check:
            for svc in services_to_check:
                verif = TargetTelemetryVerification(
                    service=svc,
                    verified=False,
                    is_stale=True,
                    status_reason="Prometheus backend is unreachable or contains zero metric series.",
                )
                target_verifications[svc] = verif
            unmonitored_services.extend(services_to_check)
            notes.append(
                f"Stage 4 NOTICE: Telemetry backend offline or holding 0 signals; all {len(unmonitored_services)} services are unmonitored."
            )
        elif not services_to_check:
            notes.append("Stage 4 SKIPPED: No target microservices detected or specified to verify.")

        return TelemetryReadiness(
            config_detected=config_detected,
            provider_reachable=provider_reachable,
            provider_url=self.prometheus_url if provider_reachable else None,
            signals_available=signals_available,
            target_telemetry_verified=target_telemetry_verified,
            active_providers=active_providers,
            monitored_services=monitored_services,
            unmonitored_services=unmonitored_services,
            readiness_notes=notes,
            target_verifications=target_verifications,
        )

    def verify_target(
        self,
        service: str,
        namespace: str = "chaos-demo",
        prom_client=None,
        current_time: Optional[float] = None,
    ) -> TargetTelemetryVerification:
        """
        Verify metric presence, label accuracy, sample timestamps, and freshness for a specific target.
        """
        if prom_client is None:
            try:
                from src.tools import prometheus_tools
                prom_client = prometheus_tools.get_prometheus_client(self.prometheus_url)
            except Exception as e:
                return TargetTelemetryVerification(
                    service=service,
                    verified=False,
                    status_reason=f"Failed connecting to Prometheus: {e}",
                )

        now_ts = current_time or time.time()
        safe_svc = service.replace("\\", "\\\\").replace('"', '\\"')

        # Detailed target queries returning time-series values with metric labels and timestamp
        candidate_queries = [
            (
                f'istio_requests_total{{destination_service_name="{safe_svc}"}}',
                "istio_requests_total",
                "destination_service_name",
            ),
            (
                f'http_requests_total{{service="{safe_svc}"}}',
                "http_requests_total",
                "service",
            ),
            (
                f'container_cpu_usage_seconds_total{{namespace="{namespace}",pod=~"{safe_svc}.*"}}',
                "container_cpu_usage_seconds_total",
                "pod",
            ),
            (
                f'istio_tcp_connections_opened_total{{destination_service_name="{safe_svc}"}}',
                "istio_tcp_connections_opened_total",
                "destination_service_name",
            ),
        ]

        found_metrics: List[str] = []
        matched_labels: Dict[str, str] = {}
        sample_count = 0
        latest_timestamp: Optional[float] = None

        for query_str, metric_name, expected_label_key in candidate_queries:
            try:
                res = prom_client.custom_query(query=query_str)
                if res and isinstance(res, list):
                    sample_count += len(res)
                    for item in res:
                        metric_meta = item.get("metric", {})
                        val_entry = item.get("value")
                        if val_entry and len(val_entry) >= 2:
                            ts = float(val_entry[0])
                            if latest_timestamp is None or ts > latest_timestamp:
                                latest_timestamp = ts

                        # Verify label matches target service
                        actual_label_val = metric_meta.get(expected_label_key, "")
                        if safe_svc.lower() in actual_label_val.lower():
                            matched_labels[expected_label_key] = actual_label_val
                            if metric_name not in found_metrics:
                                found_metrics.append(metric_name)
            except Exception as err:
                logger.debug("Query '%s' failed: %s", query_str, err)

        # Evaluate freshness and validity
        if not found_metrics:
            return TargetTelemetryVerification(
                service=service,
                verified=False,
                sample_count=0,
                is_stale=True,
                status_reason=(
                    f"No active metrics found for service '{service}' in Prometheus. "
                    "Missing metrics cannot be counted as healthy."
                ),
            )

        freshness_secs = (now_ts - latest_timestamp) if latest_timestamp else None
        is_stale = False
        if freshness_secs is not None and freshness_secs > STALE_THRESHOLD_SECONDS:
            is_stale = True

        if is_stale:
            return TargetTelemetryVerification(
                service=service,
                verified=False,
                metric_names_found=found_metrics,
                last_timestamp=latest_timestamp,
                freshness_seconds=round(freshness_secs, 1) if freshness_secs else None,
                sample_count=sample_count,
                is_stale=True,
                matched_labels=matched_labels,
                status_reason=(
                    f"Metrics for service '{service}' are STALE ({freshness_secs:.0f}s old > {STALE_THRESHOLD_SECONDS:.0f}s limit). "
                    "Live chaos requires active, fresh telemetry."
                ),
            )

        return TargetTelemetryVerification(
            service=service,
            verified=True,
            metric_names_found=found_metrics,
            last_timestamp=latest_timestamp,
            freshness_seconds=round(freshness_secs, 1) if freshness_secs else None,
            sample_count=sample_count,
            is_stale=False,
            matched_labels=matched_labels,
            status_reason=f"Active fresh telemetry verified across {len(found_metrics)} metric series.",
        )
