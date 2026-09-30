"""
Remediation Agent (paper Section IV.B / V.C).

Three-stage pipeline:
  1. Collect symptoms  -- metric anomalies + log entries within a lookback window.
  2. Hypothesize root cause -- Chain-of-Thought reasoning over the symptoms.
  3. Propose + rank remedies -- pick the top-ranked action, validate it
     (dry-run + pattern check), then execute.
"""
from __future__ import annotations
import uuid
from typing import Any, Dict, List, Optional

from src.agents.llm_client import ChatModelLike, invoke_structured, LLMParseError
from src.safety.guardrails import (
    enforce_remediation_whitelist, SafetyViolation, WHITELISTED_REMEDIATIONS, ManifestValidator,
)
from src.state.schemas import (
    DiagnosticRequest, HealingConfirmation, RemediationCategory, MetricsSnapshot,
)
from src.tools import kubernetes_tools

SYSTEM_PROMPT = """You are the Remediation Agent in an autonomous chaos-engineering system.
Given symptoms (anomalous metrics + affected services), diagnose the most likely root
cause and propose a fix.

Rules:
- You may ONLY choose a remediation_category from this exact set: {allowed_categories}
- Reason step-by-step (chain-of-thought) about the root cause BEFORE proposing the fix.
- Prefer the least invasive remediation that plausibly addresses the root cause:
  restart_based for transient/crash-type symptoms, configuration_based for drifted
  or bad config, horizontal_scaling for load/saturation symptoms.
- Never propose deleting a namespace or dropping data.

Respond as JSON with exactly these keys:
{{
  "remediation_category": "<one of the allowed categories>",
  "target_service": "<service name>",
  "action_command": "<the literal action to take, e.g. 'kubectl delete pod ...' or a scale target>",
  "root_cause_summary": "<one sentence>",
  "reasoning_trace": "<2-4 sentences of chain-of-thought>",
  "confidence": <float between 0.0 and 1.0>
}}
"""


