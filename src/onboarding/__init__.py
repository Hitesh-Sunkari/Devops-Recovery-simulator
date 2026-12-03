"""
Repository Onboarding Engine and Dynamic Topology Ingestion (Phase 3.1).
"""
from src.onboarding.dynamic_topology import (
    DynamicTopologyExtractor,
    get_active_topology,
    get_effective_dependency_graph,
    reset_active_topology,
    set_active_topology,
)
from src.onboarding.manifest_detector import ManifestDetector
from src.onboarding.models import (
    AdapterReadiness,
    DynamicTopology,
    ManifestSummary,
    OnboardingResult,
    RepoIngestionRecord,
    RepositoryCapabilities,
    RuntimeType,
    TelemetryProviderType,
    TelemetryReadiness,
    TargetTelemetryVerification,
    TopologyEdge,
    RuntimeInventory,
    KubernetesResourceSummary,
    DockerContainerSummary,
    ServiceMatch,
    MatchStatus,
    TopologyCorrelationReport,
)
from src.onboarding.repo_cloner import RepoCloner, cleanup_workspace
from src.onboarding.runtime_adapter import (
    DockerComposeRuntimeAdapter,
    KubernetesRuntimeAdapter,
    ProcessRuntimeAdapter,
    RuntimeAdapter,
    select_runtime_adapter,
)
from src.onboarding.runtime_inventory import (
    DockerInventoryProber,
    KubernetesInventoryProber,
    probe_runtime_inventory,
)
from src.onboarding.service import (
    OnboardingService,
    get_active_code_intelligence,
    reset_active_code_intelligence,
    set_active_code_intelligence_root,
)
from src.onboarding.telemetry_probe import TelemetryProbe
from src.onboarding.topology_correlator import TopologyCorrelator

__all__ = [
    "RepoCloner",
    "cleanup_workspace",
    "ManifestDetector",
    "DynamicTopologyExtractor",
    "RuntimeAdapter",
    "KubernetesRuntimeAdapter",
    "DockerComposeRuntimeAdapter",
    "ProcessRuntimeAdapter",
    "select_runtime_adapter",
    "TelemetryProbe",
    "OnboardingService",
    "get_active_code_intelligence",
    "set_active_code_intelligence_root",
    "reset_active_code_intelligence",
    "get_active_topology",
    "set_active_topology",
    "reset_active_topology",
    "get_effective_dependency_graph",
    "RepoIngestionRecord",
    "ManifestSummary",
    "RepositoryCapabilities",
    "TopologyEdge",
    "DynamicTopology",
    "TelemetryReadiness",
    "TargetTelemetryVerification",
    "AdapterReadiness",
    "OnboardingResult",
    "RuntimeType",
    "TelemetryProviderType",
    "KubernetesInventoryProber",
    "DockerInventoryProber",
    "probe_runtime_inventory",
    "TopologyCorrelator",
    "RuntimeInventory",
    "KubernetesResourceSummary",
    "DockerContainerSummary",
    "ServiceMatch",
    "MatchStatus",
    "TopologyCorrelationReport",
]
