"""
Tests for Phase 3.3 — Disposable Environment Provisioning and Safe Chaos Pipeline.
"""
from __future__ import annotations

import time
import pytest
from unittest.mock import MagicMock, patch

from src.environment.models import (
    ClusterContextInfo,
    DisposableEnvironmentRecord,
    LifecycleState,
    SafetyBudget,
)
from src.environment.cluster_gate import ClusterGate
from src.environment.manifest_sanitizer import ManifestSanitizer
from src.environment.telemetry_bootstrap import TelemetryBootstrapper
from src.environment.disposable_manager import DisposableEnvironmentManager
from src.environment.chaos_authorizer import ChaosAuthorizer
from src.onboarding.service import OnboardingService


# --------------------------------------------------------------------------- #
# 1. Operator Approval & Cluster Identity Safeguards
# --------------------------------------------------------------------------- #

def test_missing_operator_approval_rejected():
    gate = ClusterGate()
    ctx = ClusterContextInfo(
        context_name="minikube",
        cluster_name="minikube",
        api_endpoint="https://127.0.0.1:8443",
        is_safe_disposable=True,
    )
    # Empty operator identity must be rejected
    ok, rec, msg = gate.request_approval(
        repo_url="https://github.com/example/repo",
        repo_commit="abc1234",
        context_info=ctx,
        operator_identity="",
    )
    assert not ok
    assert rec is None
    assert "operator_identity is required" in msg


def test_production_context_rejection():
    gate = ClusterGate()
    disallowed_contexts = [
        "gke_prod_us-central1_prod-cluster",
        "production-east",
        "aws-live-workloads",
        "corp-main-cluster",
    ]
    for ctx_name in disallowed_contexts:
        with patch("kubernetes.config.list_kube_config_contexts", return_value=([{"name": ctx_name, "context": {"cluster": ctx_name}}], {"name": ctx_name, "context": {"cluster": ctx_name}})):
            info = gate.inspect_current_context()
            assert not info.is_safe_disposable
            assert "strictly prohibited" in (info.rejection_reason or "")


def test_safe_context_approved_with_unique_namespace():
    gate = ClusterGate()
    ctx = ClusterContextInfo(
        context_name="minikube",
        cluster_name="minikube",
        api_endpoint="https://127.0.0.1:8443",
        is_safe_disposable=True,
    )
    ok, rec, msg = gate.request_approval(
        repo_url="https://github.com/example/repo",
        repo_commit="abc1234",
        context_info=ctx,
        operator_identity="devops-engineer@company.org",
        operator_notes="Validating service recovery in sandbox",
    )
    assert ok
    assert rec is not None
    assert rec.run_id != ""
    assert rec.namespace.startswith("chaos-sandbox-")
    assert rec.state == LifecycleState.APPROVED
    assert rec.operator_identity == "devops-engineer@company.org"


# --------------------------------------------------------------------------- #
# 2. Manifest Sanitizer & Security Budget
# --------------------------------------------------------------------------- #

def test_reject_cluster_scoped_resources():
    sanitizer = ManifestSanitizer()
    unsafe_yaml = """
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: privileged-cluster-reader
rules:
- apiGroups: ["*"]
  resources: ["*"]
  verbs: ["*"]
---
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: customcrds.example.com
spec:
  group: example.com
"""
    res = sanitizer.sanitize_and_validate(unsafe_yaml, target_namespace="chaos-sandbox-1234")
    assert not res.is_safe
    assert len(res.rejected_resources) == 2
    assert any("ClusterRole" in v for v in res.violations)
    assert any("CustomResourceDefinition" in v for v in res.violations)


def test_reject_privileged_and_host_security():
    sanitizer = ManifestSanitizer()
    unsafe_workload = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: dangerous-pod
spec:
  replicas: 1
  template:
    spec:
      hostNetwork: true
      hostPID: true
      hostIPC: true
      volumes:
      - name: host-root
        hostPath:
          path: /
      containers:
      - name: root-container
        image: alpine
        securityContext:
          privileged: true
          capabilities:
            add: ["SYS_ADMIN"]
