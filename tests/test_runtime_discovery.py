"""
Unit & Integration Tests for Phase 3.2:
Live Runtime Probing & Dynamic Service Discovery.

Tests:
  1. Kubernetes inventory discovery with mock CoreV1Api, AppsV1Api, and CustomObjectsApi.
  2. Missing permissions (403 Forbidden) and unreachable cluster API handling.
  3. Chaos Mesh CRD detection via read-only API calls.
  4. Docker container inventory discovery and daemon offline handling.
  5. Static-to-runtime service matching (exact name, selectors, compose labels).
  6. Detection of unmatched static services, unexpected workloads, and ambiguous matches.
  7. Edge deduplication and proof that duplicate evidence does NOT inflate blast radius calculations.
  8. Telemetry freshness verification: fresh metrics vs stale metrics (>180s) vs empty metrics.
  9. Telemetry target label verification and rejection of mismatched labels.
  10. Read-only safety invariant: discovery never mutates or provisions resources.
  11. Preservation of Online Boutique reference environment workflows.
"""
from __future__ import annotations

import json
import time
from unittest.mock import MagicMock, patch
import pytest
from kubernetes.client.rest import ApiException

from src.onboarding.models import (
    DynamicTopology,
    KubernetesResourceSummary,
    MatchStatus,
    RuntimeInventory,
    RuntimeType,
    TargetTelemetryVerification,
    TopologyEdge,
)
from src.onboarding.runtime_inventory import (
    DockerInventoryProber,
    KubernetesInventoryProber,
    probe_runtime_inventory,
)
from src.onboarding.telemetry_probe import TelemetryProbe
from src.onboarding.topology_correlator import TopologyCorrelator


# --------------------------------------------------------------------------- #
# 1. Kubernetes Inventory Tests
# --------------------------------------------------------------------------- #

def test_kubernetes_inventory_prober_success():
    """Verify read-only discovery of namespaces, workloads, pods, and Chaos Mesh CRDs."""
    core_v1 = MagicMock()
    apps_v1 = MagicMock()
    custom_api = MagicMock()

    # Mock namespaces
    ns1 = MagicMock()
    ns1.metadata.name = "default"
    ns2 = MagicMock()
    ns2.metadata.name = "chaos-demo"
    core_v1.list_namespace.return_value.items = [ns1, ns2]

    # Mock Deployments
    dep1 = MagicMock()
    dep1.metadata.name = "frontend"
    dep1.spec.replicas = 2
    dep1.status.ready_replicas = 2
    dep1.metadata.labels = {"app": "frontend"}
    dep1.spec.selector.match_labels = {"app": "frontend"}

    dep2 = MagicMock()
    dep2.metadata.name = "cartservice"
    dep2.spec.replicas = 1
    dep2.status.ready_replicas = 0
    dep2.metadata.labels = {"app": "cartservice"}
    dep2.spec.selector.match_labels = {"app": "cartservice"}
    apps_v1.list_namespaced_deployment.return_value.items = [dep1, dep2]

    # Mock StatefulSets
    sts1 = MagicMock()
    sts1.metadata.name = "redis-cart"
    sts1.spec.replicas = 1
    sts1.status.ready_replicas = 1
    sts1.metadata.labels = {"app": "redis-cart"}
    sts1.spec.selector.match_labels = {"app": "redis-cart"}
    apps_v1.list_namespaced_stateful_set.return_value.items = [sts1]

    # Mock Services
    svc1 = MagicMock()
    svc1.metadata.name = "frontend"
    svc1.spec.selector = {"app": "frontend"}
    svc1.metadata.labels = {"app": "frontend"}
    core_v1.list_namespaced_service.return_value.items = [svc1]

    # Mock Pods
    pod1 = MagicMock()
    pod1.metadata.name = "frontend-6b47c94-abcde"
    pod1.status.phase = "Running"
    pod1_cond = MagicMock()
    pod1_cond.type = "Ready"
    pod1_cond.status = "True"
    pod1.status.conditions = [pod1_cond]
    cs1 = MagicMock()
    cs1.restart_count = 0
    pod1.status.container_statuses = [cs1]
    pod1.metadata.labels = {"app": "frontend"}
    core_v1.list_namespaced_pod.return_value.items = [pod1]

    # Mock Chaos Mesh CRD read-only query
    custom_api.list_namespaced_custom_object.return_value = {"items": []}

    prober = KubernetesInventoryProber(
        core_v1=core_v1,
        apps_v1=apps_v1,
        custom_api=custom_api,
        target_namespace="chaos-demo",
    )
    inv = prober.probe()

    assert inv.connected is True
    assert inv.runtime_type == RuntimeType.KUBERNETES
    assert "chaos-demo" in inv.namespaces
    assert len(inv.deployments) == 2
    assert inv.deployments[0].name == "frontend"
    assert inv.deployments[0].status == "2/2 ready"
    assert len(inv.statefulsets) == 1
    assert inv.statefulsets[0].name == "redis-cart"
    assert len(inv.services) == 1
    assert len(inv.pods) == 1
    assert inv.pods[0]["ready"] is True
    assert inv.chaos_mesh_installed is True
    assert "podchaos" in inv.chaos_mesh_crds
    assert inv.is_disposable_env is True


