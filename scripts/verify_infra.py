#!/usr/bin/env python3
"""
Pre-flight infrastructure verification script.

Checks that all dependencies (Kubernetes, Prometheus, Chaos Mesh, API keys,
metric naming) are correctly configured before running live experiments.

Usage:
    python -m scripts.verify_infra
    python main.py verify
"""
from __future__ import annotations

import os
import sys
from importlib.util import find_spec
from typing import List, Tuple


def _check_pass(label: str) -> None:
    print(f"  ✅  {label}")


def _check_fail(label: str, detail: str) -> None:
    print(f"  ❌  {label}")
    print(f"      → {detail}")


def _check_warn(label: str, detail: str) -> None:
    print(f"  ⚠️  {label}")
    print(f"      → {detail}")


def _split_key_entries(raw: str) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.replace("\n", ",").split(",") if part.strip()]


def _provider_keys(provider: str) -> list[str]:
    provider = (provider or "").strip().lower()
    env_names = {
        "anthropic": ("ANTHROPIC_API_KEYS", "ANTHROPIC_API_KEY"),
        "gemini": ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "openai": ("OPENAI_API_KEYS", "OPENAI_API_KEY"),
    }
    keys: list[str] = []
    seen: set[str] = set()
    for env_name in env_names.get(provider, ()):
        for key in _split_key_entries(os.getenv(env_name, "")):
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def check_api_key(live: bool = False) -> bool:
    """Check credentials and adapter for the selected LLM provider, optionally running a live probe."""
    from src.agents.llm_client import check_llm_connectivity, get_configured_provider

    provider, has_key = get_configured_provider()
    res = check_llm_connectivity(live=live)

    if not res["config_exists"]:
        _check_fail(f"{provider.title()} API key not set", f"Set credentials for {provider} in .env")
        return False
    if not res["sdk_available"]:
        _check_fail(f"{provider.title()} adapter not installed", f"Install project dependencies for {provider}")
        return False

    key_count = res.get("configured_key_count", len(_provider_keys(provider)))
    key_summary = f"{key_count} key(s) configured"
    if not live:
        _check_pass(f"{provider.title()} configuration is valid ({key_summary}; adapter installed; model: {res['model']}; live check skipped)")
        return True

    if res["live_success"]:
        _check_pass(f"{provider.title()} live connectivity verified in {res['latency_seconds']}s (Model: {res['model']}; {key_summary})")
        return True
    else:
        _check_fail(f"{provider.title()} live API call failed [{res.get('error_category')}]", res.get("error_detail", "Connection failed"))
        return False


def check_kubernetes() -> bool:
    """Check that the Kubernetes cluster is reachable."""
    try:
        from src.tools.kubernetes_tools import load_kube_clients, list_pods
        from src.config import K8S

        core_v1, apps_v1 = load_kube_clients()
        pods = list_pods(core_v1, namespace=K8S.namespace)
        running = sum(1 for p in pods if p["phase"] == "Running")
        total = len(pods)

        if total == 0:
            _check_fail(
                f"Kubernetes reachable but no pods in namespace '{K8S.namespace}'",
                f"Deploy Online Boutique: kubectl apply -f kubernetes-manifests/ -n {K8S.namespace}"
            )
            return False

        if running < total:
            _check_warn(
                f"Kubernetes: {running}/{total} pods Running in '{K8S.namespace}'",
                "Some pods are not Running — check with: kubectl get pods -n " + K8S.namespace
            )
        else:
            _check_pass(f"Kubernetes: {running}/{total} pods Running in '{K8S.namespace}' (context: {K8S.context})")

        # List service names for reference
        service_names = sorted({p["labels"].get("app", "?") for p in pods})
        print(f"      Services found: {', '.join(service_names)}")
        return True

    except Exception as e:
        _check_fail("Kubernetes cluster not reachable", str(e))
        return False


def check_chaos_mesh() -> bool:
    """Check that Chaos Mesh CRDs are installed."""
    try:
        from kubernetes import client as k8s_client
        from src.tools.kubernetes_tools import load_kube_clients
        from src.config import CHAOS_MESH

        load_kube_clients()
        api_ext = k8s_client.ApiextensionsV1Api()
        crds = api_ext.list_custom_resource_definition()
        chaos_crds = [c.metadata.name for c in crds.items if "chaos-mesh.org" in c.metadata.name]

        if len(chaos_crds) >= 3:
            _check_pass(f"Chaos Mesh CRDs installed ({len(chaos_crds)} found)")
            for crd in sorted(chaos_crds)[:6]:
                print(f"      - {crd}")
            return True
        else:
            _check_fail(
                "Chaos Mesh CRDs not found",
                "Install: helm install chaos-mesh chaos-mesh/chaos-mesh -n chaos-mesh --create-namespace"
            )
            return False

    except Exception as e:
        _check_fail("Could not check Chaos Mesh CRDs", str(e))
        return False


