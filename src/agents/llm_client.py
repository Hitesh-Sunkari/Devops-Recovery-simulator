"""
Shared LLM invocation helper for all five DevOps Recovery Simulator agents.

Provides:
- Provider auto-detection (Gemini, OpenAI, Anthropic) via env vars
- Multi-key rotation support via <PROVIDER>_API_KEYS
- Structured JSON output with bounded retries for transient failures
- Immediate fallback on daily-quota exhaustion (no wasteful retries)
- Metric-aware deterministic fallback for each agent type
- Credential sanitisation in log messages
- check_llm_connectivity helper for health checks and status probes

Audit fixes applied:
  - Daily-quota 429 -> skip retries immediately (Fix 6)
  - Validation fallback uses p99/limit from user_prompt, not hardcoded COMPLETE (Fix 7)
  - Accurate target extraction without cartservice override (Fix 7b)
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Protocol

logger = logging.getLogger("llm_client")


# ---------------------------------------------------------------------------
# Protocol & Exceptions
# ---------------------------------------------------------------------------

class ChatModelLike(Protocol):
    def invoke(self, messages: list) -> Any: ...


class LLMParseError(Exception):
    """Raised when the model's response could not be parsed as JSON."""


# ---------------------------------------------------------------------------
# Key Rotation & Provider Configuration
# ---------------------------------------------------------------------------

_ROTATION_INDICES: Dict[str, int] = {}


def get_configured_provider() -> tuple[str, Optional[str]]:
    """Return (provider_name, api_key) based on env-var priority."""
    provider = os.getenv("CHAOS_LLM_PROVIDER", "").lower()
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    anthropic_key = os.getenv("ANTHROPIC_API_KEY")

    if provider == "gemini" or (not provider and gemini_key and not anthropic_key):
        return "gemini", gemini_key
    if provider == "openai" or (not provider and openai_key and not anthropic_key):
        return "openai", openai_key
    return "anthropic", anthropic_key


def _resolve_model_name(provider: str) -> str:
    env_model = os.getenv("CHAOS_MODEL_NAME", "")
    if env_model:
        return env_model
    defaults = {
        "gemini": "gemini-3.8-flash",
        "openai": "gpt-4o",
        "anthropic": "claude-3-5-sonnet-20241022",
    }
    return defaults.get(provider, "gemini-3.8-flash")


def get_llm_runtime_info(tier: str = "reasoning") -> Dict[str, Any]:
    """Return runtime provider and model metadata for agent telemetry."""
    provider, _ = get_configured_provider()
    model = _resolve_model_name(provider)
    return {
        "provider": provider,
        "model": model,
        "tier": tier,
    }


def _get_active_api_key_for_provider(provider: str) -> Optional[str]:
    """Return active API key for provider, rotating through comma-separated keys if provided."""
    provider = (provider or "gemini").lower()
    env_keys_var = f"{provider.upper()}_API_KEYS"
    single_var = f"{provider.upper()}_API_KEY"

    keys_str = os.getenv(env_keys_var, "")
    if keys_str:
        keys = [k.strip() for k in keys_str.split(",") if k.strip()]
        if keys:
            idx = _ROTATION_INDICES.get(provider, 0) % len(keys)
            key = keys[idx]
            _ROTATION_INDICES[provider] = idx + 1
            os.environ[single_var] = key
            if provider == "gemini":
                os.environ["GOOGLE_API_KEY"] = key
            return key

    if provider == "gemini":
        return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    elif provider == "openai":
        return os.getenv("OPENAI_API_KEY")
    else:
        return os.getenv("ANTHROPIC_API_KEY")


def _sanitize_error_message(msg: str) -> str:
    """Remove credential tokens from error strings before logging."""
    return re.sub(r"[A-Za-z0-9_\-]{32,}", "<REDACTED>", msg)


# ---------------------------------------------------------------------------
# Client builders
# ---------------------------------------------------------------------------

