"""
RAG Knowledge Store & Closed-Loop Incident Memory.

Provides isolated knowledge retrieval for SRE runbooks, remediation policies,
repository manifests, and empirical closed-loop memories of verified recoveries.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from src.config import EVAL
from src.environment.models import EndToEndExperimentRecord, ExperimentOutcome
from src.rag.models import KnowledgeCategory, KnowledgeDocument, RetrievalResult

logger = logging.getLogger("rag.knowledge_store")


# --------------------------------------------------------------------------- #
# Default Curated SRE Runbooks & Remediation Policies
# --------------------------------------------------------------------------- #

DEFAULT_KNOWLEDGE_DOCUMENTS = [
    KnowledgeDocument(
        doc_id="rb-pod-termination-01",
        title="Pod Termination & CrashLoopBackOff Recovery Runbook",
        category=KnowledgeCategory.RUNBOOK,
        content=(
            "When a microservice pod terminates abruptly or encounters unhandled SIGKILL/OOM, "
            "verify whether deployment replicas remain active. Apply 'kubectl rollout restart deployment/<service>' "
            "to trigger an orderly RollingUpdate. If an unready pod persists, replace that single unready replica "
            "while preserving healthy instances. Verify readiness probes succeed before declaring recovery."
        ),
        target_service=None,
        fault_category="pod_termination",
        recommended_remediation="kubectl rollout restart deployment/{target_service}",
        verified=True,
        metadata={"risk": "LOW", "remediation_category": "restart_based"},
    ),
    KnowledgeDocument(
        doc_id="rb-network-latency-02",
        title="Network Latency & Upstream Timeout Remediation Policy",
        category=KnowledgeCategory.POLICY,
        content=(
            "Severe latency spikes (>400ms p99) between microservices indicate synthetic delay injection, "
            "flapping Istio sidecars, or network interface bottlenecks. First terminate active NetworkChaos "
            "custom resources targeting the service label. If latency persists, recycle the ingress pod to reset "
            "TCP connection pools and check service endpoints."
        ),
        target_service=None,
        fault_category="network_latency",
        recommended_remediation="delete active network_chaos CRD and verify connection pools",
        verified=True,
        metadata={"risk": "MINIMAL", "remediation_category": "crd_remediation"},
    ),
    KnowledgeDocument(
        doc_id="rb-resource-exhaustion-03",
        title="CPU/Memory Resource Starvation Mitigation Runbook",
        category=KnowledgeCategory.RUNBOOK,
        content=(
            "Sustained CPU saturation (>85%) or memory leaks cause queue buildup and 504 Gateway Timeouts. "
            "First scale deployment replicas horizontally by +1 to distribute client load. Simultaneously "
            "terminate active StressChaos stressors. If memory limits are exceeded, verify container LimitRanges "
            "and restart the degraded deployment to clear accumulated buffers."
        ),
        target_service=None,
        fault_category="resource_exhaustion",
        recommended_remediation="kubectl scale deployment/{target_service} --replicas={replicas+1} and clean stressors",
        verified=True,
        metadata={"risk": "LOW", "remediation_category": "horizontal_scaling"},
    ),
    KnowledgeDocument(
        doc_id="rb-packet-loss-04",
        title="High Packet Loss & RPC Retry Cascade Policy",
        category=KnowledgeCategory.POLICY,
        content=(
            "Packet loss rates exceeding 15% cause exponential gRPC backoff and degraded downstream dependencies. "
            "Immediately inspect and remove any NetworkChaos packet loss rules applied to the service namespace. "
            "Perform a readiness check on the pod network interface to verify round-trip latency returns below 50ms."
        ),
        target_service=None,
        fault_category="packet_loss",
        recommended_remediation="delete network_chaos loss CRD and verify gRPC ping",
        verified=True,
        metadata={"risk": "MINIMAL", "remediation_category": "crd_remediation"},
    ),
    KnowledgeDocument(
        doc_id="rb-config-drift-05",
        title="Configuration Drift & Corrupted Environment Variable Reversion",
        category=KnowledgeCategory.RUNBOOK,
        content=(
            "Configuration mutations (such as corrupted PORT, invalid DB hosts, or malformed ConfigMaps) cause "
            "immediate CrashLoopBackOff that cannot be cured by simple pod restarts. Compare the live active "
            "deployment spec with the baseline repository manifest using Code Intelligence AST diffing. "
            "Extract corrupted parameters (e.g. PORT=99999 or CHAOS_DRIFT_INJECTED) and apply a corrected AppsV1 patch. "
            "Run a server-side dry-run before applying the patch to guarantee zero manifest schema errors."
        ),
        target_service=None,
        fault_category="configuration_drift",
        recommended_remediation="apply corrected AppsV1 deployment patch restoring baseline env vars",
        verified=True,
        metadata={"risk": "LOW", "remediation_category": "configuration_based"},
    ),
    KnowledgeDocument(
        doc_id="rb-emergent-06",
        title="Emergent & Novel Failure Adaptive Remediation Policy",
        category=KnowledgeCategory.POLICY,
        content=(
            "For novel, multi-tier failure patterns not matching classic categories, the Recovery Agent formulates "
            "adaptive typed operations bounded by strict safety validation. All commands must include explicit "
            "namespace flags, never invoke shell deletion of root namespaces, and pass server-side dry-run validation."
        ),
        target_service=None,
        fault_category="emergent",
        recommended_remediation="apply validated typed remediation within namespace boundary",
        verified=True,
        metadata={"risk": "MEDIUM", "remediation_category": "dynamic"},
    ),
]


class KnowledgeStore:
    """Retrieval-Augmented Generation store and closed-loop memory for incident recovery."""

    def __init__(self, storage_dir: Optional[Path | str] = None):
        self.storage_dir = Path(storage_dir or EVAL.results_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.json_path = self.storage_dir / "rag_knowledge.json"

        self._documents: Dict[str, KnowledgeDocument] = {}
        self._load_or_initialize()

    def _load_or_initialize(self) -> None:
        """Load persisted knowledge store or seed with default curated runbooks."""
        if self.json_path.exists():
            try:
                with open(self.json_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for item in data:
                        doc = KnowledgeDocument.from_dict(item)
                        self._documents[doc.doc_id] = doc
                logger.info("Loaded %d documents into RAG knowledge store", len(self._documents))
                return
            except Exception as exc:
                logger.warning("Failed to parse %s (%s); reseeding defaults", self.json_path, exc)

        # Seed defaults
        for doc in DEFAULT_KNOWLEDGE_DOCUMENTS:
            self._documents[doc.doc_id] = doc
        self._persist()

    def _persist(self) -> None:
        """Atomically persist the knowledge index or surface a durability error."""
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", delete=False,
                dir=self.storage_dir, prefix="rag-knowledge-", suffix=".tmp",
            ) as f:
                temp_name = f.name
                json.dump([doc.to_dict() for doc in self._documents.values()], f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_name, self.json_path)
        except Exception as exc:
            raise RuntimeError(f"Failed to persist RAG knowledge store at {self.json_path}: {exc}") from exc
        finally:
            if temp_name and os.path.exists(temp_name):
                os.unlink(temp_name)

    def count(self) -> int:
        return len(self._documents)

    def get_categories_count(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for doc in self._documents.values():
            cat = doc.category.value
            counts[cat] = counts.get(cat, 0) + 1
        return counts

    def get_status(self) -> Dict[str, Any]:
        """Summary metrics of documents, categories, and closed-loop memory for telemetry and API."""
        cat_counts = self.get_categories_count()
        verified_count = sum(1 for d in self._documents.values() if d.category == KnowledgeCategory.INCIDENT_HISTORY)
        return {
            "total_documents": len(self._documents),
            "documents_by_category": cat_counts,
            "verified_incident_records": verified_count,
            "storage_path": str(self.json_path),
        }

    def ingest_document(self, doc: KnowledgeDocument) -> bool:
        """Convenience method to ingest a KnowledgeDocument."""
        self.add_document(doc)
        return True

    def add_document(self, doc: KnowledgeDocument) -> None:
        """Add or update a knowledge document with isolation metadata."""
        previous = self._documents.get(doc.doc_id)
        self._documents[doc.doc_id] = doc
        try:
            self._persist()
        except Exception:
            if previous is None:
                self._documents.pop(doc.doc_id, None)
            else:
                self._documents[doc.doc_id] = previous
            raise

    def ingest_repository_manifests(
        self,
        repo_url: str,
        service_name: str,
        manifest_yaml: str,
        detected_ports: Optional[List[int]] = None,
        env_vars: Optional[List[str]] = None,
    ) -> str:
        """Ingest repository-specific architecture configuration to ground recovery in code reality."""
        doc_id = f"arch-{re.sub(r'[^a-zA-Z0-9]', '-', service_name).lower()}"
        content = (
            f"Repository: {repo_url}\n"
            f"Service: {service_name}\n"
            f"Configured Ports: {detected_ports or []}\n"
            f"Expected Environment Variables: {env_vars or []}\n"
            f"Deployment Manifest Overview:\n{manifest_yaml[:800]}"
        )
        doc = KnowledgeDocument(
            doc_id=doc_id,
            title=f"Architecture Specification: {service_name}",
            category=KnowledgeCategory.ARCHITECTURE_CONFIG,
            content=content,
            source_repo=repo_url,
            target_service=service_name,
            recommended_remediation=f"Restore {service_name} deployment to baseline configuration",
            verified=True,
            metadata={"ports": detected_ports or [], "env_vars": env_vars or []},
        )
        self.add_document(doc)
        return doc_id

    def record_verified_incident(self, record: EndToEndExperimentRecord) -> Optional[KnowledgeDocument]:
        """
        Closed-loop memory: Ingest only demonstrably RECOVERED experiments as exemplars.
        Fails closed: unobserved faults, non-injected experiments, failed recoveries,
        or unverified runs are NEVER stored.

        Simulated runs are explicitly tagged as simulated exemplars and never labeled
        as verified live recoveries.
        """
        if record.outcome != ExperimentOutcome.RECOVERED or not record.validation_passed:
            logger.info("Skipping RAG ingestion for unrecovered experiment %s (%s)", record.experiment_id, record.outcome)
            return None

        is_sim = bool(getattr(record, "is_simulated", False) or getattr(record, "mode", "live") == "simulated")
        if not record.fault_injected or not record.anomaly_observed:
            logger.info("Skipping incident memory without injected and observed fault evidence: %s", record.experiment_id)
            return None
        if not is_sim:
            telemetry = (record.pre_fault_telemetry, record.fault_telemetry, record.post_recovery_telemetry)
            fresh_telemetry = all(
                isinstance(item, dict)
                and item.get("metrics_available") is True
                and isinstance(item.get("sample_count"), int)
                and item.get("sample_count", 0) > 0
                and isinstance(item.get("freshness_seconds"), (int, float))
                and 0 <= item["freshness_seconds"] <= 180
                for item in telemetry
            )
            if (
                not record.cleanup_verified
                or not getattr(record, "fault_cleanup_verified", False)
                or not getattr(record, "fault_activation_verified", False)
                or not fresh_telemetry
            ):
                logger.info("Skipping live incident memory without verified activation, cleanup, and fresh telemetry: %s", record.experiment_id)
                return None

        # Store only the measurements supplied by the run record. A model or
        # template must never add symptoms that were not observed.
        def metric_summary(snapshot: Optional[Dict[str, Any]]) -> str:
            if not isinstance(snapshot, dict):
                return "unavailable"
            p99 = snapshot.get("p99_latency_ms")
            errors = snapshot.get("error_rate")
            return f"p99={p99} ms, error_rate={errors}" if p99 is not None or errors is not None else "recorded metrics"

        prefix = "Simulated Incident Recovery Exemplar" if is_sim else "Verified Live Incident Recovery"
        title = f"{prefix}: {record.target_service} ({record.fault_category})"
        content = (
            f"Past Incident [{record.experiment_id}] ({'SIMULATED' if is_sim else 'LIVE CLUSTER'}):\n"
            f"Target Microservice: {record.target_service}\n"
            f"Fault Injected: {record.fault_category}\n"
            f"Execution Mode: {'Simulated' if is_sim else 'Live Kubernetes Cluster'}\n"
            f"Pre-fault telemetry: {metric_summary(record.pre_fault_telemetry)}\n"
            f"Fault-period telemetry: {metric_summary(record.fault_telemetry)}\n"
            f"Recovery telemetry: {metric_summary(record.post_recovery_telemetry)}\n"
            f"Applied Recovery Action: {record.recovery_action or 'not recorded'}\n"
            f"Time to Recovery: {record.ttr_seconds if record.ttr_seconds is not None else 'not measured'} seconds\n"
            f"Validation Status: Passed\n"
            f"Namespace: {record.namespace}\n"
            f"Repository: {record.repo_url} (Commit: {record.repo_commit})"
        )
        doc_id = f"mem-inc-{record.experiment_id}"
        doc = KnowledgeDocument(
            doc_id=doc_id,
            title=title,
            category=KnowledgeCategory.INCIDENT_HISTORY,
            content=content,
            source_repo=record.repo_url,
            target_service=record.target_service,
            applicable_services=[record.target_service],
            fault_category=record.fault_category,
            recommended_remediation=record.recovery_action,
            verified=(not is_sim),
            empirical_ttr_seconds=record.ttr_seconds,
            metadata={
                "experiment_id": record.experiment_id,
                "ttr_seconds": record.ttr_seconds,
                "operator": record.operator_identity,
                "is_simulated": is_sim,
                "execution_mode": "simulated" if is_sim else "live",
            },
        )
        self.add_document(doc)
        logger.info("Recorded %s exemplar into closed-loop memory: %s", "simulated" if is_sim else "verified live", doc_id)
        return doc

    def search(
        self,
        query: Optional[str] = None,
        target_service: Optional[str] = None,
        service: Optional[str] = None,
        fault_category: Optional[str] = None,
        query_text: Optional[str] = None,
        repo_url: Optional[str] = None,
        limit: int = 3,
    ) -> List[RetrievalResult]:
        """
        Retrieve relevant knowledge documents, isolating by repository context
        while allowing access to universal system runbooks.
        """
        actual_query = query or query_text
        actual_service = service or target_service
        tokens: Set[str] = set()
        if actual_query:
            tokens.update(re.findall(r"\w+", actual_query.lower()))
        if actual_service:
            tokens.update(re.findall(r"\w+", actual_service.lower()))
        if fault_category:
            tokens.update(re.findall(r"\w+", fault_category.lower()))


        scored_results: List[RetrievalResult] = []

        for doc in self._documents.values():
            # Project isolation: If doc has a source_repo, require match with repo_url if supplied
            if doc.source_repo and repo_url and doc.source_repo != repo_url:
                continue

            score = 0.0
            matched_terms: List[str] = []

            # Category and service exact boosts
            if fault_category and doc.fault_category and doc.fault_category.lower() == fault_category.lower():
                score += 3.0
                matched_terms.append(f"fault:{fault_category}")

            if actual_service:
                doc_svcs = (doc.applicable_services or []) + ([doc.target_service] if doc.target_service else [])
                if any(s.lower() == actual_service.lower() for s in doc_svcs):
                    score += 2.5
                    matched_terms.append(f"service:{actual_service}")


            # Incident history verified boost
            if doc.category == KnowledgeCategory.INCIDENT_HISTORY:
                score += 1.5

            # Textual relevance
            doc_text = f"{doc.title} {doc.content} {doc.recommended_remediation or ''}".lower()
            for token in tokens:
                if len(token) > 2 and token in doc_text:
                    score += 0.5
                    matched_terms.append(token)

            if score > 0.5:
                # Extract evidence snippet
                snippet = doc.content[:240] + ("..." if len(doc.content) > 240 else "")
                scored_results.append(
                    RetrievalResult(
                        document=doc,
                        score=score,
                        matched_terms=list(set(matched_terms)),
                        evidence_snippet=snippet,
                    )
                )

        # Sort descending by relevance score
        scored_results.sort(key=lambda r: r.score, reverse=True)
        return scored_results[:limit]