"""
    res = sanitizer.sanitize_and_validate(unsafe_workload, target_namespace="chaos-sandbox-1234")
    assert not res.is_safe
    assert any("hostNetwork" in v for v in res.violations)
    assert any("hostPID" in v for v in res.violations)
    assert any("hostIPC" in v for v in res.violations)
    assert any("hostPath" in v for v in res.violations)
    assert any("privileged" in v for v in res.violations)


def test_reject_excessive_resource_budget():
    budget = SafetyBudget(max_cpu_cores=2.0, max_memory_gib=4.0, max_pods=10)
    sanitizer = ManifestSanitizer(budget=budget)
    greedy_yaml = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: huge-service
spec:
  replicas: 5
  template:
    spec:
      containers:
      - name: worker
        image: worker:v1
        resources:
          requests:
            cpu: "1000m"
            memory: "2Gi"
"""
    # 5 replicas * 1 CPU = 5.0 CPU (> 2.0 ceiling), 5 * 2Gi = 10Gi (> 4.0 ceiling)
    res = sanitizer.sanitize_and_validate(greedy_yaml, target_namespace="chaos-sandbox-1234")
    assert not res.is_safe
    assert res.budget_exceeded
    assert res.estimated_cpu_cores == 5.0
    assert res.estimated_memory_gib == 10.0


def test_accept_safe_manifests_with_namespace_rewrite():
    sanitizer = ManifestSanitizer()
    safe_yaml = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: frontend
  namespace: default
spec:
  replicas: 2
  template:
    spec:
      containers:
      - name: server
        image: gcr.io/demo/frontend:v1
        resources:
          requests:
            cpu: "100m"
            memory: "128Mi"
---
apiVersion: v1
kind: Service
metadata:
  name: frontend
spec:
  ports:
  - port: 80
"""
    res = sanitizer.sanitize_and_validate(safe_yaml, target_namespace="chaos-sandbox-testrun")
    assert res.is_safe
    assert len(res.accepted_resources) == 2
    # Verify namespace was rewritten to target sandbox
    for r in res.accepted_resources:
        assert r["metadata"]["namespace"] == "chaos-sandbox-testrun"
        assert r["metadata"]["labels"]["app.kubernetes.io/managed-by"] == "devops-recovery-simulator"
        assert r["metadata"]["labels"]["chaos.devops.io/ephemeral"] == "true"


# --------------------------------------------------------------------------- #
# 3. Disposable Lifecycle & Rollback on Failure
# --------------------------------------------------------------------------- #

def test_provisioning_and_quota_creation():
    mock_core = MagicMock()
    mock_apps = MagicMock()
    manager = DisposableEnvironmentManager(core_v1=mock_core, apps_v1=mock_apps)

    record = DisposableEnvironmentRecord(
        run_id="run9999",
        namespace="chaos-sandbox-run9999",
        state=LifecycleState.APPROVED,
    )

    ok, msg = manager.provision_namespace(record)
    assert ok
    assert record.state == LifecycleState.PROVISIONING
    assert mock_core.create_namespace.called
    assert mock_core.create_namespaced_resource_quota.called
    assert mock_core.create_namespaced_limit_range.called
    assert len(record.owned_resources) == 3


def test_deployment_failure_triggers_cleanup_rollback():
    mock_core = MagicMock()
    mock_apps = MagicMock()
    # Simulate API failure during deployment
    mock_apps.create_namespaced_deployment.side_effect = Exception("API Server rejected image reference")

    manager = DisposableEnvironmentManager(core_v1=mock_core, apps_v1=mock_apps)
    record = DisposableEnvironmentRecord(
        run_id="run8888",
        namespace="chaos-sandbox-run8888",
        state=LifecycleState.PROVISIONING,
    )

    safe_yaml = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: test-deploy
spec:
  replicas: 1
  template:
    spec:
      containers:
      - name: c1
        image: valid-image:v1
"""
    # Mock read_namespace to return matching run_id for cleanup
    ns_mock = MagicMock()
    ns_mock.metadata.labels = {"chaos.devops.io/run-id": "run8888"}
    mock_core.read_namespace.return_value = ns_mock

    ok, msg = manager.deploy_manifests(record, safe_yaml)
    assert not ok
    assert record.state == LifecycleState.CLEANED  # Rolled back
    assert mock_core.delete_namespace.called