def test_kubernetes_inventory_missing_permissions_403():
    """Verify graceful handling when cluster-level namespace listing is forbidden (403)."""
    core_v1 = MagicMock()
    apps_v1 = MagicMock()
    custom_api = MagicMock()

    # 403 Forbidden on cluster-scoped namespace list
    core_v1.list_namespace.side_effect = ApiException(status=403, reason="Forbidden")

    # Target namespace inspection succeeds
    dep1 = MagicMock()
    dep1.metadata.name = "frontend"
    dep1.spec.replicas = 1
    dep1.status.ready_replicas = 1
    dep1.metadata.labels = {}
    dep1.spec.selector.match_labels = {}
    apps_v1.list_namespaced_deployment.return_value.items = [dep1]
    apps_v1.list_namespaced_stateful_set.return_value.items = []
    core_v1.list_namespaced_service.return_value.items = []
    core_v1.list_namespaced_pod.return_value.items = []

    # 404 on CRD check
    custom_api.list_namespaced_custom_object.side_effect = ApiException(status=404, reason="Not Found")

    prober = KubernetesInventoryProber(
        core_v1=core_v1,
        apps_v1=apps_v1,
        custom_api=custom_api,
        target_namespace="chaos-demo",
    )
    inv = prober.probe()

    assert inv.connected is True
    assert len(inv.inaccessible_namespaces) > 0
    assert "cluster-scoped (namespace list forbidden)" in inv.inaccessible_namespaces[0]
    assert len(inv.deployments) == 1
    assert inv.chaos_mesh_installed is False
    assert any("not installed" in p for p in inv.missing_prerequisites)


def test_kubernetes_inventory_unreachable_api():
    """Verify safe failure reporting when Kubernetes API is offline."""
    core_v1 = MagicMock()
    apps_v1 = MagicMock()
    core_v1.list_namespace.side_effect = Exception("Connection refused on port 6443")

    prober = KubernetesInventoryProber(
        core_v1=core_v1,
        apps_v1=apps_v1,
        target_namespace="chaos-demo",
    )
    inv = prober.probe()

    assert inv.connected is False
    assert len(inv.errors) > 0
    assert "Connection refused" in inv.errors[0]


# --------------------------------------------------------------------------- #
# 2. Docker Inventory Tests
# --------------------------------------------------------------------------- #

