"""
Recovery Agent (Methodology Agent 4)
Role: Model-Assisted Remediation & Policy-Guided Kubernetes Execution
Responsibility:
  - Uses diagnostic metrics and fault context to request a remediation proposal
  - Grounds remediation strategies in RAG knowledge base and Code Intelligence AST
  - Checks the proposed category and command against local safety rules
  - Applies supported actions through Kubernetes API helpers or the constrained dynamic-command path
  - Relies on post-remediation telemetry to verify the outcome
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from src.agents.remediation import RemediationAgent
from src.rag.knowledge_store import KnowledgeStore
from src.state.schemas import DiagnosticRequest, FaultCategory, HealingConfirmation, RemediationCategory

logger = logging.getLogger("agents.recovery")


class RecoveryAgent(RemediationAgent):
    """Recovery Agent requests a model proposal, applies local policy checks,
    grounds recommendations in RAG and Code Intelligence, executes a supported
    recovery action, and leaves outcome verification to the Validation Agent."""

    def __init__(
        self,
        client: Optional[Any] = None,
        knowledge_store: Optional[KnowledgeStore] = None,
        code_intelligence: Optional[Any] = None,
        *args: Any,
        **kwargs: Any,
    ):
        super().__init__(client=client, *args, **kwargs)
        self.knowledge_store = knowledge_store
        self.code_intelligence = code_intelligence

    def generate_and_rank_strategies(
        self,
        fault_category: str = "pod_termination",
        target_service: str = "frontend",
        context: Optional[Dict[str, Any]] = None,
        observed_symptoms: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> List[Dict[str, Any]]:
        """
        Generate candidate remediation strategies grounded in RAG runbooks,
        verified historical incident memory, and Code Intelligence AST manifests.
        """

        context = context or {}
        repo_url = context.get("repo_url")
        candidates: List[Dict[str, Any]] = []

        # 1. Query RAG Knowledge Store for grounded runbooks and verified exemplars
        rag_results = []
        if self.knowledge_store is not None:
            try:
                rag_results = self.knowledge_store.search(
                    target_service=target_service,
                    fault_category=fault_category,
                    repo_url=repo_url,
                    limit=3,
                )
            except Exception as exc:
                logger.warning("RAG retrieval failed during strategy generation: %s", exc)

        for res in rag_results:
            is_incident = res.document.category.value == "incident_history"
            is_sim = res.document.metadata.get("is_simulated", not res.document.verified)
            exec_mode = "simulated" if is_sim else "live"
            val_status = "VERIFIED_LIVE" if res.document.verified else ("SIMULATED_EXEMPLAR" if is_sim else "CURATED_POLICY")
            # Verified live incidents and curated runbooks rank highest (>=0.90).
            # Discount simulated exemplars so they serve as contextual hints rather than live proof (<=0.75).
            confidence = 0.98 if (is_incident and res.document.verified) else (0.70 if is_sim else 0.92)
            pred_ttr = res.document.empirical_ttr_seconds or (15.0 if is_incident else 25.0)
            citation_item = {
                "doc_id": res.document.doc_id,
                "source_id": res.document.doc_id,
                "title": res.document.title,
                "category": res.document.category.value,
                "execution_mode": exec_mode,
                "validation_status": val_status,
                "is_simulated": is_sim,
                "verified": res.document.verified,
                "contextual_only": is_sim,
                "relevance_score": res.score,
                "evidence_snippet": res.evidence_snippet,
            }
            candidates.append({
                "strategy_id": f"rag_{res.document.doc_id}",
                "action": res.document.recommended_remediation or f"Apply verified runbook for {target_service}",
                "confidence": confidence,
                "risk": "LOW" if is_incident else "MINIMAL",
                "predicted_ttr_s": pred_ttr,
                "source": "RAG_KNOWLEDGE_STORE",
                "is_simulated": is_sim,
                "citation": citation_item,
                "citations": [citation_item],
            })


        # 2. Code Intelligence AST Grounding for Configuration Drift
        if "drift" in fault_category or "config" in fault_category:
            ci_evidence = None
            if self.code_intelligence is not None:
                try:
                    symbols = self.code_intelligence.search_symbols(f"{target_service} port", limit=2)
                    if symbols:
                        ci_evidence = f"AST symbol match: {symbols[0].name} in {symbols[0].file_path}:{symbols[0].line}"
                except Exception as exc:
                    logger.warning("Code Intelligence lookup failed for %s: %s", target_service, exc)
            if ci_evidence:
                ci_citation = {"evidence": ci_evidence, "method": "ast_symbol_search"}
                candidates.append({
                    "strategy_id": "code_intel_ast_revert",
                    "action": f"inspect the evidenced configuration for {target_service} before restoring its baseline",
                    "confidence": 0.70,
                    "risk": "LOW",
                    "predicted_ttr_s": None,
                    "source": "CODE_INTELLIGENCE_AST",
                    "citation": ci_citation,
                    "citations": [ci_citation],
                })

        # 3. Standard Typed Policy Fallbacks
        standard_policies = [
            {
                "strategy_id": "targeted_rollout_restart",
                "action": f"kubectl rollout restart deployment/{target_service}",
                "confidence": 0.85 if "pod" in fault_category else 0.75,
                "risk": "LOW",
                "predicted_ttr_s": 25.0,
                "source": "STANDARD_POLICY",
                "citation": {"policy": "least_destructive_rolling_restart", "doc_id": "policy-rolling-restart"},
                "citations": [{"policy": "least_destructive_rolling_restart", "doc_id": "policy-rolling-restart"}],
            },
            {
                "strategy_id": "crd_cleanup",
                "action": f"delete chaos_mesh_crds for {target_service}",
                "confidence": 0.85 if ("latency" in fault_category or "packet" in fault_category) else 0.70,
                "risk": "MINIMAL",
                "predicted_ttr_s": 15.0,
                "source": "STANDARD_POLICY",
                "citation": {"policy": "immediate_chaos_injection_removal", "doc_id": "policy-chaos-removal"},
                "citations": [{"policy": "immediate_chaos_injection_removal", "doc_id": "policy-chaos-removal"}],
            },
            {
                "strategy_id": "horizontal_scale",
                "action": f"kubectl scale deployment/{target_service} --replicas=+1",
                "confidence": 0.80 if "resource" in fault_category else 0.65,
                "risk": "LOW",
                "predicted_ttr_s": 30.0,
                "source": "STANDARD_POLICY",
                "citation": {"policy": "horizontal_load_distribution", "doc_id": "policy-horizontal-scale"},
                "citations": [{"policy": "horizontal_load_distribution", "doc_id": "policy-horizontal-scale"}],
            },
        ]
        candidates.extend(standard_policies)

        # Sort by confidence descending
        return sorted(candidates, key=lambda x: x["confidence"], reverse=True)

    def diagnose_and_propose(self, diagnostic_request: DiagnosticRequest) -> Dict[str, Any]:
        """Ground diagnosis and proposal in RAG runbooks and ranked strategies."""
        context = diagnostic_request.investigation_context or {}
        target = diagnostic_request.affected_services[0] if diagnostic_request.affected_services else context.get("target_service", "unknown")
        fault_cat = str(context.get("fault_category", ""))
        attempt = context.get("recovery_attempt", 1)
        prev_action = context.get("previous_action", "")

        ranked = self.generate_and_rank_strategies(fault_cat, target, context=context)
        # On retry attempts, prefer diversifying beyond an action that already failed validation
        top_strategy = None
        if attempt > 1 and len(ranked) > 1 and prev_action:
            non_repeat = [s for s in ranked if s.get("action") != prev_action]
            top_strategy = non_repeat[0] if non_repeat else ranked[0]
        else:
            top_strategy = ranked[0] if ranked else None

        # Inject RAG context into diagnostic context for prompt
        if top_strategy and top_strategy.get("source") in ("RAG_KNOWLEDGE_STORE", "CODE_INTELLIGENCE_AST"):
            context["rag_grounded_recommendation"] = top_strategy["action"]
            context["rag_confidence"] = top_strategy["confidence"]
            context["rag_citation"] = top_strategy.get("citation", {})
            diagnostic_request.investigation_context = context

        proposal = super().diagnose_and_propose(diagnostic_request)

        # If LLM fallback occurred, ground the fallback action command in top_strategy
        if proposal.get("_decision_source") == "deterministic_fallback" and top_strategy:
            if "latency" in fault_cat or "packet" in fault_cat:
                if top_strategy.get("strategy_id") == "crd_cleanup":
                    proposal["remediation_category"] = RemediationCategory.RESTART_BASED
                    proposal["action_command"] = top_strategy["action"]
                    proposal["reasoning_trace"] = f"Network degradation fallback: removing chaos CRDs for {target} to clear network delay."

        # Attach top grounded strategies and RAG citations to proposal
        proposal["ranked_strategies"] = ranked[:3]
        if top_strategy:
            proposal["rag_grounded"] = top_strategy.get("source") != "STANDARD_POLICY"
            proposal["top_strategy_citation"] = top_strategy.get("citation")

        return proposal
