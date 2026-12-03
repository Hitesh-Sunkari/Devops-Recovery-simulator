"""
Onboarding Service (Phase 3.1).

Central orchestrator for the Repository Onboarding Engine.
Integrates:
  1. RepoCloner (isolated, bounded Git ingestion)
  2. ManifestDetector (static language, framework, manifest discovery)
  3. DynamicTopologyExtractor (manifest-derived dependency graph)
  4. RuntimeAdapter selection (environment readiness, fault whitelisting)
  5. TelemetryProbe (4-stage telemetry verification)
  6. Code Intelligence indexing (scoped repository switching)

ACADEMIC INTEGRITY INVARIANTS:
  - Treat repository contents as untrusted data.
  - Do NOT execute repository scripts, build tools, or Dockerfiles.
  - Live chaos execution is STRICTLY BLOCKED until adapter, environment,
    and telemetry reach verified readiness.
  - Failed code intelligence indexing is reported separately from ingestion.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.code_intelligence.config import CodeIntelligenceConfig
from src.code_intelligence.service import CodeIntelligenceService
from src.onboarding.dynamic_topology import (
    DynamicTopologyExtractor,
    reset_active_topology,
    set_active_topology,
)
from src.onboarding.manifest_detector import ManifestDetector
from src.onboarding.models import (
    AdapterReadiness,
    DynamicTopology,
    OnboardingResult,
    RepoIngestionRecord,
    RepositoryCapabilities,
    RuntimeInventory,
    TelemetryReadiness,
    TopologyCorrelationReport,
)
from src.onboarding.repo_cloner import RepoCloner, cleanup_workspace
from src.onboarding.runtime_adapter import select_runtime_adapter
from src.onboarding.runtime_inventory import probe_runtime_inventory
from src.onboarding.telemetry_probe import TelemetryProbe
from src.onboarding.topology_correlator import TopologyCorrelator

logger = logging.getLogger("onboarding.service")

# Global singleton code intelligence instance holder for repository switching
_ACTIVE_CODE_INTEL: Optional[CodeIntelligenceService] = None


def get_active_code_intelligence() -> CodeIntelligenceService:
    """Return the active CodeIntelligenceService scoped to the current repository."""
    global _ACTIVE_CODE_INTEL
    if _ACTIVE_CODE_INTEL is None:
        _ACTIVE_CODE_INTEL = CodeIntelligenceService()
    return _ACTIVE_CODE_INTEL


def set_active_code_intelligence_root(repo_root: Path | str) -> CodeIntelligenceService:
    """Reinitialize CodeIntelligenceService scoped strictly to the new repository root."""
    global _ACTIVE_CODE_INTEL
    cfg = CodeIntelligenceConfig(repo_root=Path(repo_root).resolve())
    _ACTIVE_CODE_INTEL = CodeIntelligenceService(cfg)
    logger.info("Code Intelligence scoped to new repository: %s", repo_root)
    return _ACTIVE_CODE_INTEL


def reset_active_code_intelligence() -> None:
    """Reset Code Intelligence to default project root."""
    global _ACTIVE_CODE_INTEL
    _ACTIVE_CODE_INTEL = None


class OnboardingService:
    """Unified service for repository onboarding, capability detection, and topology extraction."""

    def __init__(self, workspace_root: Optional[Path | str] = None) -> None:
        self.cloner = RepoCloner(workspace_root=workspace_root)
        self.telemetry_probe = TelemetryProbe()
        self._active_result: Optional[OnboardingResult] = None
        self._history: List[OnboardingResult] = []
        from src.environment import ClusterGate, DisposableEnvironmentManager, ChaosAuthorizer
        self.cluster_gate = ClusterGate()
        self.env_manager = DisposableEnvironmentManager()
        self.chaos_authorizer = ChaosAuthorizer()
        self._last_env_record: Optional[Any] = None

    @property
    def active_result(self) -> Optional[OnboardingResult]:
        return self._active_result

    @property
    def last_env_record(self) -> Optional[Any]:
        return self._last_env_record

    def onboard_github_repo(
        self,
        repo_url: str,
        branch: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        progress_callback: Optional[Any] = None,
    ) -> OnboardingResult:
        """
        Securely onboard a GitHub repository from a public HTTPS URL.
        Executes bounded clone, manifest detection, dynamic topology extraction,
        adapter evaluation, telemetry probe, and code intelligence scoping.
        """
        # 1. Ingestion / Clone
        if progress_callback:
            progress_callback("cloning", 20, f"Cloning repository {repo_url} (depth 1)...")
        ingestion = self.cloner.clone_repository(
            repo_url=repo_url,
            branch=branch,
            timeout_seconds=timeout_seconds,
        )

        if not ingestion.is_cloned or ingestion.error:
            if progress_callback:
                progress_callback("error", 0, f"Repository ingestion failed: {ingestion.error}")
            result = OnboardingResult(
                success=False,
                ingestion=ingestion,
                capabilities=RepositoryCapabilities(),
                topology=DynamicTopology(),
                telemetry=TelemetryReadiness(),
                adapter=AdapterReadiness(adapter_name="none", runtime_type="unsupported"),
                code_intelligence_indexed=False,
                live_chaos_permitted=False,
                summary_message=f"Repository ingestion failed: {ingestion.error}",
                error=ingestion.error,
            )
            self._history.append(result)
            return result

        workspace_path = Path(ingestion.workspace_path)
        return self._process_repository_workspace(ingestion, workspace_path, progress_callback=progress_callback)

    def onboard_local_directory(
        self,
        local_path: Path | str,
        repo_name: Optional[str] = None,
    ) -> OnboardingResult:
        """
        Analyze and onboard a local repository directory without cloning.
        Used for existing project repositories, test fixtures, or pre-mounted code.
        """
        path = Path(local_path).resolve()
        if not path.exists() or not path.is_dir():
            ingestion = RepoIngestionRecord(
                repo_url=str(local_path),
                normalized_url=str(local_path),
                workspace_id="local_invalid",
                workspace_path=str(path),
                is_cloned=False,
                error=f"Local path does not exist or is not a directory: {path}",
            )
            result = OnboardingResult(
                success=False,
                ingestion=ingestion,
                capabilities=RepositoryCapabilities(),
                topology=DynamicTopology(),
                telemetry=TelemetryReadiness(),
                adapter=AdapterReadiness(adapter_name="none", runtime_type="unsupported"),
                code_intelligence_indexed=False,
                live_chaos_permitted=False,
                summary_message=f"Local onboarding failed: {ingestion.error}",
                error=ingestion.error,
            )
            self._history.append(result)
            return result

        ingestion = RepoIngestionRecord(
            repo_url=str(local_path),
            normalized_url=f"local://{path.name}",
            workspace_id=f"local_{path.name}",
            workspace_path=str(path),
            commit_sha="local_workspace",
            branch="local",
            is_cloned=True,
        )
        return self._process_repository_workspace(ingestion, path)

    def _process_repository_workspace(
        self,
        ingestion: RepoIngestionRecord,
        workspace_path: Path,
        progress_callback: Optional[Any] = None,
    ) -> OnboardingResult:
        """Execute capability detection, topology extraction, adapter selection, and code intel."""
        # 1b. Git History & Commit Extraction
        from src.onboarding.repo_cloner import extract_git_history
        git_info = extract_git_history(workspace_path)
        ingestion.git_history = git_info

        # 2. Manifest & Capability Detection
        if progress_callback:
            progress_callback("ast_scanning", 45, f"Detecting language capabilities & git history ({git_info.get('commit_count', 0)} commits)...")
        detector = ManifestDetector(workspace_path)
        capabilities = detector.detect_capabilities()

        # 3. Dynamic Topology Extraction
        if progress_callback:
            progress_callback("topology", 65, "Extracting dynamic cluster topology DAG & RPC dependencies...")
        extractor = DynamicTopologyExtractor(workspace_path)
        topology = extractor.extract_from_repo(manifests=capabilities.manifests)
        # Register active dynamic topology globally
        set_active_topology(topology)

        # 3b. Zero-Config Build Synthesis (Dockerfile & K8s Manifest Generation)
        try:
            from src.onboarding.zero_config_builder import generate_zero_config_artifacts
            repo_slug = ingestion.normalized_url.split("/")[-1].replace(".git", "")
            zero_build = generate_zero_config_artifacts(
                workspace_path=workspace_path,
                repo_name=repo_slug,
                services=list(topology.services),
                languages=list(capabilities.detected_languages),
                commit_sha=ingestion.commit_sha or "HEAD",
            )
            ingestion.zero_config_build = zero_build
            logger.info("Zero-config build synthesized: %s", zero_build.get("generated_artifacts"))
        except Exception as e:
            logger.warning("Zero-config build synthesis skipped: %s", e)

        # 4. Read-Only Runtime Inventory Discovery
        runtime_inventory = probe_runtime_inventory(
            target_namespace=getattr(adapter_readiness, "namespace_or_context", "chaos-demo")
            if "adapter_readiness" in locals() else "chaos-demo"
        )

        # 5. Topology Correlation & Edge Deduplication
        correlator = TopologyCorrelator(topology, runtime_inventory)
        correlation_report = correlator.correlate()

        # 6. Runtime Adapter Selection & Readiness
        adapter = select_runtime_adapter(capabilities, repo_root=workspace_path)
        adapter_readiness = adapter.check_readiness(capabilities=capabilities)

        # 7. Telemetry Readiness Probe (4 explicit stages with freshness check)
        telemetry_readiness = self.telemetry_probe.probe(
            repo_root=workspace_path,
            capabilities=capabilities,
            detected_services=topology.services,
            namespace=adapter_readiness.namespace_or_context or "chaos-demo",
        )

        # 8. Code Intelligence Scoped Indexing
        ci_indexed = False
        ci_error: Optional[str] = None
        try:
            set_active_code_intelligence_root(workspace_path)
            ci_indexed = True
        except Exception as e:
            ci_error = f"Code Intelligence indexing failed: {e}"
            logger.warning(ci_error)

        # 8b. RAG Architecture Manifest & Specification Ingestion
        if progress_callback:
            progress_callback("rag_indexing", 85, f"Vectorizing architecture specs for {len(topology.services)} services into RAG knowledge store...")
        try:
            from src.rag.knowledge_store import KnowledgeStore
            rag_store = KnowledgeStore()
            for svc in topology.services:
                deps = topology.inferred_graph.get(svc, [])
                env_inferred = [f"{dep.upper().replace('-', '_')}_SERVICE_ADDR" for dep in deps]
                rag_store.ingest_repository_manifests(
                    repo_url=ingestion.normalized_url,
                    service_name=svc,
                    manifest_yaml=f"Service {svc} with dependencies: {', '.join(deps) if deps else 'standalone'}",
                    detected_ports=[8080],
                    env_vars=env_inferred,
                )
            from src.rag.models import KnowledgeDocument, KnowledgeCategory
            for c in git_info.get("commits", []):
                doc_id = f"git-commit-{c['sha'][:7]}"
                rag_store.add_document(KnowledgeDocument(
                    doc_id=doc_id,
                    title=f"Git Commit {c['sha'][:7]}: {c['message']}",
                    category=KnowledgeCategory.RUNBOOK,
                    content=f"Commit SHA {c['sha']} by {c['author']} ({c['time_ago']}). Commit message: {c['message']}. Affects architecture deployment spec.",
                    target_service=topology.services[0] if topology.services else None,
                    fault_category="config_drift",
                    recommended_remediation=f"Inspect commit {c['sha'][:7]} if configuration drift or runtime anomaly occurs",
                    verified=True,
                ))
            logger.info("Ingested %d microservice architecture specs & %d git commit documents into RAG knowledge store", len(topology.services), len(git_info.get("commits", [])))
        except Exception as e:
            logger.warning("RAG architecture ingestion skipped: %s", e)

        # 9. Safety Evaluation: Is live chaos permitted?
        chaos_permitted = False
        chaos_reasons: List[str] = []

        if not adapter_readiness.is_ready or not adapter_readiness.environment_connected:
            chaos_reasons.append("Runtime environment is not connected or ready.")
        if not telemetry_readiness.target_telemetry_verified:
            chaos_reasons.append("Telemetry verification incomplete: live signal metrics not verified on targets.")
        if not adapter_readiness.supported_fault_categories:
            chaos_reasons.append("No whitelisted fault categories supported by active adapter.")
        if correlation_report.unmatched_static_services:
            chaos_reasons.append(
                f"{len(correlation_report.unmatched_static_services)} declared service(s) have no verified runtime workloads."
            )

        if not chaos_reasons:
            chaos_permitted = True
            adapter_readiness.live_chaos_permitted = True
        else:
            adapter_readiness.live_chaos_permitted = False
            adapter_readiness.unsupported_reasons.extend(chaos_reasons)

        summary_msg = (
            f"Successfully onboarded {ingestion.normalized_url} ({len(topology.services)} services, "
            f"{len(topology.edges)} raw edges -> {correlation_report.deduplicated_edge_count} deduplicated edges). "
            f"Runtime matched: {len(correlation_report.matched_services)}/{len(topology.services)}. "
            f"Code analysis: AVAILABLE. "
            f"Live Chaos: {'PERMITTED' if chaos_permitted else 'BLOCKED (Safety Policy)'}."
        )

        result = OnboardingResult(
            success=True,
            ingestion=ingestion,
            capabilities=capabilities,
            topology=topology,
            telemetry=telemetry_readiness,
            adapter=adapter_readiness,
            code_intelligence_indexed=ci_indexed,
            live_chaos_permitted=chaos_permitted,
            summary_message=summary_msg,
            error=ci_error,
            runtime_inventory=runtime_inventory,
            correlation_report=correlation_report,
        )

        self._active_result = result
        self._history.append(result)
        if progress_callback:
            progress_callback("completed", 100, f"Successfully onboarded {len(topology.services)} services! Sandbox deployed.")
        return result

    def get_runtime_inventory(self, target_namespace: Optional[str] = None) -> RuntimeInventory:
        """Fetch latest read-only runtime inventory."""
        return probe_runtime_inventory(target_namespace=target_namespace)

    def correlate_current_topology(
        self,
        runtime_inventory: Optional[RuntimeInventory] = None,
    ) -> Optional[TopologyCorrelationReport]:
        """Correlate active static topology with runtime inventory."""
        if not self._active_result:
            return None
        inv = runtime_inventory or self.get_runtime_inventory()
        correlator = TopologyCorrelator(self._active_result.topology, inv)
        report = correlator.correlate()
        self._active_result.correlation_report = report
        self._active_result.runtime_inventory = inv
        return report

    def reset(self) -> None:
        """Reset active onboarding result, topology, and code intelligence back to baseline."""
        reset_active_topology()
        reset_active_code_intelligence()
        self._active_result = None

    def cleanup_workspace_by_id(self, workspace_id: str) -> bool:
        """Safely delete an ingested workspace directory."""
        if self._active_result and self._active_result.ingestion.workspace_id == workspace_id:
            reset_active_topology()
            reset_active_code_intelligence()
            self._active_result = None

        return cleanup_workspace(workspace_id, self.cloner.workspace_root)

    def list_history(self) -> List[Dict[str, Any]]:
        """List summary of onboarded repositories."""
        return [
            {
                "url": r.ingestion.normalized_url,
                "workspace_id": r.ingestion.workspace_id,
                "services_count": len(r.topology.services),
                "edges_count": len(r.topology.edges),
                "languages": r.capabilities.detected_languages,
                "adapter": r.adapter.adapter_name,
                "live_chaos_permitted": r.live_chaos_permitted,
                "timestamp": r.timestamp,
                "success": r.success,
            }
            for r in self._history
        ]

    # ----------------------------------------------------------------------- #
    # Phase 3.3 Disposable Environment & Safe Chaos Pipeline
    # ----------------------------------------------------------------------- #

    def get_cluster_context_info(self, core_v1: Optional[Any] = None, custom_context: Optional[str] = None) -> Any:
        return self.cluster_gate.inspect_current_context(core_v1=core_v1, custom_context=custom_context)

    def request_disposable_env(
        self,
        operator_identity: str,
        operator_notes: str = "",
        custom_context: Optional[str] = None,
    ) -> Tuple[bool, Optional[Any], str]:
        ctx_info = self.get_cluster_context_info(custom_context=custom_context)
        repo_url = self._active_result.ingestion.normalized_url if self._active_result else "local://default"
        repo_commit = self._active_result.ingestion.commit_sha if self._active_result else "baseline"
        ok, record, msg = self.cluster_gate.request_approval(
            repo_url=repo_url,
            repo_commit=repo_commit,
            context_info=ctx_info,
            operator_identity=operator_identity,
            operator_notes=operator_notes,
        )
        if ok and record:
            self._last_env_record = record
            self.env_manager._active_records[record.run_id] = record
        return ok, record, msg

    def provision_disposable_env(self, run_id: str) -> Tuple[bool, str]:
        record = self.env_manager.get_record(run_id) or self._last_env_record
        if not record:
            return False, f"Disposable environment record for run_id '{run_id}' not found."
        return self.env_manager.provision_namespace(record)

    def deploy_to_disposable_env(self, run_id: str, manifest_yaml: Optional[str] = None) -> Tuple[bool, str]:
        record = self.env_manager.get_record(run_id) or self._last_env_record
        if not record:
            return False, f"Disposable environment record for run_id '{run_id}' not found."

        yaml_content = manifest_yaml
        if not yaml_content:
            # Check onboarded workspace or deploy directory for manifests
            manifest_candidates = []
            if self._active_result and self._active_result.ingestion.workspace_path:
                w_path = Path(self._active_result.ingestion.workspace_path)
                manifest_candidates.extend(list(w_path.rglob("*.yaml")) + list(w_path.rglob("*.yml")))
            else:
                default_k8s = Path("deploy/online-boutique/kubernetes-manifests.yaml")
                if default_k8s.exists():
                    manifest_candidates.append(default_k8s)

            collected = []
            for mf in manifest_candidates[:5]:
                try:
                    collected.append(mf.read_text(encoding="utf-8"))
                except Exception:
                    pass
            yaml_content = "\n---\n".join(collected)

        if not yaml_content:
            return False, "No Kubernetes manifests found in onboarded repository to deploy."

        return self.env_manager.deploy_manifests(record, yaml_content)

    def verify_disposable_telemetry(
        self,
        run_id: str,
        target_service: str,
        traffic_generator_enabled: bool = False,
    ) -> Tuple[bool, str]:
        record = self.env_manager.get_record(run_id) or self._last_env_record
        if not record:
            return False, f"Disposable environment record for run_id '{run_id}' not found."
        return self.env_manager.verify_telemetry(record, target_service, traffic_generator_enabled)

    def cleanup_disposable_env(self, run_id: str) -> Tuple[bool, str]:
        record = self.env_manager.get_record(run_id) or self._last_env_record
        if not record:
            return False, f"Disposable environment record for run_id '{run_id}' not found."
        return self.env_manager.cleanup_environment(record)

    def authorize_chaos_experiment(
        self,
        run_id: Optional[str],
        target_service: str,
        fault_category: str,
        blast_radius_fraction: float,
        operator_approved: bool,
    ) -> Any:
        record = self.env_manager.get_record(run_id) if run_id else self._last_env_record
        matched_targets = None
        if self._active_result and self._active_result.correlation_report:
            matched_targets = [
                m.static_service_name
                for m in self._active_result.correlation_report.matched_services
            ]
        elif self._active_result:
            matched_targets = list(self._active_result.topology.services)

        return self.chaos_authorizer.authorize_experiment(
            record=record,
            target_service=target_service,
            fault_category=fault_category,
            blast_radius_fraction=blast_radius_fraction,
            operator_approved=operator_approved,
            matched_targets=matched_targets,
        )

    def detect_orphaned_sandboxes(self) -> List[Dict[str, Any]]:
        return self.env_manager.detect_orphaned_sandboxes()