# --------------------------------------------------------------------------- #
# 4. Telemetry Bootstrap & Baseline Traffic Gating
# --------------------------------------------------------------------------- #

def test_telemetry_missing_or_unreachable():
    bootstrapper = TelemetryBootstrapper()
    mock_prom = MagicMock()
    mock_prom.custom_query.return_value = []  # No 'up' metrics

    summary = bootstrapper.verify_baseline(
        target_service="frontend",
        namespace="chaos-sandbox-test",
        prom_client=mock_prom,
    )
    assert not summary.provider_reachable
    assert not summary.signals_available
    assert not summary.baseline_sufficient


def test_telemetry_stale_samples_blocked():
    bootstrapper = TelemetryBootstrapper()
    mock_prom = MagicMock()
    old_ts = time.time() - 350.0  # 350s old (> 180s freshness threshold)

    def mock_query(query):
        if query == "up":
            return [{"value": [time.time(), "1"]}]
        return [{"value": [old_ts, "10.5"]}]

    mock_prom.custom_query.side_effect = mock_query

    summary = bootstrapper.verify_baseline(
        target_service="cartservice",
        namespace="chaos-sandbox-test",
        prom_client=mock_prom,
    )
    assert summary.provider_reachable
    assert summary.signals_available
    assert not summary.target_verified  # Stale!
    assert not summary.baseline_sufficient
    assert summary.freshness_seconds >= 300.0


def test_telemetry_zero_traffic_baseline():
    bootstrapper = TelemetryBootstrapper()
    mock_prom = MagicMock()
    recent_ts = time.time() - 10.0

    def mock_query(query):
        if query == "up":
            return [{"value": [time.time(), "1"]}]
        if "rate(" in query:
            return [{"value": [recent_ts, "0.0"]}]  # 0.0 RPS
        return [{"value": [recent_ts, "100"]}]

    mock_prom.custom_query.side_effect = mock_query

    summary = bootstrapper.verify_baseline(
        target_service="frontend",
        namespace="chaos-sandbox-test",
        prom_client=mock_prom,
        traffic_generator_enabled=True,
    )
    assert summary.provider_reachable
    assert summary.signals_available
    assert summary.target_verified
    assert not summary.baseline_sufficient  # Zero traffic with generator enabled!
    assert any("0.0 RPS" in d for d in summary.details)


# --------------------------------------------------------------------------- #
# 5. Live-Chaos Authorization Gate
# --------------------------------------------------------------------------- #

def test_chaos_blocked_when_operator_not_approved():
    authorizer = ChaosAuthorizer()
    rec = DisposableEnvironmentRecord(
        run_id="run1111",
        namespace="chaos-sandbox-run1111",
        state=LifecycleState.READY,
        cluster_info=ClusterContextInfo("minikube", "minikube", "http://127.0.0.1", is_safe_disposable=True),
    )
    res = authorizer.authorize_experiment(
        record=rec,
        target_service="frontend",
        fault_category="pod_termination",
        blast_radius_fraction=0.1,
        operator_approved=False,  # NOT approved
    )
    assert not res.authorized
    assert any("operator approval has not been granted" in r for r in res.block_reasons)


def test_chaos_blocked_when_env_not_ready():
    authorizer = ChaosAuthorizer()
    rec = DisposableEnvironmentRecord(
        run_id="run1111",
        namespace="chaos-sandbox-run1111",
        state=LifecycleState.DEPLOYING,  # Still deploying!
        cluster_info=ClusterContextInfo("minikube", "minikube", "http://127.0.0.1", is_safe_disposable=True),
    )
    res = authorizer.authorize_experiment(
        record=rec,
        target_service="frontend",
        fault_category="pod_termination",
        blast_radius_fraction=0.1,
        operator_approved=True,
    )
    assert not res.authorized
    assert any("must be READY" in r for r in res.block_reasons)


