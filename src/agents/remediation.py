"""
Remediation Agent (paper Section IV.B / V.C).

Current recovery path:
  1. Build a diagnostic request from observed metrics, affected services, and fault context.
  2. Ask the configured model for a structured remedy; use a deterministic fallback on failure.
  3. Check the category and proposed command against local rules, then call a typed Kubernetes
     helper or the constrained dynamic-command path. The standard path does not issue a server-side
     manifest dry-run; `kubernetes_tools.dry_run_apply` is a separate helper.
"""
from __future__ import annotations
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.agents.llm_client import ChatModelLike, invoke_structured, LLMParseError
from src.safety.guardrails import (
    enforce_remediation_whitelist, SafetyViolation, WHITELISTED_REMEDIATIONS, ManifestValidator,
)
from src.state.schemas import (
    DiagnosticRequest, HealingConfirmation, RemediationCategory, MetricsSnapshot,
)
from src.tools import kubernetes_tools

logger = logging.getLogger(__name__)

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
    def __init__(self, client: Optional[ChatModelLike] = None):
        self.client = client
        self._validator = ManifestValidator()


    def diagnose_and_propose(self, diagnostic_request: DiagnosticRequest) -> Dict[str, Any]:
        context = diagnostic_request.investigation_context or {}
        user_prompt = (
            f"Anomalous metrics: {diagnostic_request.anomalous_metrics}\n"
            f"Affected services: {diagnostic_request.affected_services}\n"
            f"Fault category: {context.get('fault_category', 'unknown')}\n"
            f"Target namespace: {context.get('namespace', 'chaos-demo')}\n"
            f"Incident context: {context}\n"
            f"Severity: {diagnostic_request.severity.value}\n"
            f"Lookback window: {diagnostic_request.lookback_window_minutes} minutes\n"
            "Diagnose the root cause and propose a remedy."
        )
        system_prompt = SYSTEM_PROMPT.format(allowed_categories=sorted(WHITELISTED_REMEDIATIONS))
        try:
            result = invoke_structured(self.client, system_prompt, user_prompt, include_metadata=True)
            remediation_category = RemediationCategory(result["remediation_category"])
            enforce_remediation_whitelist(remediation_category.value)
            result["remediation_category"] = remediation_category
            return result
        except (LLMParseError, KeyError, ValueError, SafetyViolation) as e:
            return self._fallback_remedy(diagnostic_request, reason=str(e))

    def _fallback_remedy(self, diagnostic_request: DiagnosticRequest, reason: str) -> Dict[str, Any]:
        """Safe default: policy-grounded fallback recovery with attempt-aware diversification."""
        target = diagnostic_request.affected_services[0] if diagnostic_request.affected_services else "unknown"
        context = diagnostic_request.investigation_context or {}
        namespace = str(context.get("namespace", "chaos-demo"))
        fault_category = str(context.get("fault_category", ""))
        attempt = context.get("recovery_attempt", 1)
        prev_action = str(context.get("previous_action", ""))

        category = (
            RemediationCategory.CONFIGURATION_BASED
            if fault_category == "configuration_drift"
            else RemediationCategory.HORIZONTAL_SCALING
            if fault_category == "resource_exhaustion"
            else RemediationCategory.RESTART_BASED
        )

        # Network/packet-loss faults are caused by Chaos Mesh CRDs — removing the CRD
        # is always the correct fix (restarting pods does not remove the CRD).
        # Audit Fix 5: unconditionally select CRD cleanup for network_latency and packet_loss,
        # regardless of attempt count or prior action.
        if fault_category in ("network_latency", "packet_loss"):
            command = f"delete chaos_mesh_crds for {target}"
        elif category == RemediationCategory.CONFIGURATION_BASED:
            command = f"helm rollback {target} -n {namespace}"
        elif category == RemediationCategory.HORIZONTAL_SCALING:
            replicas = 3 if attempt > 1 else 2
            command = f"kubectl scale deployment/{target} --replicas={replicas} -n {namespace}"
        else:
            command = f"kubectl rollout restart deployment/{target} -n {namespace}"

        return {
            "remediation_category": category,
            "target_service": target,
            "action_command": command,
            "root_cause_summary": f"Recovering {target} under {fault_category or 'unspecified fault'} (attempt {attempt})",
            "reasoning_trace": f"Fallback triggered: {reason}",
            "_decision_source": "deterministic_fallback",
            "_fallback_reason": reason[:500],
            "confidence": 0.4 if attempt > 1 else 0.5,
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

        # Centralized target identity verification before mutation
        allowed_targets = set(diagnostic_request.affected_services)
        if diagnostic_request.investigation_context and diagnostic_request.investigation_context.get("target_service"):
            allowed_targets.add(diagnostic_request.investigation_context["target_service"])
        if target_service not in allowed_targets and allowed_targets and "unknown" not in allowed_targets:
            logger.warning(
                "Remediation target '%s' rejected: does not match authorized target set %s",
                target_service, allowed_targets
            )
            return HealingConfirmation(
                message_id=f"heal-blocked-{uuid.uuid4().hex[:8]}",
                related_diagnostic_request_id=diagnostic_request.message_id,
                remediation_category=category,
                action_taken="BLOCKED: target identity mismatch",
                dry_run_validated=False,
                success=False,
                root_cause_summary=proposal.get("root_cause_summary", ""),
                reasoning_trace=f"Target service '{target_service}' is not in authorized target set: {allowed_targets}",
                secondary_effects_observed=["centralized_target_verification_failed"],
            )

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
        secondary_effects: List[str] = [f"action_initiated: {category.value} for {target_service}"]
        action_taken = command

        if category == RemediationCategory.RESTART_BASED:
            if apps_v1 is not None:
                try:
                    patch_body = {
                        "spec": {
                            "template": {
                                "metadata": {
                                    "annotations": {
                                        "kubectl.kubernetes.io/restartedAt": datetime.now(timezone.utc).isoformat()
                                    }
                                }
                            }
                        }
                    }
                    apps_v1.patch_namespaced_deployment(name=target_service, namespace=namespace, body=patch_body)
                    secondary_effects.append(f"Patched deployment {target_service} with rolling restart annotation.")
                except Exception as exc:
                    logger.debug("Deployment restart annotation patch: %s", exc)
            success, readiness_result = kubernetes_tools.recover_deployment_readiness(
                core_v1, apps_v1, target_service, namespace=namespace
            )
            secondary_effects.append(readiness_result)
            action_taken = f"kubectl rollout restart deployment/{target_service} -n {namespace}: {readiness_result}"
        elif category == RemediationCategory.HORIZONTAL_SCALING:
            current = kubernetes_tools.get_deployment_replicas(apps_v1, target_service, namespace=namespace) or 1
            success = kubernetes_tools.scale_deployment(apps_v1, target_service, current + 1, namespace=namespace)
            if success:
                secondary_effects.append(f"Scaled deployment {target_service} from {current} to {current + 1} replicas.")
                action_taken = f"kubectl scale deployment/{target_service} --replicas={current + 1} -n {namespace}"
            else:
                secondary_effects.append(f"Failed to scale deployment {target_service}.")
        elif category == RemediationCategory.CONFIGURATION_BASED:
            if apps_v1 is not None:
                ok, msg = kubernetes_tools.revert_configuration_drift(apps_v1, target_service, namespace=namespace)
                success = ok
                secondary_effects.append(msg)
                action_taken = msg
            else:
                ok, msg = kubernetes_tools.rollback_helm_release(target_service, namespace=namespace)
                success = ok
                secondary_effects.append(msg)
                action_taken = msg
        elif category == RemediationCategory.DYNAMIC:
            # LLM-generated open-ended remediation for novel/unpredictable failures
            success, dyn_effects = self._execute_dynamic_commands(
                proposal, namespace
            )
            secondary_effects.extend(dyn_effects)

        status_tag = "action_completed" if success else "action_failed"
        secondary_effects.append(f"{status_tag}: outcome verification deferred to Validation Agent")

        return HealingConfirmation(
            message_id=f"heal-{uuid.uuid4().hex[:8]}",
            related_diagnostic_request_id=diagnostic_request.message_id,
            remediation_category=category,
            action_taken=action_taken,
            dry_run_validated=False,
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
            result = invoke_structured(self.client, dynamic_prompt, user_prompt, include_metadata=True)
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
        namespace = str((diagnostic_request.investigation_context or {}).get("namespace", "chaos-demo"))
        return {
            "remediation_category": RemediationCategory.DYNAMIC,
            "target_service": target,
            "action_command": f"kubectl rollout restart deployment/{target} -n {namespace}",
            "action_commands": [f"kubectl rollout restart deployment/{target} -n {namespace}"],
            "root_cause_summary": "unknown (dynamic fallback -- LLM output rejected)",
            "reasoning_trace": f"Dynamic fallback triggered: {reason}",
            "_decision_source": "deterministic_fallback",
            "_fallback_reason": reason[:500],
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
        import shlex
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
                    shlex.split(cmd), shell=False, capture_output=True, text=True,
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

