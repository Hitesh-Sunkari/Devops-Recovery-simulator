"""
Models and schemas for the Repository Onboarding Engine (Phase 3.1).

Defines structured records for:
  - Repository Ingestion (RepoIngestionRecord)
  - Manifest & Capability Detection (RepositoryCapabilities)
  - Dynamic Service Topology (DynamicTopology, TopologyEdge)
  - Runtime Adapter Readiness (AdapterReadiness)
  - Unified Onboarding Result (OnboardingResult)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RuntimeType(str, Enum):
    KUBERNETES = "kubernetes"
    DOCKER_COMPOSE = "docker_compose"
    PROCESS = "process"
    UNSUPPORTED = "unsupported"


class TelemetryProviderType(str, Enum):
    PROMETHEUS = "prometheus"
    OPENTELEMETRY = "opentelemetry"
    ISTIO = "istio"
    APPLICATION_LOGS = "application_logs"
    NONE = "none"


@dataclass
class RepoIngestionRecord:
    """Record of an ingested GitHub repository in an isolated workspace."""
    repo_url: str
    normalized_url: str
    workspace_id: str
    workspace_path: str
    commit_sha: Optional[str] = None
    branch: Optional[str] = None
    ingested_at: str = field(default_factory=_iso_now)
    clone_duration_seconds: float = 0.0
    file_count: int = 0
    is_cloned: bool = True
    error: Optional[str] = None
    git_history: Dict[str, Any] = field(default_factory=dict)
    zero_config_build: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ManifestSummary:
    """Discovered manifest file paths grouped by infrastructure type."""
    dockerfiles: List[str] = field(default_factory=list)
    docker_compose_files: List[str] = field(default_factory=list)
    kubernetes_manifests: List[str] = field(default_factory=list)
    kustomize_files: List[str] = field(default_factory=list)
    helm_charts: List[str] = field(default_factory=list)
    telemetry_configs: List[str] = field(default_factory=list)
    package_manifests: List[str] = field(default_factory=list)


@dataclass
class RepositoryCapabilities:
    """Static capability indicators discovered from repository manifests."""
    detected_languages: List[str] = field(default_factory=list)
    manifests: ManifestSummary = field(default_factory=ManifestSummary)
    detected_services: List[str] = field(default_factory=list)
    has_container_support: bool = False
    has_orchestration_support: bool = False
    has_k8s_support: bool = False
    has_compose_support: bool = False
    has_telemetry_config: bool = False
    detected_telemetry_types: List[str] = field(default_factory=list)
    config_only_analysis_available: bool = True
    # Runtime verification is separate from static file detection!
    runtime_verified: bool = False
    verification_notes: List[str] = field(default_factory=list)


@dataclass
class TopologyEdge:
    """A directed dependency relationship inferred from manifests/config."""
    source_service: str
    target_service: str
    relation_type: str  # e.g., 'depends_on', 'env_reference', 'k8s_service_ref'
    evidence_file: str
    confidence: float  # 0.0 to 1.0
    details: Optional[str] = None
    is_ambiguous: bool = False

    @property
    def source(self) -> str:
        return self.source_service

    @property
    def target(self) -> str:
        return self.target_service


@dataclass
class DynamicTopology:
    """Dynamically extracted service dependency graph."""
    services: List[str] = field(default_factory=list)
    edges: List[TopologyEdge] = field(default_factory=list)
    inferred_graph: Dict[str, List[str]] = field(default_factory=dict)
    ambiguous_services: List[str] = field(default_factory=list)
    extraction_source: str = "manifest_analysis"

    def to_dict_graph(self) -> Dict[str, List[str]]:
        """Return adjacency list {service: [dependent_services]} for LangGraph."""
        return dict(self.inferred_graph)

    @property
    def edges_count(self) -> int:
        return len(self.edges)


@dataclass
class TargetTelemetryVerification:
    """Detailed freshness and label verification for an individual service target."""
    service: str
    verified: bool = False
    metric_names_found: List[str] = field(default_factory=list)
    last_timestamp: Optional[float] = None
    freshness_seconds: Optional[float] = None
    sample_count: int = 0
    scrape_interval_seconds: int = 15
    is_stale: bool = False
    matched_labels: Dict[str, str] = field(default_factory=dict)
    status_reason: str = ""


@dataclass
class TelemetryReadiness:
    """Readiness status across the 4 explicit telemetry stages."""
    config_detected: bool = False
    provider_reachable: bool = False
    provider_url: Optional[str] = None
    signals_available: bool = False
    target_telemetry_verified: bool = False
    active_providers: List[str] = field(default_factory=list)
    monitored_services: List[str] = field(default_factory=list)
    unmonitored_services: List[str] = field(default_factory=list)
    readiness_notes: List[str] = field(default_factory=list)
    target_verifications: Dict[str, TargetTelemetryVerification] = field(default_factory=dict)


@dataclass
class AdapterReadiness:
    """Environment and runtime readiness report for chaotic experimentation."""
    adapter_name: str
    runtime_type: RuntimeType
    is_ready: bool = False
    environment_connected: bool = False
    active_nodes: int = 0
    namespace_or_context: str = ""
    supported_fault_categories: List[str] = field(default_factory=list)
    supported_remediations: List[str] = field(default_factory=list)
    missing_prerequisites: List[str] = field(default_factory=list)
    unsupported_reasons: List[str] = field(default_factory=list)
    live_chaos_permitted: bool = False


class MatchStatus(str, Enum):
    MATCHED = "matched"
    UNMATCHED = "unmatched"
    AMBIGUOUS = "ambiguous"
    UNEXPECTED = "unexpected"


@dataclass
class KubernetesResourceSummary:
    """Summary of a discovered Kubernetes resource."""
    name: str
    kind: str
    namespace: str
    replicas: int = 1
    ready_replicas: int = 0
    labels: Dict[str, str] = field(default_factory=dict)
    selectors: Dict[str, str] = field(default_factory=dict)
    status: str = "Unknown"
    pod_names: List[str] = field(default_factory=list)


@dataclass
class DockerContainerSummary:
    """Summary of a discovered running Docker container."""
    id: str
    name: str
    image: str
    status: str
    state: str
    health: str = "unknown"
    labels: Dict[str, str] = field(default_factory=dict)
    networks: List[str] = field(default_factory=list)
    ports: List[str] = field(default_factory=list)


@dataclass
class RuntimeInventory:
    """Read-only inventory of discovered runtime resources."""
    runtime_type: RuntimeType = RuntimeType.UNSUPPORTED
    connected: bool = False
    namespaces: List[str] = field(default_factory=list)
    accessible_namespaces: List[str] = field(default_factory=list)
    inaccessible_namespaces: List[str] = field(default_factory=list)
    deployments: List[KubernetesResourceSummary] = field(default_factory=list)
    statefulsets: List[KubernetesResourceSummary] = field(default_factory=list)
    services: List[KubernetesResourceSummary] = field(default_factory=list)
    pods: List[Dict[str, Any]] = field(default_factory=list)
    containers: List[DockerContainerSummary] = field(default_factory=list)
    chaos_mesh_installed: bool = False
    chaos_mesh_crds: List[str] = field(default_factory=list)
    permissions_ok: bool = False
    is_disposable_env: bool = False
    disposable_env_notes: str = ""
    missing_prerequisites: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    timestamp: str = field(default_factory=_iso_now)


@dataclass
class ServiceMatch:
    """Correlated match between static service definition and runtime workload."""
    static_service_name: str
    runtime_resource_name: Optional[str] = None
    runtime_kind: Optional[str] = None
    match_status: MatchStatus = MatchStatus.UNMATCHED
    match_confidence: float = 0.0
    evidence: List[str] = field(default_factory=list)


@dataclass
class TopologyCorrelationReport:
    """Report reconciling static topology with runtime inventory."""
    static_services: List[str] = field(default_factory=list)
    matched_services: List[ServiceMatch] = field(default_factory=list)
    unmatched_static_services: List[str] = field(default_factory=list)
    unexpected_runtime_workloads: List[str] = field(default_factory=list)
    ambiguous_matches: List[ServiceMatch] = field(default_factory=list)
    deduplicated_edges: List[TopologyEdge] = field(default_factory=list)
    deduplicated_graph: Dict[str, List[str]] = field(default_factory=dict)
    raw_evidence_count: int = 0
    deduplicated_edge_count: int = 0
    duplicate_edges_removed: int = 0
    correlation_confidence: float = 0.0
    summary_notes: List[str] = field(default_factory=list)


@dataclass
class OnboardingResult:
    """Complete summary produced when a repository is onboarded."""
    success: bool
    ingestion: RepoIngestionRecord
    capabilities: RepositoryCapabilities
    topology: DynamicTopology
    telemetry: TelemetryReadiness
    adapter: AdapterReadiness
    code_intelligence_indexed: bool = False
    live_chaos_permitted: bool = False
    summary_message: str = ""
    error: Optional[str] = None
    runtime_inventory: Optional[RuntimeInventory] = None
    correlation_report: Optional[TopologyCorrelationReport] = None
    timestamp: str = field(default_factory=_iso_now)

    @property
    def onboarded(self) -> bool:
        return self.success