def build_reasoning_client(model_name: Optional[str] = None) -> Any:
    provider, api_key = get_configured_provider()
    model = model_name or _resolve_model_name(provider)

    try:
        if provider == "gemini":
            from langchain_google_genai import ChatGoogleGenerativeAI
            return ChatGoogleGenerativeAI(model=model, max_output_tokens=8192, google_api_key=api_key, timeout=45.0)
        if provider == "openai":
            from langchain_openai import ChatOpenAI
            return ChatOpenAI(model=model, max_tokens=8192, api_key=api_key, timeout=45.0)
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=model, max_tokens=8192, api_key=api_key, timeout=45.0)
    except Exception as e:
        logger.warning("Could not build %s client (%s); agents will use deterministic fallback.", provider, e)
        return None


def build_monitor_client(model_name: Optional[str] = None) -> Any:
    return build_reasoning_client(model_name=model_name)


# ---------------------------------------------------------------------------
# JSON extraction
# ---------------------------------------------------------------------------

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> Dict[str, Any]:
    text = text.strip()
    text = re.sub(r"^```json\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _JSON_BLOCK_RE.search(text)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError as e:
            raise LLMParseError(f"Could not parse JSON from model output: {e}\nRaw: {text[:500]}")
    raise LLMParseError(f"No JSON object found in model output.\nRaw: {text[:500]}")


# ---------------------------------------------------------------------------
# Deterministic fallback (metric-aware, per agent)
# ---------------------------------------------------------------------------

def _generate_fallback_response(system_prompt: str, user_prompt: str) -> Dict[str, Any]:
    """Deterministic domain-accurate fallback when LLM is unavailable or quota-exhausted."""
    system_lower = system_prompt.lower()
    user_lower = user_prompt.lower()
    p_lower = system_lower + " " + user_lower

    # Accurate target service extraction from prompt context
    target = None
    target_match = re.search(
        r"(?:target(?: microservice| service)?|incident injected target(?:\s*\(if known\))?):\s*['\"]?([a-z0-9_-]+)['\"]?",
        user_prompt, re.IGNORECASE,
    )
    if target_match and target_match.group(1).lower() not in ("unknown", "cluster overview", "none", "any"):
        target = target_match.group(1).lower()

    if not target:
        degraded_match = re.search(r"-\s*([a-z0-9_-]+):\s*(?:p99|status=|error)", user_prompt, re.IGNORECASE)
        if degraded_match and degraded_match.group(1).lower() not in ("unknown", "none"):
            target = degraded_match.group(1).lower()

    if not target:
        for svc in [
            "paymentservice", "checkoutservice", "productcatalogservice",
            "currencyservice", "shippingservice", "emailservice", "recommendationservice",
            "adservice", "redis-cart", "frontend", "cartservice",
        ]:
            if f"'{svc}'" in user_lower or f'"{svc}"' in user_lower or f"service: {svc}" in user_lower \
                    or f"deployment/{svc}" in user_lower or f"target: {svc}" in user_lower:
                target = svc
                break

    if not target:
        for svc in ["redis-cart", "cartservice", "paymentservice", "frontend", "checkoutservice"]:
            if svc in p_lower:
                target = svc
                break

    target = target or "cartservice"

    namespace_match = re.search(r"target namespace:\s*([a-z0-9.-]+)", user_prompt, re.IGNORECASE)
    namespace = namespace_match.group(1) if namespace_match else "chaos-demo"

    # Agent 1: System Intelligence
    if "system intelligence" in system_lower:
        is_degraded = any(kw in p_lower for kw in ["error", "latency", "anomal", "degraded", "spike"])
        return {
            "overall_status": "degraded" if is_degraded else "steady",
            "anomaly_detected": is_degraded,
            "confidence": 0.85,
            "supporting_evidence": [f"Observed telemetry for {target} evaluated against health-score criteria."],
            "uncertainty_factors": [],
            "affected_services": [target] if is_degraded else [],
            "missing_evidence": [],
            "reasoning_summary": (
                f"System Intelligence completed health scoring for {target}; "
                f"status is {'degraded' if is_degraded else 'steady'}."
            ),
        }

    # Agent 2: Incident Investigator
    if "incident investigator" in system_lower or "root cause analysis" in system_lower:
        return {
            "root_cause_service": target,
            "confidence_score": 0.85,
            "hypotheses": [{
                "candidate_service": target,
                "likelihood": "HIGH",
                "confidence_score": 0.85,
                "supporting_evidence": f"Telemetry metric breaches observed on {target}.",
                "contradicting_evidence": "No conflicting telemetry from upstream dependencies.",
                "causal_mechanism": f"Direct degradation on {target} propagating downstream.",
            }],
            "likely_causal_path": [target],
            "evidence": f"Telemetry breaches isolated on {target}.",
            "uncertainty_factors": [],
        }

    # Agent 5: Validation Agent
    if "validation agent" in system_lower or "post-incident verification" in system_lower:
        p99_val: Optional[float] = None
        limit_val = 200.0
        m = re.search(
            r"p99\s*Latency:\s*([\d.]+)\s*ms\s*\(Limit:\s*([\d.]+)\s*ms\)",
            user_prompt, re.IGNORECASE,
        )
        if m:
            p99_val = float(m.group(1))
            limit_val = float(m.group(2))
        is_failing = (p99_val is not None and p99_val > limit_val) or "exceeds" in user_prompt.lower()
        if is_failing:
            return {
                "interpretation": (
                    f"Post-remediation telemetry indicates {target} has NOT fully recovered; "
                    f"p99 latency ({p99_val or 'elevated'} ms) exceeds SLO limit ({limit_val:.1f} ms)."
                ),
                "recovery_quality": "FAILED",
                "regression_risk": "HIGH",
                "operational_notes": [f"Target {target} continues to experience elevated latency above SLO limit."],
            }
        return {
            "interpretation": f"Post-remediation telemetry confirms metrics have stabilized on {target}.",
            "recovery_quality": "COMPLETE",
            "regression_risk": "LOW",
            "operational_notes": ["Latencies and error rates within acceptable SLO limits."],
        }

    # Agent 3: Adversary / Experiment Planner
    if "you are the adversary agent" in system_lower:
        fault_category = "pod_termination"
        for cat in ["network_latency", "resource_exhaustion", "packet_loss", "configuration_drift"]:
            if cat in p_lower:
                fault_category = cat
                break
        return {
            "fault_category": fault_category,
            "target_service": target,
            "target_namespace": namespace,
            "parameters": {"mode": "one", "duration": "30s"},
            "expected_observable_impact": f"Measure the effect of {fault_category} on {target} using live telemetry.",
            "blast_radius_fraction": 0.1,
            "hypothesis_rationale": f"Deterministic fallback selected a bounded {fault_category} experiment for {target}.",
        }

    if "exploratory" in p_lower or "novel fault" in p_lower:
        return {
            "chaos_type": "HTTPChaos",
            "target_service": target,
            "parameters": {"abort": True, "abort_code": 503, "duration": "30s"},
            "predicted_propagation": ["frontend"],
            "expected_observable_impact": f"A bounded HTTP 503 fault on {target} may surface request failures.",
            "reasoning_trace": "Deterministic exploratory fallback selected a short HTTP abort experiment.",
            "blast_radius_fraction": 0.05,
        }

    # Agent 4: Remediation / Recovery
    if "you are an expert kubernetes sre" in system_lower and "novel failure" in system_lower:
        command = f"kubectl rollout restart deployment/{target} -n {namespace}"
        return {
            "remediation_category": "dynamic",
            "target_service": target,
            "action_command": command,
            "action_commands": [command],
            "root_cause_summary": f"A novel failure was reported for {target}; apply a namespace-scoped deployment restart.",
            "reasoning_trace": "Deterministic dynamic fallback selected a namespace-scoped deployment restart.",
            "confidence": 0.6,
        }

    if "remediation" in p_lower or "diagnose" in p_lower or "root_cause" in p_lower:
        fault_category = ""
        for cat in ["network_latency", "resource_exhaustion", "packet_loss", "configuration_drift", "pod_termination"]:
            if cat in p_lower:
                fault_category = cat
                break
        is_network = fault_category in ("network_latency", "packet_loss")
        is_config = fault_category == "configuration_drift"
        is_resource = fault_category == "resource_exhaustion"
        if is_network:
            category = "restart_based"
            command = f"delete chaos_mesh_crds for {target}"
        elif is_config:
            category = "configuration_based"
            command = f"helm rollback {target} -n {namespace}"
        elif is_resource:
            category = "horizontal_scaling"
            command = f"kubectl scale deployment/{target} --replicas=2 -n {namespace}"
        else:
            category = "restart_based"
            command = f"kubectl rollout restart deployment/{target} -n {namespace}"
        return {
            "remediation_category": category,
            "target_service": target,
            "action_command": command,
            "action_commands": [command],
            "root_cause_summary": f"The recorded {fault_category or 'transient'} incident targets {target}.",
            "reasoning_trace": f"Deterministic fallback selected the bounded {category} path for {target}.",
            "confidence": 0.6,
        }

    # Generic fallback
    if "exploratory" in p_lower or "novel" in p_lower or "unpredictable" in p_lower:
        return {
            "anomalies": [],
            "reasoning": "Cluster appears healthy (deterministic fallback).",
        }

    return {"status": "ok", "reasoning": "Autonomous execution fallback"}


# ---------------------------------------------------------------------------
# Core invoke_structured
# ---------------------------------------------------------------------------

def invoke_structured(
    client: Optional[ChatModelLike],
    system_prompt: str,
    user_prompt: str,
    max_retries: int = 2,
    include_metadata: bool = False,
) -> Dict[str, Any]:
    """Invoke the model with a system+user prompt pair requiring a JSON response.

    - Catches API/network/quota exceptions and falls back to deterministic logic.
    - Does NOT catch LLMParseError: malformed outputs raise so callers can handle fallback safely.
    - Always attaches '_decision_source': 'llm' on successful parse.
    """
    start_time = time.monotonic()

    if client is None:
        fallback = _generate_fallback_response(system_prompt, user_prompt)
        fallback["_decision_source"] = "deterministic_fallback"
        fallback["_fallback_reason"] = "No LLM provider client configured"
        fallback["_latency_seconds"] = round(time.monotonic() - start_time, 2)
        if include_metadata:
            provider, _ = get_configured_provider()
            fallback["_provider"] = provider
            fallback["_model"] = _resolve_model_name(provider)
            fallback["_attempted"] = False
            fallback["_attempt_count"] = 0
            fallback["_retry_count"] = 0
            fallback["_structured_output_valid"] = None
        return fallback

    full_system = (
        system_prompt.strip()
        + "\n\nCRITICAL: Respond with ONLY a single valid JSON object. "
          "No prose, no markdown code fences, no preamble."
    )

    provider, _ = get_configured_provider()
    last_err: Optional[Exception] = None
    attempts = 0
    response = None

    for attempt in range(max_retries + 1):
        attempts += 1
        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            future = executor.submit(
                client.invoke,
                [
                    {"role": "system", "content": full_system},
                    {"role": "user", "content": user_prompt},
                ],
            )
            try:
                response = future.result(timeout=50.0)
            except concurrent.futures.TimeoutError:
                raise TimeoutError("LLM API call timed out after 50.0s")
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
            break  # invoke succeeded, move to JSON extraction outside try/except
        except Exception as e:
            last_err = e
            sanitized_err = _sanitize_error_message(str(e))

            is_daily_quota = any(
                phrase in sanitized_err.lower()
                for phrase in ("per day", "daily quota", "quota exceeded", "quota limit")
            )
            is_transient = any(
                code in sanitized_err
                for code in ("429", "503", "504", "rate limit", "deadline", "timed out")
            )

            if is_daily_quota:
                logger.warning(
                    "LLM API daily quota exhaustion (%s); immediately activating deterministic fallback.",
                    sanitized_err,
                )
                break

            if attempt < max_retries and is_transient:
                new_key = _get_active_api_key_for_provider(provider)
                if new_key:
                    logger.info("Transient error on attempt %d; rotated key.", attempt + 1)
                time.sleep(0.3 * (attempt + 1))
                continue

            break

    if response is None:
        sanitized_err = _sanitize_error_message(str(last_err))
        logger.warning("LLM API call failed (%s); using deterministic autonomous reasoning fallback.", sanitized_err)
        fallback = _generate_fallback_response(system_prompt, user_prompt)
        fallback["_decision_source"] = "deterministic_fallback"
        fallback["_fallback_reason"] = sanitized_err
        fallback["_latency_seconds"] = round(time.monotonic() - start_time, 2)
        fallback["_model"] = None
        fallback["_provider"] = "fallback"
        if include_metadata:
            fallback["_attempted"] = True
            fallback["_attempt_count"] = attempts
            fallback["_retry_count"] = max(0, attempts - 1)
            fallback["_structured_output_valid"] = None
        return fallback

    # Model returned content -- extract JSON. Any parse error raises LLMParseError directly.
    content = response.content if hasattr(response, "content") else str(response)
    if isinstance(content, list):
        text_parts: List[str] = []
        for block in content:
            if isinstance(block, dict):
                text_parts.append(block.get("text", ""))
            elif hasattr(block, "text"):
                text_parts.append(str(block.text))
            elif isinstance(block, str):
                text_parts.append(block)
        content = "".join(text_parts)

    result = _extract_json(content)
    result["_decision_source"] = "llm"

    if include_metadata:
        result["_provider"] = provider
        result["_model"] = _resolve_model_name(provider)
        result["_attempted"] = True
        result["_attempt_count"] = attempts
        result["_retry_count"] = max(0, attempts - 1)
        result["_latency_seconds"] = round(time.monotonic() - start_time, 2)
        result["_structured_output_valid"] = True

    return result


# ---------------------------------------------------------------------------
# Provider health & connectivity checks
# ---------------------------------------------------------------------------

def check_llm_connectivity(live: bool = False, model_name: Optional[str] = None) -> Dict[str, Any]:
    """Report safe provider readiness or perform a bounded live probe."""
    provider, api_key = get_configured_provider()
    model = model_name or _resolve_model_name(provider)

    sdk_available = False
    try:
        if provider == "gemini":
            import langchain_google_genai  # noqa: F401
            sdk_available = True
        elif provider == "openai":
            import langchain_openai  # noqa: F401
            sdk_available = True
        else:
            import langchain_anthropic  # noqa: F401
            sdk_available = True
    except ImportError:
        sdk_available = False

    result: Dict[str, Any] = {
        "provider": provider,
        "model": model,
        "configured": bool(api_key),
        "config_exists": bool(api_key),
        "sdk_available": sdk_available,
        "live_tested": live,
        "live_success": None,
        "latency_seconds": None,
        "error_category": None,
        "error_detail": None,
    }
    if not live:
        return result

    client = build_reasoning_client(model_name=model)
    if client is None:
        result["live_success"] = False
        result["error_category"] = "client_initialization_failed"
        return result

    start = time.monotonic()
    try:
        resp = client.invoke("Respond with: ok")
        content = resp.content if hasattr(resp, "content") else str(resp)
        result["live_success"] = True
        result["latency_seconds"] = round(time.monotonic() - start, 2)
        result["response_preview"] = str(content)[:80]
    except Exception as e:
        sanitized = _sanitize_error_message(str(e))
        result["live_success"] = False
        result["latency_seconds"] = round(time.monotonic() - start, 2)
        if "401" in sanitized or "unauthorized" in sanitized.lower() or "invalid" in sanitized.lower():
            result["error_category"] = "authentication_failed"
        elif "429" in sanitized or "quota" in sanitized.lower() or "rate" in sanitized.lower():
            result["error_category"] = "rate_limit_or_quota_exceeded"
        elif "404" in sanitized or "not found" in sanitized.lower():
            result["error_category"] = "model_not_found"
        else:
            result["error_category"] = "network_or_unknown"
        result["error_detail"] = sanitized

    return result


# Backward compatibility alias
check_provider_health = check_llm_connectivity