def test_chaos_blocked_on_unverified_target():
    authorizer = ChaosAuthorizer()
    rec = DisposableEnvironmentRecord(
        run_id="run1111",
        namespace="chaos-sandbox-run1111",
        state=LifecycleState.READY,
        cluster_info=ClusterContextInfo("minikube", "minikube", "http://127.0.0.1", is_safe_disposable=True),
    )
    matched_targets = ["frontend", "cartservice"]
    res = authorizer.authorize_experiment(
        record=rec,
        target_service="unknown-payment-service",  # Unverified!
        fault_category="pod_termination",
        blast_radius_fraction=0.1,
        operator_approved=True,
        matched_targets=matched_targets,
    )
    assert not res.authorized
    assert any("not verified in runtime discovery" in r for r in res.block_reasons)


def test_chaos_blocked_on_excessive_blast_radius():
    authorizer = ChaosAuthorizer()
    rec = DisposableEnvironmentRecord(
        run_id="run1111",
        namespace="chaos-sandbox-run1111",
        state=LifecycleState.READY,
        cluster_info=ClusterContextInfo("minikube", "minikube", "http://127.0.0.1", is_safe_disposable=True),
    )
    res = authorizer.authorize_experiment(
        record=rec,
        target_service="frontend",
        fault_category="pod_termination",
        blast_radius_fraction=0.65,  # Exceeds 0.30 ceiling!
        operator_approved=True,
    )
    assert not res.authorized
    assert any("exceeds safety ceiling" in r for r in res.block_reasons)


# --------------------------------------------------------------------------- #
# 6. Safe Cleanup & Ownership Isolation
# --------------------------------------------------------------------------- #

def test_cleanup_refuses_to_delete_unowned_namespace():
    mock_core = MagicMock()
    mock_apps = MagicMock()
    manager = DisposableEnvironmentManager(core_v1=mock_core, apps_v1=mock_apps)

    record = DisposableEnvironmentRecord(
        run_id="run-aaa",
        namespace="chaos-sandbox-other",
        state=LifecycleState.READY,
    )

    # Namespace has DIFFERENT run-id label
    foreign_ns = MagicMock()
    foreign_ns.metadata.labels = {"chaos.devops.io/run-id": "run-FOREIGN"}
    mock_core.read_namespace.return_value = foreign_ns

    ok, msg = manager.cleanup_environment(record)
    assert not ok
    assert not mock_core.delete_namespace.called
    assert "does not match run_id" in msg


def test_detect_orphaned_sandboxes_non_destructive():
    mock_core = MagicMock()
    mock_apps = MagicMock()
    manager = DisposableEnvironmentManager(core_v1=mock_core, apps_v1=mock_apps)

    ns1 = MagicMock()
    ns1.metadata.name = "chaos-sandbox-orphaned1"
    ns1.metadata.labels = {"chaos.devops.io/run-id": "old1", "app.kubernetes.io/managed-by": "devops-recovery-simulator"}
    ns1.metadata.creation_timestamp = "2026-10-27T10:00:00Z"

    ns2 = MagicMock()
    ns2.metadata.name = "kube-system"
    ns2.metadata.labels = {}

    mock_core.list_namespace.return_value.items = [ns1, ns2]

    orphans = manager.detect_orphaned_sandboxes()
    assert len(orphans) == 1
    assert orphans[0]["namespace"] == "chaos-sandbox-orphaned1"
    assert orphans[0]["run_id"] == "old1"
    # Verify no deletion was executed
    assert not mock_core.delete_namespace.called


def test_authorizer_full_pass_when_all_conditions_met():
    authorizer = ChaosAuthorizer()
    rec = DisposableEnvironmentRecord(
        run_id="run-pass-1",
        namespace="chaos-sandbox-pass-1",
        state=LifecycleState.READY,
        cluster_info=ClusterContextInfo("minikube", "minikube", "http://127.0.0.1", is_safe_disposable=True),
    )
    from src.environment.models import TrafficBaselineSummary
    tel = TrafficBaselineSummary(
        provider_reachable=True,
        signals_available=True,
        target_verified=True,
        baseline_sufficient=True,
        request_rate_rps=15.4,
        sample_count=20,
        freshness_seconds=5.0,
    )
    res = authorizer.authorize_experiment(
        record=rec,
        target_service="frontend",
        fault_category="pod_termination",
        blast_radius_fraction=0.15,
        operator_approved=True,
        matched_targets=["frontend", "cartservice"],
        telemetry_summary=tel,
    )
    assert res.authorized
    assert res.deployment_ready
    assert res.chaos_ready
    assert len(res.block_reasons) == 0