class RemediationAgent:
    def __init__(self, client: ChatModelLike):
        self.client = client
        self._validator = ManifestValidator()

    def diagnose_and_propose(self, diagnostic_request: DiagnosticRequest) -> Dict[str, Any]:
        user_prompt = (
            f"Anomalous metrics: {diagnostic_request.anomalous_metrics}\n"
            f"Affected services: {diagnostic_request.affected_services}\n"
            f"Severity: {diagnostic_request.severity.value}\n"
            f"Lookback window: {diagnostic_request.lookback_window_minutes} minutes\n"
            "Diagnose the root cause and propose a remedy."
        )
        system_prompt = SYSTEM_PROMPT.format(allowed_categories=sorted(WHITELISTED_REMEDIATIONS))
        try:
            result = invoke_structured(self.client, system_prompt, user_prompt)
            remediation_category = RemediationCategory(result["remediation_category"])
            enforce_remediation_whitelist(remediation_category.value)
            result["remediation_category"] = remediation_category
            return result
        except (LLMParseError, KeyError, ValueError, SafetyViolation) as e:
            return self._fallback_remedy(diagnostic_request, reason=str(e))

    def _fallback_remedy(self, diagnostic_request: DiagnosticRequest, reason: str) -> Dict[str, Any]:
        """Safe default: restart-based recovery is the least destructive and
        matches Kubernetes' own built-in liveness-probe recovery semantics."""
        target = diagnostic_request.affected_services[0] if diagnostic_request.affected_services else "unknown"
        return {
            "remediation_category": RemediationCategory.RESTART_BASED,
            "target_service": target,
            "action_command": f"kubectl delete pod -l app={target}",
            "root_cause_summary": "unknown (fallback path -- LLM output rejected)",
            "reasoning_trace": f"Fallback triggered: {reason}",
            "confidence": 0.3,
        }

    def execute(
        self,
        core_v1,
        apps_v1,
        diagnostic_request: DiagnosticRequest,
        proposal: Dict[str, Any],
        namespace: str,
    ) -> HealingConfirmation:
        category: RemediationCategory = proposal["remediation_category"]
        target_service = proposal["target_service"]
        command = proposal.get("action_command", "")

        cmd_ok, cmd_reason = self._validator.validate_command(command)
        if not cmd_ok:
            return HealingConfirmation(
                message_id=f"heal-{uuid.uuid4().hex[:8]}",
                related_diagnostic_request_id=diagnostic_request.message_id,
                remediation_category=category,
                action_taken="BLOCKED",
                dry_run_validated=False,
                success=False,
                root_cause_summary=proposal.get("root_cause_summary", ""),
                reasoning_trace=proposal.get("reasoning_trace", ""),
                secondary_effects_observed=[f"validation_blocked: {cmd_reason}"],
            )

        success = False
        secondary_effects: List[str] = []

        if category == RemediationCategory.RESTART_BASED:
            pods = kubernetes_tools.list_pods(core_v1, namespace=namespace, label_selector=f"app={target_service}")
            for pod in pods:
                kubernetes_tools.delete_pod(core_v1, pod["name"], namespace=namespace)
            success = True
        elif category == RemediationCategory.HORIZONTAL_SCALING:
            current = kubernetes_tools.get_deployment_replicas(apps_v1, target_service, namespace=namespace) or 1
            success = kubernetes_tools.scale_deployment(apps_v1, target_service, current + 1, namespace=namespace)
        elif category == RemediationCategory.CONFIGURATION_BASED:
            ok, _ = kubernetes_tools.rollback_helm_release(target_service, namespace=namespace)
            success = ok
        elif category == RemediationCategory.DYNAMIC:
            # LLM-generated open-ended remediation for novel/unpredictable failures
            success, secondary_effects = self._execute_dynamic_commands(
                proposal, namespace
            )

        return HealingConfirmation(
            message_id=f"heal-{uuid.uuid4().hex[:8]}",
            related_diagnostic_request_id=diagnostic_request.message_id,
            remediation_category=category,
            action_taken=command,
            dry_run_validated=True,
            success=success,
            root_cause_summary=proposal.get("root_cause_summary", ""),
            reasoning_trace=proposal.get("reasoning_trace", ""),
            secondary_effects_observed=secondary_effects,
        )

    # ------------------------------------------------------------------ #
    # Dynamic remediation for novel/unpredictable failures
    # ------------------------------------------------------------------ #

    def diagnose_novel_anomaly(
        self,
        diagnostic_request: DiagnosticRequest,
        anomaly_description: str = "",
    ) -> Dict[str, Any]:
        """Diagnose and propose a fix for a NOVEL anomaly that doesn't match
        standard fault categories. The LLM has full freedom to propose any
        safe kubectl/helm command as the fix.

        This is the key method that enables fixing unpredictable failures:
        instead of being constrained to 3 remediation categories, the LLM
        generates the exact commands needed for the specific novel failure.
        """
        dynamic_prompt = (
            "You are an expert Kubernetes SRE. A NOVEL failure has been detected "
            "that doesn't match standard fault categories. Given the anomaly report "
            "and current metrics, propose a remediation.\n\n"
            "You may use ANY of these safe Kubernetes operations:\n"
            "- kubectl rollout restart deployment/<name> -n <namespace>\n"
            "- kubectl scale deployment/<name> --replicas=<N> -n <namespace>\n"
            "- kubectl set env deployment/<name> <KEY>=<VALUE> -n <namespace>\n"
            "- kubectl patch deployment/<name> -p '<json_patch>' -n <namespace>\n"
            "- kubectl delete pod -l app=<service> -n <namespace>\n"
            "- kubectl rollout undo deployment/<name> -n <namespace>\n"
            "- helm rollback <release> -n <namespace>\n\n"
            "FORBIDDEN (will be blocked by safety validator):\n"
            "- kubectl delete namespace\n"
            "- rm -rf, DROP DATABASE\n"
            "- Any --all-namespaces + delete\n"
            "- Any command without explicit namespace\n\n"
            "Respond as JSON with:\n"
            "{\n"
            '  "remediation_category": "dynamic",\n'
            '  "target_service": "<service name>",\n'
            '  "action_commands": ["<cmd1>", "<cmd2>"],\n'
            '  "action_command": "<primary command summary>",\n'
            '  "root_cause_summary": "<one sentence>",\n'
            '  "reasoning_trace": "<2-4 sentences of chain-of-thought>",\n'
            '  "confidence": <float 0.0-1.0>\n'
            "}"
        )

        user_prompt = (
            f"Anomalous metrics: {diagnostic_request.anomalous_metrics}\n"
            f"Affected services: {diagnostic_request.affected_services}\n"
            f"Severity: {diagnostic_request.severity.value}\n"
            f"Lookback window: {diagnostic_request.lookback_window_minutes} minutes\n"
        )
        if anomaly_description:
            user_prompt += f"Anomaly description: {anomaly_description}\n"
        user_prompt += "Diagnose the root cause and propose a dynamic remedy."

        try:
            result = invoke_structured(self.client, dynamic_prompt, user_prompt)
            result["remediation_category"] = RemediationCategory.DYNAMIC
            return result
        except (LLMParseError, KeyError, ValueError) as e:
            return self._fallback_dynamic_remedy(diagnostic_request, reason=str(e))

    def _fallback_dynamic_remedy(
        self, diagnostic_request: DiagnosticRequest, reason: str
    ) -> Dict[str, Any]:
        """Safe fallback for dynamic remediation: pod restart."""
        target = (
            diagnostic_request.affected_services[0]
            if diagnostic_request.affected_services
            else "unknown"
        )
        return {
            "remediation_category": RemediationCategory.DYNAMIC,
            "target_service": target,
            "action_command": f"kubectl rollout restart deployment/{target} -n chaos-demo",
            "action_commands": [f"kubectl rollout restart deployment/{target} -n chaos-demo"],
            "root_cause_summary": "unknown (dynamic fallback -- LLM output rejected)",
            "reasoning_trace": f"Dynamic fallback triggered: {reason}",
            "confidence": 0.3,
        }

    def _execute_dynamic_commands(
        self,
        proposal: Dict[str, Any],
        namespace: str,
    ) -> tuple[bool, List[str]]:
        """Execute LLM-generated kubectl/helm commands after safety validation.

        Each command is validated through DynamicCommandValidator before
        subprocess execution. Returns (overall_success, secondary_effects).
        """
        import subprocess
        import logging
        from src.safety.guardrails import DynamicCommandValidator

        logger = logging.getLogger(__name__)
        validator = DynamicCommandValidator()

        commands = proposal.get("action_commands", [])
        if not commands:
            # Fall back to single action_command
            single = proposal.get("action_command", "")
            commands = [single] if single else []

        if not commands:
            return False, ["no_commands_proposed"]

        all_success = True
        effects: List[str] = []

        for cmd in commands:
            # Validate each command through safety guardrails
            is_safe, reason = validator.validate(cmd, namespace)
            if not is_safe:
                effects.append(f"BLOCKED: {cmd[:80]} — {reason}")
                logger.warning("Dynamic command blocked: %s — %s", cmd[:80], reason)
                all_success = False
                continue

            # Execute the validated command
            try:
                result = subprocess.run(
                    cmd, shell=True, capture_output=True, text=True,
                    timeout=60,
                )
                if result.returncode == 0:
                    effects.append(f"OK: {cmd[:80]}")
                    logger.info("Dynamic command succeeded: %s", cmd[:80])
                else:
                    effects.append(f"FAILED(rc={result.returncode}): {cmd[:80]} — {result.stderr[:200]}")
                    logger.warning("Dynamic command failed: %s — %s", cmd[:80], result.stderr[:200])
                    all_success = False
            except subprocess.TimeoutExpired:
                effects.append(f"TIMEOUT: {cmd[:80]}")
                logger.warning("Dynamic command timed out: %s", cmd[:80])
                all_success = False
            except Exception as e:
                effects.append(f"ERROR: {cmd[:80]} — {e}")
                logger.error("Dynamic command error: %s — %s", cmd[:80], e)
                all_success = False

        return all_success, effects

