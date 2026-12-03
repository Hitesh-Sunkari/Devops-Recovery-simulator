"""
Unit and Integration Tests for Repository Onboarding Engine & Dynamic Topology Ingestion (Phase 3.1).

Tests:
  1. URL validation, normalization, and malformed/malicious input rejection.
  2. Isolated workspace allocation, bounds checking, and safe cleanup.
  3. Static manifest & capability detection (decoupled from runtime verification).
  4. Dynamic topology extraction (Kubernetes, Docker Compose, ambiguous targets).
  5. Decoupled Online Boutique extraction vs second non-Boutique fixture.
  6. Runtime adapter readiness and safety fences (blocking live chaos).
  7. 4-Stage telemetry probe (missing metrics != healthy).
  8. Code Intelligence repository switching & stale-index prevention.
  9. Structured API responses and error schemas.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Dict, List
import unittest
from unittest.mock import MagicMock, patch

import pytest
import yaml

from src.code_intelligence.config import CodeIntelligenceConfig
from src.code_intelligence.service import CodeIntelligenceService
from src.onboarding.dynamic_topology import (
    DynamicTopologyExtractor,
    get_active_topology,
    get_effective_dependency_graph,
    reset_active_topology,
    set_active_topology,
)
from src.onboarding.manifest_detector import ManifestDetector
from src.onboarding.models import (
    DynamicTopology,
    OnboardingResult,
    RepoIngestionRecord,
    RepositoryCapabilities,
    RuntimeType,
)
from src.onboarding.repo_cloner import (
    RepoCloner,
    cleanup_workspace,
    is_safe_workspace_path,
    normalize_github_url,
    validate_github_url,
)
from src.onboarding.runtime_adapter import (
    DockerComposeRuntimeAdapter,
    KubernetesRuntimeAdapter,
    ProcessRuntimeAdapter,
    select_runtime_adapter,
)
from src.onboarding.service import (
    OnboardingService,
    get_active_code_intelligence,
    reset_active_code_intelligence,
    set_active_code_intelligence_root,
)
from src.onboarding.telemetry_probe import TelemetryProbe


class TestRepoCloner(unittest.TestCase):
    """Test URL validation, normalization, security fences, and workspace management."""

    def test_valid_github_urls(self):
        valid_urls = [
            ("https://github.com/GoogleCloudPlatform/microservices-demo", "https://github.com/GoogleCloudPlatform/microservices-demo"),
            ("https://github.com/GoogleCloudPlatform/microservices-demo.git", "https://github.com/GoogleCloudPlatform/microservices-demo"),
            ("https://github.com/owner/repo/", "https://github.com/owner/repo"),
            ("HTTPS://GITHUB.COM/Owner/Repo.GIT", "https://github.com/Owner/Repo"),
        ]
        for raw, expected in valid_urls:
            is_valid, err = validate_github_url(raw)
            self.assertTrue(is_valid, f"Expected valid for {raw}, got error: {err}")
            self.assertEqual(normalize_github_url(raw), expected)

    def test_rejected_malformed_and_malicious_urls(self):
        invalid_urls = [
            ("http://github.com/owner/repo", "Insecure scheme"),
            ("git@github.com:owner/repo.git", "Unsupported URL scheme"),
            ("https://gitlab.com/owner/repo", "Not a github.com repository"),
            ("https://evil.com/owner/repo", "Not a github.com repository"),
            ("https://user:token@github.com/owner/repo", "Credentials embedded"),
            ("https://github.com/owner/repo/../../traversal", "Invalid GitHub repository path"),
            ("file:///etc/passwd", "Unsupported URL scheme"),
            ("C:\\Windows\\System32", "Unsupported URL scheme"),
            ("", "Empty repository URL"),
            ("not-a-url", "Unsupported URL scheme"),
        ]
        for raw, desc in invalid_urls:
            is_valid, err = validate_github_url(raw)
            self.assertFalse(is_valid, f"Expected invalid for {raw} ({desc})")
            self.assertIsNotNone(err)

    def test_workspace_isolation_and_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            cloner = RepoCloner(workspace_root=root)
            ws_id, ws_path = cloner.allocate_workspace("https://github.com/GoogleCloudPlatform/microservices-demo")

            self.assertTrue(ws_path.exists())
            self.assertTrue(is_safe_workspace_path(ws_path, root))

            # Test safe cleanup
            cleaned = cloner.cleanup(ws_id)
            self.assertTrue(cleaned)
            self.assertFalse(ws_path.exists())

            # Path traversal in cleanup must be rejected
            self.assertFalse(cleanup_workspace("../dangerous", root))
            self.assertFalse(cleanup_workspace("..\\escape", root))

    def test_clone_invalid_url_returns_structured_error(self):
        with tempfile.TemporaryDirectory() as root:
            cloner = RepoCloner(workspace_root=root)
            record = cloner.clone_repository("https://gitlab.com/owner/repo")
            self.assertFalse(record.is_cloned)
            self.assertIn("github.com", record.error)


class TestManifestDetector(unittest.TestCase):
    """Test static manifest discovery and strict decoupling from runtime verification."""

    def test_detect_online_boutique_manifests(self):
        # Point to the existing deploy/online-boutique directory
        detector = ManifestDetector("deploy/online-boutique")
        caps = detector.detect_capabilities()

        self.assertTrue(caps.has_k8s_support)
        self.assertTrue(caps.has_container_support)
        self.assertGreater(len(caps.manifests.kubernetes_manifests), 0)
        # Academic integrity invariant: static presence does NOT imply runtime verified
        self.assertFalse(caps.runtime_verified)

    def test_multilingual_fixture_detection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Create Python service
            (root / "services" / "payment").mkdir(parents=True)
            (root / "services" / "payment" / "requirements.txt").write_text("flask\nrequests\n")
            (root / "services" / "payment" / "Dockerfile").write_text("FROM python:3.11\n")

            # Create Go service
            (root / "services" / "auth").mkdir(parents=True)
            (root / "services" / "auth" / "go.mod").write_text("module auth\ngo 1.21\n")

            # Create Docker Compose
            (root / "docker-compose.yml").write_text("version: '3'\nservices:\n  payment:\n    build: .\n")

            detector = ManifestDetector(root)
            caps = detector.detect_capabilities()

            self.assertIn("python", caps.detected_languages)
            self.assertIn("go", caps.detected_languages)
            self.assertTrue(caps.has_compose_support)
            self.assertTrue(caps.has_container_support)
            self.assertIn("payment", caps.detected_services)
            self.assertFalse(caps.runtime_verified)


class TestDynamicTopologyExtractor(unittest.TestCase):
    """Test dynamic dependency graph extraction from Kubernetes and Compose manifests."""

    def test_extract_from_online_boutique_manifests(self):
        extractor = DynamicTopologyExtractor("deploy/online-boutique")
        topology = extractor.extract_from_repo()

        # Must detect core services without hardcoding
        self.assertIn("frontend", topology.services)
        self.assertIn("cartservice", topology.services)
        self.assertIn("checkoutservice", topology.services)
        self.assertIn("redis-cart", topology.services)

        # Inferred relationships must match static evidence
        graph = topology.inferred_graph
        self.assertIn("redis-cart", graph.get("cartservice", []))
        self.assertIn("cartservice", graph.get("checkoutservice", []))
        self.assertIn("productcatalogservice", graph.get("checkoutservice", []))

        # Check edge metadata
        cart_edges = [e for e in topology.edges if e.source_service == "cartservice" and e.target_service == "redis-cart"]
        self.assertGreaterEqual(len(cart_edges), 1)
        self.assertGreater(cart_edges[0].confidence, 0.7)
        self.assertIn("kubernetes", cart_edges[0].evidence_file.lower())

    def test_extract_from_docker_compose_and_ambiguous_targets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            compose_content = {
                "version": "3.8",
                "services": {
                    "gateway": {
                        "depends_on": ["auth-api"],
                        "environment": ["AUTH_URL=http://auth-api:8080"],
                    },
                    "auth-api": {
                        "environment": [
                            "DB_HOST=postgres-cluster",  # Known service
                            "EXTERNAL_PAYMENTS=https://api.stripe.com",  # External / ambiguous
                        ],
                    },
                    "postgres-cluster": {
                        "image": "postgres:15",
                    },
                },
            }
            with open(root / "docker-compose.yml", "w") as f:
                yaml.dump(compose_content, f)

            extractor = DynamicTopologyExtractor(root)
            topology = extractor.extract_from_repo()

            self.assertIn("gateway", topology.services)
            self.assertIn("auth-api", topology.services)
            self.assertIn("postgres-cluster", topology.services)

            self.assertIn("auth-api", topology.inferred_graph["gateway"])
            self.assertIn("postgres-cluster", topology.inferred_graph["auth-api"])

            # Verify external / ambiguous handling
            ambiguous_edges = [e for e in topology.edges if e.is_ambiguous]
            self.assertTrue(any("api.stripe.com" in e.target_service or "stripe" in e.target_service for e in ambiguous_edges) or len(topology.ambiguous_services) > 0)

    def test_extract_from_helm_templated_manifests(self):
        """Verify dynamic topology extractor gracefully handles Helm template tags ({{ ... }})."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            chart_templates = root / "templates"
            chart_templates.mkdir(parents=True)
            helm_deploy = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cartservice