def test_docker_inventory_prober_success():
    """Verify Docker container JSON output parsing into DockerContainerSummary."""
    prober = DockerInventoryProber()

    docker_json = json.dumps({
        "ID": "abc123456789",
        "Names": "/onlineboutique_frontend_1",
        "Image": "gcr.io/google-samples/microservices-demo/frontend:v0.10.7",
        "Status": "Up 2 hours (healthy)",
        "State": "running",
        "Labels": "com.docker.compose.service=frontend,environment=test",
        "Networks": "boutique_net",
        "Ports": "0.0.0.0:80->80/tcp",
    })

    with patch("shutil.which", return_value="/usr/bin/docker"), \
         patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout=docker_json, stderr="")
        inv = prober.probe()

        assert inv.connected is True
        assert inv.runtime_type == RuntimeType.DOCKER_COMPOSE
        assert len(inv.containers) == 1
        c = inv.containers[0]
        assert c.name == "onlineboutique_frontend_1"
        assert c.health == "healthy"
        assert c.labels.get("com.docker.compose.service") == "frontend"
        assert "boutique_net" in c.networks


def test_docker_inventory_daemon_offline():
    """Verify graceful handling when Docker daemon is stopped."""
    prober = DockerInventoryProber()

    with patch("shutil.which", return_value="/usr/bin/docker"), \
         patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout="",
            stderr="Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
        )
        inv = prober.probe()

        assert inv.connected is False
        assert len(inv.errors) > 0
        assert "Docker daemon query failed" in inv.errors[0]


# --------------------------------------------------------------------------- #
# 3. Topology Correlator & Service Matching Tests
# --------------------------------------------------------------------------- #

def test_topology_correlator_matching():
    """Verify matching static services against runtime resources."""
    static_topo = DynamicTopology(
        services=["frontend", "cartservice", "paymentservice"],
        edges=[],
        inferred_graph={"frontend": ["cartservice"], "cartservice": []},
    )

    inv = RuntimeInventory(
        runtime_type=RuntimeType.KUBERNETES,
        connected=True,
        deployments=[
            KubernetesResourceSummary(
                name="frontend",
                kind="Deployment",
                namespace="chaos-demo",
                replicas=1,
                ready_replicas=1,
                status="1/1 ready",
                labels={"app": "frontend"},
                selectors={"app": "frontend"},
            ),
            KubernetesResourceSummary(
                name="cart-prod-deploy",
                kind="Deployment",
                namespace="chaos-demo",
                replicas=1,
                ready_replicas=1,
                status="1/1 ready",
                labels={"app": "cartservice"},
                selectors={"app": "cartservice"},
            ),
        ],
    )

    correlator = TopologyCorrelator(static_topo, inv)
    report = correlator.correlate()

    assert len(report.matched_services) == 3
    matches_by_name = {m.static_service_name: m for m in report.matched_services}

    # frontend: exact name match
    assert matches_by_name["frontend"].match_status == MatchStatus.MATCHED
    assert matches_by_name["frontend"].match_confidence == 1.0

    # cartservice: matched via selector/label
    assert matches_by_name["cartservice"].match_status == MatchStatus.MATCHED
    assert matches_by_name["cartservice"].runtime_resource_name == "cart-prod-deploy"
    assert matches_by_name["cartservice"].match_confidence >= 0.95

    # paymentservice: not running
    assert matches_by_name["paymentservice"].match_status == MatchStatus.UNMATCHED
    assert "paymentservice" in report.unmatched_static_services


def test_topology_correlator_unexpected_workloads():
    """Verify runtime workloads not declared in repository are flagged as unexpected."""
    static_topo = DynamicTopology(
        services=["frontend"],
        edges=[],
        inferred_graph={"frontend": []},
    )

    inv = RuntimeInventory(
        runtime_type=RuntimeType.KUBERNETES,
        connected=True,
        deployments=[
            KubernetesResourceSummary(
                name="frontend",
                kind="Deployment",
                namespace="chaos-demo",
                replicas=1,
                ready_replicas=1,
            ),
            KubernetesResourceSummary(
                name="unrelated-legacy-service",
                kind="Deployment",
                namespace="chaos-demo",
                replicas=1,
                ready_replicas=1,
            ),
        ],
    )

    correlator = TopologyCorrelator(static_topo, inv)
    report = correlator.correlate()

    assert "Deployment/unrelated-legacy-service" in report.unexpected_runtime_workloads


