"""
Topology Correlator & Workload Reconciliation (Phase 3.2).

Reconciles static repository topology with read-only runtime inventory:
  1. Matches static service definitions to runtime workloads (Deployments, StatefulSets, Containers)
     using explicit names, labels, and selector evidence with confidence scoring.
  2. Detects:
     - Unmatched static services (declared in manifests but absent at runtime)
     - Unexpected runtime workloads (running in cluster/docker but absent in repo)
     - Ambiguous service mappings (multiple candidate workloads)
     - Duplicate logical dependency edges across manifests
  3. Deduplicates logical dependency edges for blast-radius impact calculations while
     retaining individual evidence records for auditing.
  4. Never invents runtime connections from service names alone.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from src.onboarding.models import (
    DynamicTopology,
    MatchStatus,
    RuntimeInventory,
    RuntimeType,
    ServiceMatch,
    TopologyCorrelationReport,
    TopologyEdge,
)

logger = logging.getLogger("onboarding.topology_correlator")


class TopologyCorrelator:
    """Correlates static repository topology with active runtime resources."""

    def __init__(
        self,
        static_topology: DynamicTopology,
        runtime_inventory: RuntimeInventory,
    ) -> None:
        self.static_topology = static_topology
        self.runtime_inventory = runtime_inventory

    def correlate(self) -> TopologyCorrelationReport:
        """Execute reconciliation and produce structured correlation report."""
        static_services = list(self.static_topology.services)
        matched_services: List[ServiceMatch] = []
        unmatched_static: List[str] = []
        ambiguous_matches: List[ServiceMatch] = []
        matched_runtime_names: Set[str] = set()

        # Build runtime lookup tables
        k8s_workloads: Dict[str, Dict[str, Any]] = {}
        for dep in self.runtime_inventory.deployments:
            k8s_workloads[dep.name.lower()] = {
                "name": dep.name,
                "kind": "Deployment",
                "labels": dep.labels,
                "selectors": dep.selectors,
                "status": dep.status,
            }
        for sts in self.runtime_inventory.statefulsets:
            k8s_workloads[sts.name.lower()] = {
                "name": sts.name,
                "kind": "StatefulSet",
                "labels": sts.labels,
                "selectors": sts.selectors,
                "status": sts.status,
            }

        docker_workloads: Dict[str, Dict[str, Any]] = {}
        for c in self.runtime_inventory.containers:
            docker_workloads[c.name.lower()] = {
                "name": c.name,
                "kind": "Container",
                "labels": c.labels,
                "status": c.status,
                "image": c.image,
            }

        # 1. Match each static service to runtime resources
        for svc in static_services:
            match = self._match_service(svc, k8s_workloads, docker_workloads)
            if match.match_status == MatchStatus.MATCHED:
                matched_services.append(match)
                if match.runtime_resource_name:
                    matched_runtime_names.add(match.runtime_resource_name.lower())
            elif match.match_status == MatchStatus.AMBIGUOUS:
                ambiguous_matches.append(match)
                matched_services.append(match)
            else:
                unmatched_static.append(svc)
                matched_services.append(match)

        # 2. Identify unexpected runtime workloads (running workloads not defined in static repo)
        unexpected_workloads: List[str] = []
        if self.runtime_inventory.connected:
            for w_name, w_info in k8s_workloads.items():
                if w_name not in matched_runtime_names:
                    # Filter out system workloads (e.g. kube-system, chaos-mesh-controller)
                    if not any(token in w_name for token in ("chaos-daemon", "chaos-dashboard", "chaos-controller")):
                        unexpected_workloads.append(f"{w_info['kind']}/{w_info['name']}")

            for c_name, c_info in docker_workloads.items():
                if c_name not in matched_runtime_names:
                    unexpected_workloads.append(f"Container/{c_info['name']}")

        # 3. Deduplicate dependency edges for impact calculation
        dedup_edges, dedup_graph, raw_count, dedup_count = self._deduplicate_edges()
        dup_removed = raw_count - dedup_count

        # 4. Compute overall correlation confidence
        total_static = len(static_services)
        matched_count = sum(1 for m in matched_services if m.match_status == MatchStatus.MATCHED)
        correlation_conf = round(matched_count / max(total_static, 1), 2) if self.runtime_inventory.connected else 0.0

        # 5. Build summary notes
        summary_notes: List[str] = []
        if not self.runtime_inventory.connected:
            summary_notes.append("Runtime environment is disconnected; static topology unverified at runtime.")
        else:
            summary_notes.append(
                f"Reconciled {matched_count}/{total_static} static services with active runtime workloads (confidence: {correlation_conf:.0%})."
            )
            if unmatched_static:
                summary_notes.append(
                    f"{len(unmatched_static)} static service(s) are UNMATCHED in runtime environment: {', '.join(unmatched_static)}."
                )
            if unexpected_workloads:
                summary_notes.append(
                    f"{len(unexpected_workloads)} unexpected active runtime workload(s) found: {', '.join(unexpected_workloads[:5])}."
                )
            if dup_removed > 0:
                summary_notes.append(
                    f"Deduplicated {dup_removed} redundant dependency evidence records into {dedup_count} canonical logical edges."
                )

        return TopologyCorrelationReport(
            static_services=static_services,
            matched_services=matched_services,
            unmatched_static_services=unmatched_static,
            unexpected_runtime_workloads=unexpected_workloads,
            ambiguous_matches=ambiguous_matches,
            deduplicated_edges=dedup_edges,
            deduplicated_graph=dedup_graph,
            raw_evidence_count=raw_count,
            deduplicated_edge_count=dedup_count,
            duplicate_edges_removed=dup_removed,
            correlation_confidence=correlation_conf,
            summary_notes=summary_notes,
        )

    def _match_service(
        self,
        service_name: str,
        k8s_workloads: Dict[str, Dict[str, Any]],
        docker_workloads: Dict[str, Dict[str, Any]],
    ) -> ServiceMatch:
        """Attempt to match a single service against discovered Kubernetes/Docker workloads."""
        svc_lower = service_name.lower()
        candidates: List[Tuple[str, str, float, str]] = []  # (resource_name, kind, confidence, evidence)

        # 1. Exact name match in Kubernetes workloads
        if svc_lower in k8s_workloads:
            info = k8s_workloads[svc_lower]
            candidates.append((
                info["name"],
                info["kind"],
                1.0,
                f"Exact match on {info['kind']} metadata.name '{info['name']}'",
            ))

        # 2. Kubernetes label/selector match
        for w_lower, info in k8s_workloads.items():
            if w_lower == svc_lower:
                continue
            labels = info.get("labels", {})
            selectors = info.get("selectors", {})
            for lbl_key, lbl_val in {**labels, **selectors}.items():
                if lbl_key in ("app", "app.kubernetes.io/name", "service", "name") and lbl_val.lower() == svc_lower:
                    candidates.append((
                        info["name"],
                        info["kind"],
                        0.95,
                        f"Matched {info['kind']} selector/label {lbl_key}='{lbl_val}'",
                    ))

        # 3. Docker container name or compose label match
        for c_lower, c_info in docker_workloads.items():
            # Exact container name
            if c_lower == svc_lower:
                candidates.append((
                    c_info["name"],
                    "Container",
                    1.0,
                    f"Exact match on Docker container name '{c_info['name']}'",
                ))
            # Docker Compose service label (com.docker.compose.service)
            compose_svc = c_info.get("labels", {}).get("com.docker.compose.service", "").lower()
            if compose_svc == svc_lower:
                candidates.append((
                    c_info["name"],
                    "Container",
                    0.95,
                    f"Matched Compose container label com.docker.compose.service='{compose_svc}'",
                ))
            # Standard compose naming pattern: <project>_<service>_<index>
            elif re.search(rf"[_\-]{re.escape(svc_lower)}[_\-]\d+$", c_lower):
                candidates.append((
                    c_info["name"],
                    "Container",
                    0.90,
                    f"Matched Compose container naming pattern '{c_info['name']}'",
                ))

        # Evaluate candidate matches
        if not candidates:
            return ServiceMatch(
                static_service_name=service_name,
                runtime_resource_name=None,
                runtime_kind=None,
                match_status=MatchStatus.UNMATCHED,
                match_confidence=0.0,
                evidence=["No matching runtime resource found in active environment."],
            )

        # Check for ambiguity: multiple different resource names with high confidence
        unique_resource_names = {c[0] for c in candidates}
        if len(unique_resource_names) > 1:
            names_str = ", ".join(unique_resource_names)
            return ServiceMatch(
                static_service_name=service_name,
                runtime_resource_name=list(unique_resource_names)[0],
                runtime_kind="Ambiguous",
                match_status=MatchStatus.AMBIGUOUS,
                match_confidence=0.50,
                evidence=[f"Multiple conflicting runtime workloads match service: {names_str}"],
            )

        # Single best match
        best_cand = max(candidates, key=lambda x: x[2])
        all_evidence = [c[3] for c in candidates]
        return ServiceMatch(
            static_service_name=service_name,
            runtime_resource_name=best_cand[0],
            runtime_kind=best_cand[1],
            match_status=MatchStatus.MATCHED,
            match_confidence=best_cand[2],
            evidence=all_evidence,
        )

    def _deduplicate_edges(self) -> Tuple[List[TopologyEdge], Dict[str, List[str]], int, int]:
        """
        Deduplicates logical dependency edges for impact calculation while
        retaining individual evidence records for auditing.
        """
        raw_edges = self.static_topology.edges
        raw_count = len(raw_edges)

        # Map (source, target) -> List[TopologyEdge]
        edge_groups: Dict[Tuple[str, str], List[TopologyEdge]] = {}
        for edge in raw_edges:
            key = (edge.source_service, edge.target_service)
            edge_groups.setdefault(key, []).append(edge)

        dedup_edges: List[TopologyEdge] = []
        dedup_graph: Dict[str, List[str]] = {}

        # Ensure all services exist as nodes in dedup_graph
        for svc in self.static_topology.services:
            dedup_graph.setdefault(svc, [])

        for (src, tgt), group in sorted(edge_groups.items()):
            # Aggregate evidence files and details
            all_files = sorted(list({e.evidence_file for e in group if e.evidence_file}))
            all_relations = sorted(list({e.relation_type for e in group}))
            max_confidence = max(e.confidence for e in group)
            is_ambig = any(e.is_ambiguous for e in group)

            combined_details = (
                f"Supported by {len(group)} evidence record(s): "
                f"types={', '.join(all_relations)}; files={', '.join(all_files)}"
            )

            canonical_edge = TopologyEdge(
                source_service=src,
                target_service=tgt,
                relation_type="/".join(all_relations),
                evidence_file=", ".join(all_files),
                confidence=max_confidence,
                details=combined_details,
                is_ambiguous=is_ambig,
            )
            dedup_edges.append(canonical_edge)

            # Insert strictly once into dedup_graph
            dedup_graph.setdefault(src, [])
            if tgt not in dedup_graph[src] and src != tgt:
                dedup_graph[src].append(tgt)

        for src in dedup_graph:
            dedup_graph[src].sort()

        dedup_count = len(dedup_edges)
        return dedup_edges, dedup_graph, raw_count, dedup_count

    @staticmethod
    def calculate_blast_radius(
        target_service: str,
        dependency_graph: Dict[str, List[str]],
    ) -> Dict[str, Any]:
        """
        Calculates blast radius fraction using reversed graph traversal
        (consumers depending on target_service).

        Demonstrates that duplicate logical edges CANNOT inflate blast radius.
        """
        reverse_edges: Dict[str, List[str]] = {svc: [] for svc in dependency_graph}
        for consumer, deps in dependency_graph.items():
            for dep in deps:
                if dep in reverse_edges and consumer not in reverse_edges[dep]:
                    reverse_edges[dep].append(consumer)

        impacted = {target_service} if target_service in reverse_edges else set()
        queue = list(impacted)
        while queue:
            curr = queue.pop(0)
            for consumer in reverse_edges.get(curr, []):
                if consumer not in impacted:
                    impacted.add(consumer)
                    queue.append(consumer)

        total_services = max(len(dependency_graph), 1)
        ordered_impacted = [svc for svc in dependency_graph if svc in impacted]
        if target_service not in dependency_graph and target_service in impacted:
            ordered_impacted.append(target_service)

        fraction = round(len(ordered_impacted) / total_services, 3)
        return {
            "target_service": target_service,
            "affected_services": ordered_impacted,
            "blast_radius_fraction": fraction,
            "total_services": total_services,
        }
