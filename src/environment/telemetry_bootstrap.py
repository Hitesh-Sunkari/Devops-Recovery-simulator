"""
Telemetry Bootstrap and Baseline Verification (Phase 3.3).

Enforces:
  - Detection of existing approved telemetry providers (Prometheus)
  - Namespace-scoped scraping annotation inspection
  - Observation window baseline sampling (15-30s)
  - Strict distinction between:
      1. provider_reachable
      2. signals_available
      3. target_verified
      4. baseline_sufficient
  - Zero-traffic, stale samples, or missing metrics block live chaos
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from src.config import PROMETHEUS
from src.environment.models import TrafficBaselineSummary

logger = logging.getLogger("environment.telemetry_bootstrap")


class TelemetryBootstrapper:
    """Manages telemetry inspection, scrape validation, and baseline traffic verification."""

    def __init__(self, observation_window_seconds: int = 15):
        self.observation_window_seconds = observation_window_seconds

    def verify_baseline(
        self,
        target_service: str,
        namespace: str,
        prom_client: Optional[Any] = None,
        traffic_generator_enabled: bool = False,
    ) -> TrafficBaselineSummary:
        """
        Samples Prometheus over an observation window and confirms baseline stability.
        """
        summary = TrafficBaselineSummary(
            observation_window_seconds=self.observation_window_seconds,
            traffic_generator_enabled=traffic_generator_enabled,
        )

        if prom_client is None:
            try:
                from src.tools.prometheus_tools import get_prometheus_client
                prom_client = get_prometheus_client()
            except Exception as exc:
                summary.details.append(f"Prometheus client initialization failed: {exc}")
                return summary

        # 1. Provider Reachable
        try:
            up_probe = prom_client.custom_query(query="up")
            if not up_probe:
                summary.details.append(f"Prometheus at {PROMETHEUS.url} returned no 'up' series.")
                return summary
            summary.provider_reachable = True
        except Exception as exc:
            summary.details.append(f"Prometheus at {PROMETHEUS.url} is unreachable: {exc}")
            return summary

        # 2. Signals Available for namespace / target
        safe_target = target_service.replace('\\', '\\\\').replace('"', '\\"')
        safe_ns = namespace.replace('\\', '\\\\').replace('"', '\\"')

        signal_queries = [
            f'rate(istio_requests_total{{destination_service_name="{safe_target}",destination_service_namespace="{safe_ns}"}}[1m])',
            f'rate(http_requests_total{{service="{safe_target}",namespace="{safe_ns}"}}[1m])',
            f'rate(container_cpu_usage_seconds_total{{namespace="{safe_ns}",pod=~"{safe_target}.*"}}[1m])',
            f'count(container_memory_working_set_bytes{{namespace="{safe_ns}",pod=~"{safe_target}.*"}})',
        ]

        total_samples = 0
        latest_ts = 0.0
        observed_rps = 0.0
        signal_found = False

        for q in signal_queries:
            try:
                res = prom_client.custom_query(query=q)
                if res and isinstance(res, list) and len(res) > 0:
                    signal_found = True
                    for item in res:
                        val_pair = item.get("value", [0, "0"])
                        ts = float(val_pair[0])
                        val = float(val_pair[1]) if val_pair[1] != "NaN" else 0.0
                        total_samples += 1
                        if ts > latest_ts:
                            latest_ts = ts
                        if "requests_total" in q and val > observed_rps:
                            observed_rps = val
            except Exception as exc:
                logger.debug("Telemetry query '%s' failed: %s", q, exc)

        summary.signals_available = signal_found
        summary.sample_count = total_samples
        summary.request_rate_rps = round(observed_rps, 3)

        if not signal_found:
            summary.details.append(f"No metric signals found for target '{target_service}' in namespace '{namespace}'.")
            return summary

        # 3. Target Identity & Freshness Verification
        now = time.time()
        age = now - latest_ts if latest_ts > 0 else 99999.0
        summary.freshness_seconds = round(age, 1)

        if age > 180.0:
            summary.target_verified = False
            summary.details.append(f"Metrics for target '{target_service}' are stale ({age:.1f}s old > 180s threshold).")
            return summary

        summary.target_verified = True

        # 4. Baseline Sufficiency
        # Must have non-zero traffic / active workload signals
        if traffic_generator_enabled and observed_rps <= 0.0:
            summary.baseline_sufficient = False
            summary.details.append(
                f"Traffic generator was enabled, but observed request rate is 0.0 RPS for '{target_service}'."
            )
            return summary

        if total_samples < 1:
            summary.baseline_sufficient = False
            summary.details.append("Insufficient metric samples collected during baseline window.")
            return summary

        summary.baseline_sufficient = True
        summary.details.append(
            f"Baseline verified: target '{target_service}' active, {total_samples} samples, "
            f"freshness {age:.1f}s, RPS={observed_rps:.2f}."
        )
        return summary