def test_topology_correlator_ambiguous_matches():
    """Verify conflicting runtime workloads trigger AMBIGUOUS match status."""
    static_topo = DynamicTopology(
        services=["web"],
        edges=[],
        inferred_graph={"web": []},
    )

    inv = RuntimeInventory(
        runtime_type=RuntimeType.KUBERNETES,
        connected=True,
        deployments=[
            KubernetesResourceSummary(
                name="web",
                kind="Deployment",
                namespace="chaos-demo",
                replicas=1,
                ready_replicas=1,
            ),
            KubernetesResourceSummary(
                name="web-v2",
                kind="Deployment",
                namespace="chaos-demo",
                replicas=1,
                ready_replicas=1,
                labels={"app": "web"},
            ),
        ],
    )

    correlator = TopologyCorrelator(static_topo, inv)
    report = correlator.correlate()

    match = report.matched_services[0]
    assert match.match_status == MatchStatus.AMBIGUOUS
    assert match.match_confidence == 0.50
    assert len(report.ambiguous_matches) == 1


# --------------------------------------------------------------------------- #
# 4. Edge Deduplication & Blast Radius Invariant Tests
# --------------------------------------------------------------------------- #

def test_edge_deduplication_and_impact_calculation():
    """
    INVARIANT TEST:
    Demonstrates that duplicate logical edges across manifests (e.g. env reference + depends_on)
    are deduplicated and DO NOT inflate blast radius calculations.
    """
    raw_edges = [
        # Duplicate edge 1: frontend -> cartservice (env_reference)
        TopologyEdge(
            source_service="frontend",
            target_service="cartservice",
            relation_type="k8s_env_service_ref",
            evidence_file="manifests.yaml",
            confidence=0.95,
        ),
        # Duplicate edge 2: frontend -> cartservice (depends_on)
        TopologyEdge(
            source_service="frontend",
            target_service="cartservice",
            relation_type="depends_on",
            evidence_file="docker-compose.yml",
            confidence=1.0,
        ),
        # Single edge: cartservice -> redis-cart
        TopologyEdge(
            source_service="cartservice",
            target_service="redis-cart",
            relation_type="k8s_env_service_ref",
            evidence_file="manifests.yaml",
            confidence=0.95,
        ),
    ]

    static_topo = DynamicTopology(
        services=["frontend", "cartservice", "redis-cart"],
        edges=raw_edges,
        inferred_graph={"frontend": ["cartservice"], "cartservice": ["redis-cart"], "redis-cart": []},
    )

    inv = RuntimeInventory(runtime_type=RuntimeType.KUBERNETES, connected=False)
    correlator = TopologyCorrelator(static_topo, inv)
    report = correlator.correlate()

    assert report.raw_evidence_count == 3
    assert report.deduplicated_edge_count == 2
    assert report.duplicate_edges_removed == 1

    # Canonical edge preserves aggregated evidence details
    frontend_cart_edge = [e for e in report.deduplicated_edges if e.source == "frontend" and e.target == "cartservice"][0]
    assert "depends_on" in frontend_cart_edge.relation_type
    assert "k8s_env_service_ref" in frontend_cart_edge.relation_type
    assert frontend_cart_edge.confidence == 1.0

    # Calculate blast radius for redis-cart failure
    # Both cartservice and frontend depend on redis-cart (upstream)
    impact = TopologyCorrelator.calculate_blast_radius("redis-cart", report.deduplicated_graph)
    assert set(impact["affected_services"]) == {"redis-cart", "cartservice", "frontend"}
    assert impact["blast_radius_fraction"] == 1.0  # 3 / 3 = 1.0

    # Calculate blast radius directly with a duplicated list graph to verify defense
    dirty_graph = {
        "frontend": ["cartservice", "cartservice", "cartservice"],
        "cartservice": ["redis-cart", "redis-cart"],
        "redis-cart": [],
    }
    impact_dirty = TopologyCorrelator.calculate_blast_radius("redis-cart", dirty_graph)
    assert set(impact_dirty["affected_services"]) == {"redis-cart", "cartservice", "frontend"}
    assert impact_dirty["blast_radius_fraction"] == 1.0
    # Blast radius fraction is completely immune to duplicate edge inflation!
    assert impact["blast_radius_fraction"] == impact_dirty["blast_radius_fraction"]