spec:
  template:
    metadata:
      labels:
        app: cartservice
    spec:
      containers:
      - name: server
        image: "{{ .Values.image.repository }}:{{ .Values.image.tag }}"
        env:
        - name: REDIS_ADDR
          value: "{{ .Values.redisHost }}:6379"
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis-cart
spec:
  template:
    metadata:
      labels:
        app: redis-cart
    spec:
      containers:
      - name: redis
        image: redis:alpine
"""
            (chart_templates / "cart.yaml").write_text(helm_deploy)

            extractor = DynamicTopologyExtractor(root)
            topology = extractor.extract_from_repo()

            self.assertIn("cartservice", topology.services)
            self.assertIn("redis-cart", topology.services)
            self.assertIn("redis-cart", topology.inferred_graph.get("cartservice", []))

    def test_get_effective_dependency_graph_fallback(self):
        reset_active_topology()
        # Fallback to Online Boutique reference when no active topology
        graph = get_effective_dependency_graph(fallback_to_online_boutique=True)
        self.assertIn("frontend", graph)
        self.assertIn("cartservice", graph["frontend"])

        # Set custom active topology
        custom = DynamicTopology(
            services=["srv-a", "srv-b"],
            inferred_graph={"srv-a": ["srv-b"], "srv-b": []},
        )
        set_active_topology(custom)
        active_graph = get_effective_dependency_graph()
        self.assertEqual(active_graph, {"srv-a": ["srv-b"], "srv-b": []})
        reset_active_topology()


class TestRuntimeAdapterAndSafety(unittest.TestCase):
    """Test runtime adapter readiness and live chaos safety gates."""

    @patch("src.tools.kubernetes_tools.load_kube_clients")
    def test_kubernetes_adapter_blocks_chaos_without_cluster(self, mock_load):
        mock_load.side_effect = Exception("No cluster configured")
        caps = RepositoryCapabilities(has_k8s_support=True)
        adapter = select_runtime_adapter(caps)
        self.assertIsInstance(adapter, KubernetesRuntimeAdapter)

        readiness = adapter.check_readiness(caps)
        # When environment is not connected, live chaos MUST be blocked
        self.assertFalse(readiness.is_ready)
        self.assertFalse(readiness.live_chaos_permitted)
        self.assertFalse(readiness.environment_connected)
        self.assertGreater(len(readiness.unsupported_reasons), 0)

    def test_docker_compose_adapter_supported_faults(self):
        caps = RepositoryCapabilities(has_compose_support=True)
        adapter = select_runtime_adapter(caps)
        self.assertIsInstance(adapter, DockerComposeRuntimeAdapter)

        readiness = adapter.check_readiness(caps)
        # Docker Compose is strictly fenced to container-level operations
        self.assertIn("pod_termination", readiness.supported_fault_categories)
        self.assertIn("resource_exhaustion", readiness.supported_fault_categories)
        self.assertNotIn("network_latency", readiness.supported_fault_categories)

    def test_process_adapter_fallback(self):
        caps = RepositoryCapabilities()
        adapter = select_runtime_adapter(caps)
        self.assertIsInstance(adapter, ProcessRuntimeAdapter)
        readiness = adapter.check_readiness(caps)
        self.assertEqual(readiness.supported_fault_categories, ["pod_termination"])


class TestTelemetryProbe(unittest.TestCase):
    """Test 4-stage decoupled telemetry verification."""

    def test_missing_metrics_does_not_count_as_healthy(self):
        probe = TelemetryProbe(prometheus_url="http://127.0.0.1:9999")  # Unreachable
        caps = RepositoryCapabilities(has_telemetry_config=True)

        readiness = probe.probe(
            repo_root="deploy/online-boutique",
            capabilities=caps,
            detected_services=["frontend", "cartservice"],
        )

        self.assertTrue(readiness.config_detected)
        self.assertFalse(readiness.provider_reachable)
        self.assertFalse(readiness.signals_available)
        self.assertFalse(readiness.target_telemetry_verified)
        self.assertEqual(len(readiness.unmonitored_services), 2)


class TestOnboardingService(unittest.TestCase):
    """Test integrated onboarding pipeline, code intel scoping, and repository switching."""

    def setUp(self):
        reset_active_topology()
        reset_active_code_intelligence()

    def tearDown(self):
        reset_active_topology()
        reset_active_code_intelligence()

    @patch("src.tools.kubernetes_tools.load_kube_clients")
    def test_onboard_local_online_boutique(self, mock_load):
        mock_load.side_effect = Exception("No cluster configured")
        service = OnboardingService()
        result = service.onboard_local_directory("deploy/online-boutique")

        self.assertTrue(result.success)
        self.assertGreater(len(result.topology.services), 5)
        self.assertGreater(len(result.topology.edges), 5)
        self.assertTrue(result.capabilities.config_only_analysis_available)
        self.assertTrue(result.code_intelligence_indexed)
        # In isolated unit test without verified telemetry, live chaos must remain blocked
        self.assertFalse(result.live_chaos_permitted)

    def test_second_repository_fixture_no_hardcoded_services(self):
        """Demonstrate that onboarding works on an arbitrary microservices repo without Boutique names."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Create multi-service compose app
            compose_yaml = {
                "services": {
                    "order-processor": {
                        "depends_on": ["inventory-service", "warehouse-db"],
                    },
                    "inventory-service": {
                        "environment": ["DB_ADDR=warehouse-db:5432"],
                    },
                    "warehouse-db": {
                        "image": "postgres:14",
                    },
                }
            }
            with open(root / "docker-compose.yml", "w") as f:
                yaml.dump(compose_yaml, f)

            service = OnboardingService()
            result = service.onboard_local_directory(root)

            self.assertTrue(result.success)
            self.assertEqual(sorted(result.topology.services), ["inventory-service", "order-processor", "warehouse-db"])
            self.assertIn("inventory-service", result.topology.inferred_graph["order-processor"])
            self.assertIn("warehouse-db", result.topology.inferred_graph["order-processor"])
            self.assertIn("warehouse-db", result.topology.inferred_graph["inventory-service"])

            # Ensure zero Online Boutique names leaked in
            self.assertNotIn("frontend", result.topology.services)
            self.assertNotIn("cartservice", result.topology.services)
            self.assertNotIn("redis-cart", result.topology.services)

    def test_code_intelligence_repository_switching_and_stale_prevention(self):
        """Ensure switching repositories repoints symbol search and does not return stale symbols."""
        with tempfile.TemporaryDirectory() as td_a, tempfile.TemporaryDirectory() as td_b:
            path_a = Path(td_a)
            path_b = Path(td_b)

            # Repo A has AlphaClass
            (path_a / "alpha.py").write_text("class AlphaClass:\n    pass\n")
            # Repo B has BetaClass
            (path_b / "beta.py").write_text("class BetaClass:\n    pass\n")

            # 1. Scope to Repo A
            set_active_code_intelligence_root(path_a)
            ci_a = get_active_code_intelligence()
            res_a = ci_a.find_symbol("AlphaClass")
            self.assertGreater(len(res_a), 0)
            self.assertEqual(len(ci_a.find_symbol("BetaClass")), 0)

            # 2. Scope to Repo B
            set_active_code_intelligence_root(path_b)
            ci_b = get_active_code_intelligence()
            res_b = ci_b.find_symbol("BetaClass")
            self.assertGreater(len(res_b), 0)
            # Must NOT return AlphaClass from Repo A (stale index prevention)
            self.assertEqual(len(ci_b.find_symbol("AlphaClass")), 0)