def test_authorizer_distinguishes_deployment_ready_from_chaos_ready():
    authorizer = ChaosAuthorizer()
    rec = DisposableEnvironmentRecord(
        run_id="run-partial-1",
        namespace="chaos-sandbox-partial-1",
        state=LifecycleState.READY,  # Deployment is intact and ready
        cluster_info=ClusterContextInfo("minikube", "minikube", "http://127.0.0.1", is_safe_disposable=True),
    )
    from src.environment.models import TrafficBaselineSummary
    # Telemetry baseline insufficient (e.g. 0 RPS traffic)
    tel = TrafficBaselineSummary(
        provider_reachable=True,
        signals_available=True,
        target_verified=True,
        baseline_sufficient=False,
        request_rate_rps=0.0,
        sample_count=5,
        freshness_seconds=10.0,
        details=["Traffic generator was enabled, but observed request rate is 0.0 RPS."],
    )
    res = authorizer.authorize_experiment(
        record=rec,
        target_service="frontend",
        fault_category="pod_termination",
        blast_radius_fraction=0.10,
        operator_approved=True,
        matched_targets=["frontend"],
        telemetry_summary=tel,
    )
    # Crucial Phase 3.3 invariant: Deployment is ready, but Chaos is strictly blocked
    assert res.deployment_ready
    assert not res.chaos_ready
    assert not res.authorized
    assert any("traffic baseline is insufficient" in r for r in res.block_reasons)


def test_onboarding_service_disposable_env_lifecycle():
    service = OnboardingService()
    mock_core = MagicMock()
    mock_apps = MagicMock()
    service.env_manager.core_v1 = mock_core
    service.env_manager.apps_v1 = mock_apps

    # 1. Operator approval
    with patch.object(service.cluster_gate, "inspect_current_context", return_value=ClusterContextInfo("minikube", "minikube", "http://127.0.0.1", is_safe_disposable=True)):
        ok, rec, msg = service.request_disposable_env(
            operator_identity="sre-lead",
            operator_notes="Validation run",
        )
        assert ok
        assert rec is not None
        run_id = rec.run_id

    # 2. Provisioning
    ok, msg = service.provision_disposable_env(run_id)
    assert ok
    assert mock_core.create_namespace.called

    # 3. Deploy
    manifest = """
apiVersion: v1
kind: Service
metadata:
  name: frontend
spec:
  ports:
  - port: 80
"""
    ok, msg = service.deploy_to_disposable_env(run_id, manifest_yaml=manifest)
    assert ok
    assert mock_core.create_namespaced_service.called

    # 4. Telemetry verification transitions state to READY
    from src.environment.models import TrafficBaselineSummary
    with patch.object(service.env_manager.telemetry_bootstrapper, "verify_baseline", return_value=TrafficBaselineSummary(
        provider_reachable=True,
        signals_available=True,
        target_verified=True,
        baseline_sufficient=True,
        request_rate_rps=10.0,
        sample_count=10,
        freshness_seconds=5.0,
    )):
        ok, msg = service.verify_disposable_telemetry(run_id, target_service="frontend")
        assert ok

    # 5. Authorize chaos gate test
    gate = service.authorize_chaos_experiment(
        run_id=run_id,
        target_service="frontend",
        fault_category="pod_termination",
        blast_radius_fraction=0.1,
        operator_approved=True,
    )
    assert gate.deployment_ready
    assert gate.chaos_ready

    # 6. Cleanup
    ns_mock = MagicMock()
    ns_mock.metadata.labels = {"chaos.devops.io/run-id": run_id}
    mock_core.read_namespace.return_value = ns_mock

    ok, msg = service.cleanup_disposable_env(run_id)
    assert ok
    assert mock_core.delete_namespace.called