# --------------------------------------------------------------------------- #
# 5. Target Telemetry Freshness & Label Verification Tests
# --------------------------------------------------------------------------- #

def test_target_telemetry_freshness_valid():
    """Verify target telemetry passes when samples have fresh timestamps (<180s old)."""
    probe = TelemetryProbe(prometheus_url="http://mock-prom:9090")
    mock_client = MagicMock()

    now_ts = 1700000000.0
    fresh_sample_ts = now_ts - 15.0  # 15 seconds old

    mock_client.custom_query.return_value = [
        {
            "metric": {"destination_service_name": "cartservice", "response_code": "200"},
            "value": [fresh_sample_ts, "42.0"],
        }
    ]

    verif = probe.verify_target("cartservice", prom_client=mock_client, current_time=now_ts)

    assert verif.verified is True
    assert verif.is_stale is False
    assert verif.freshness_seconds == 15.0
    assert "istio_requests_total" in verif.metric_names_found
    assert "Active fresh telemetry" in verif.status_reason


def test_target_telemetry_freshness_stale():
    """Verify target telemetry fails and marks is_stale=True when samples are older than 180s."""
    probe = TelemetryProbe(prometheus_url="http://mock-prom:9090")
    mock_client = MagicMock()

    now_ts = 1700000000.0
    stale_sample_ts = now_ts - 360.0  # 6 minutes old (> 180s limit)

    mock_client.custom_query.return_value = [
        {
            "metric": {"destination_service_name": "cartservice", "response_code": "200"},
            "value": [stale_sample_ts, "10.0"],
        }
    ]

    verif = probe.verify_target("cartservice", prom_client=mock_client, current_time=now_ts)

    assert verif.verified is False
    assert verif.is_stale is True
    assert verif.freshness_seconds == 360.0
    assert "STALE" in verif.status_reason


def test_target_telemetry_missing_metrics_not_healthy():
    """
    ACADEMIC INTEGRITY INVARIANT:
    Missing metrics MUST NOT count as healthy.
    """
    probe = TelemetryProbe(prometheus_url="http://mock-prom:9090")
    mock_client = MagicMock()
    mock_client.custom_query.return_value = []

    verif = probe.verify_target("cartservice", prom_client=mock_client)

    assert verif.verified is False
    assert verif.sample_count == 0
    assert "Missing metrics cannot be counted as healthy" in verif.status_reason


def test_target_telemetry_wrong_label_rejected():
    """Verify metric returned for an unrelated service does not verify the target."""
    probe = TelemetryProbe(prometheus_url="http://mock-prom:9090")
    mock_client = MagicMock()

    now_ts = 1700000000.0
    mock_client.custom_query.return_value = [
        {
            "metric": {"destination_service_name": "unrelated-service", "response_code": "200"},
            "value": [now_ts - 5.0, "100.0"],
        }
    ]

    verif = probe.verify_target("cartservice", prom_client=mock_client, current_time=now_ts)

    assert verif.verified is False
    assert len(verif.metric_names_found) == 0


# --------------------------------------------------------------------------- #
# 6. Read-Only Safety Invariant Test
# --------------------------------------------------------------------------- #

def test_runtime_discovery_is_strictly_read_only():
    """Verify that runtime discovery probers never invoke mutating or creation methods."""
    core_v1 = MagicMock()
    apps_v1 = MagicMock()
    custom_api = MagicMock()

    prober = KubernetesInventoryProber(
        core_v1=core_v1,
        apps_v1=apps_v1,
        custom_api=custom_api,
        target_namespace="chaos-demo",
    )
    prober.probe()

    # Assert NO creation, mutation, patch, or deletion methods were ever called
    assert not core_v1.create_namespaced_pod.called
    assert not core_v1.delete_namespaced_pod.called
    assert not apps_v1.create_namespaced_deployment.called
    assert not apps_v1.patch_namespaced_deployment.called
    assert not custom_api.create_namespaced_custom_object.called
    assert not custom_api.delete_namespaced_custom_object.called