def check_prometheus() -> bool:
    """Check that Prometheus is reachable and returning data."""
    try:
        from src.tools.prometheus_tools import get_prometheus_client
        from src.config import PROMETHEUS

        prom = get_prometheus_client()
        # Simple probe: query for up metric
        result = prom.custom_query(query="up")
        if result:
            target_count = len(result)
            _check_pass(f"Prometheus reachable at {PROMETHEUS.url} ({target_count} targets up)")
            return True
        else:
            _check_warn(
                f"Prometheus reachable at {PROMETHEUS.url} but 'up' returned no data",
                "Check scrape configs or wait for initial scrape"
            )
            return True

    except Exception as e:
        _check_fail(
            "Prometheus not reachable",
            f"{e}\n      Port-forward: kubectl -n chaos-demo port-forward svc/prometheus-server 9090:80"
        )
        return False


def check_metric_scheme() -> str:
    """Auto-detect and report which metric naming convention is available."""
    try:
        from src.tools.prometheus_tools import get_prometheus_client, detect_metric_scheme, reset_detected_scheme
        from src.config import MetricScheme

        reset_detected_scheme()  # force fresh detection
        prom = get_prometheus_client()
        scheme = detect_metric_scheme(prom)

        if scheme == MetricScheme.ISTIO:
            _check_pass("Metric scheme in use: ISTIO")
            print("      Queries will use: istio_requests_total{destination_service_name=...}")
        elif scheme == MetricScheme.APP_NATIVE:
            _check_pass("Metric scheme in use: APP_NATIVE")
            print("      Queries will use: http_requests_total{service=...}")
        else:
            _check_warn("Metric scheme: could not auto-detect", "Set CHAOS_METRIC_SCHEME in .env")

        return scheme.value

    except Exception as e:
        _check_warn("Metric scheme detection failed", str(e))
        return "unknown"


def check_env_config() -> bool:
    """Report key configuration values."""
    from src.config import MODEL, K8S, PROMETHEUS, SAFETY, EVAL

    provider = os.getenv("CHAOS_LLM_PROVIDER", "").strip().lower()
    has_anthropic_key = bool(os.getenv("ANTHROPIC_API_KEY"))
    has_gemini_key = bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    has_openai_key = bool(os.getenv("OPENAI_API_KEY"))
    if not provider:
        if has_gemini_key and not has_anthropic_key:
            provider = "gemini"
        elif has_openai_key and not has_anthropic_key:
            provider = "openai"
        else:
            provider = "anthropic"

    models = {
        "gemini": ("gemini-3.8-flash", "gemini-3.8-flash"),
        "openai": ("gpt-4o", "gpt-4o-mini"),
        "anthropic": (MODEL.reasoning_model, MODEL.monitor_model),
    }
    reasoning_model, monitor_model = models.get(
        provider, (MODEL.reasoning_model, MODEL.monitor_model)
    )

    _check_pass("Configuration summary:")
    print(f"      LLM provider:      {provider}")
    print(f"      Reasoning model:   {reasoning_model}")
    print(f"      Monitor model:     {monitor_model}")
    print(f"      Namespace:         {K8S.namespace}")
    print(f"      Kube context:      {K8S.context}")
    print(f"      Prometheus URL:    {PROMETHEUS.url}")
    print(f"      Max blast radius:  {SAFETY.max_blast_radius_fraction:.0%}")
    print(f"      Max cycles/scenario: {SAFETY.max_cycles_per_scenario}")
    print(f"      Results dir:       {EVAL.results_dir}")
    return True


def run_all_checks(live_llm: bool = False) -> bool:
    """Run all pre-flight checks and return True if all pass."""
    print(f"\n{'='*70}")
    print(f"  INFRASTRUCTURE PRE-FLIGHT CHECK")
    print(f"{'='*70}\n")

    results: List[Tuple[str, bool]] = []

    results.append(("Configuration", check_env_config()))
    print()
    results.append(("API Key", check_api_key(live=live_llm)))
    print()
    results.append(("Kubernetes", check_kubernetes()))
    print()
    results.append(("Chaos Mesh", check_chaos_mesh()))
    print()
    results.append(("Prometheus", check_prometheus()))
    print()
    check_metric_scheme()

    print(f"\n{'='*70}")
    all_passed = all(ok for _, ok in results)
    if all_passed:
        print("  ALL CHECKS PASSED ✅  — Ready for live experiments")
    else:
        failed = [name for name, ok in results if not ok]
        print(f"  SOME CHECKS FAILED ❌  — Fix: {', '.join(failed)}")
    print(f"{'='*70}\n")

    return all_passed


if __name__ == "__main__":
    live = "--live-llm" in sys.argv
    success = run_all_checks(live_llm=live)
    sys.exit(0 if success else 1)
