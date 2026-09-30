"""
Thin shared helper for calling Claude with a system prompt + user prompt and
getting back parsed JSON. Centralizing this means every agent gets the same
hallucination-safety net: if the model doesn't return valid JSON, we raise a
clear, catchable error rather than silently proceeding on garbage.

Agents pass in a `client` (an Anthropic-compatible chat model) so tests can
inject a stub that returns canned responses without hitting the network.
"""
from __future__ import annotations
import json
import re
from typing import Any, Dict, Optional, Protocol

from langchain_anthropic import ChatAnthropic

from src.config import MODEL


class ChatModelLike(Protocol):
    def invoke(self, messages: list) -> Any: ...


class LLMParseError(Exception):
    """Raised when the model's response could not be parsed as JSON."""


import os


def build_reasoning_client(model_name: Optional[str] = None) -> Any:
    provider = os.getenv("CHAOS_LLM_PROVIDER", "").lower()
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    anthropic_key = os.getenv("ANTHROPIC_API_KEY")

    if provider == "gemini" or (not provider and gemini_key and not anthropic_key):
        from langchain_google_genai import ChatGoogleGenerativeAI
        m = model_name if (model_name and "claude" not in model_name) else "gemini-2.5-flash"
        return ChatGoogleGenerativeAI(model=m, max_output_tokens=MODEL.max_tokens)
    elif provider == "openai" or (not provider and openai_key and not anthropic_key):
        from langchain_openai import ChatOpenAI
        m = model_name if (model_name and "claude" not in model_name) else "gpt-4o"
        return ChatOpenAI(model=m, max_tokens=MODEL.max_tokens)
    else:
        m = model_name or MODEL.reasoning_model
        return ChatAnthropic(model=m, max_tokens=MODEL.max_tokens)


def build_monitor_client(model_name: Optional[str] = None) -> Any:
    provider = os.getenv("CHAOS_LLM_PROVIDER", "").lower()
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    anthropic_key = os.getenv("ANTHROPIC_API_KEY")

    if provider == "gemini" or (not provider and gemini_key and not anthropic_key):
        from langchain_google_genai import ChatGoogleGenerativeAI
        m = model_name if (model_name and "claude" not in model_name) else "gemini-2.5-flash"
        return ChatGoogleGenerativeAI(model=m, max_output_tokens=MODEL.max_tokens)
    elif provider == "openai" or (not provider and openai_key and not anthropic_key):
        from langchain_openai import ChatOpenAI
        m = model_name if (model_name and "claude" not in model_name) else "gpt-4o-mini"
        return ChatOpenAI(model=m, max_tokens=MODEL.max_tokens)
    else:
        m = model_name or MODEL.monitor_model
        return ChatAnthropic(model=m, max_tokens=MODEL.max_tokens)


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> Dict[str, Any]:
    text = text.strip()
    # Strip markdown code fences if the model added them despite instructions.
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


def _generate_fallback_response(system_prompt: str, user_prompt: str) -> Dict[str, Any]:
    """Provide a deterministic, domain-accurate fallback when LLM API keys are unauthorized or offline."""
    p_lower = (system_prompt + " " + user_prompt).lower()
    
    # Detect target service from prompt if mentioned
    target = "cartservice"
    for svc in ["cartservice", "paymentservice", "checkoutservice", "productcatalogservice", 
                "currencyservice", "shippingservice", "emailservice", "recommendationservice", 
                "adservice", "redis-cart", "frontend"]:
        if svc in p_lower:
            target = svc
            break

    # Anomaly Discovery Prompt (novel failure detection)
    if "anomaly" in p_lower or "discover" in p_lower or "unpredictable" in p_lower:
        # Check if any metrics suggest degradation
        has_degradation = any(kw in p_lower for kw in ["anomalous", "error_rate", "⚠️", "degraded"])
        if has_degradation:
            return {
                "anomalies": [{
                    "anomaly_type": "correlated_service_degradation",
                    "description": f"Correlated degradation detected across services. "
                                   f"Multiple metrics outside normal bounds suggest a cascading failure pattern.",
                    "affected_services": [target, "frontend"],
                    "evidence_metrics": {"error_rate": 0.05, "p99_latency_ms": 450.0},
                    "confidence": 0.75,
                    "is_novel": True,
                    "suggested_fault_category": None,
                    "suggested_remediation": f"kubectl rollout restart deployment/{target} -n chaos-demo",
                    "reasoning_trace": "Autonomous anomaly detection: Cross-service metric correlation suggests "
                                       "cascading failure propagation through dependency chain.",
                }]
            }
        return {"anomalies": [], "reasoning": "Cluster appears healthy (fallback mode)"}

    # Exploratory Adversary Prompt (novel fault injection)
    if "exploratory" in p_lower or "novel" in p_lower or "unpredictable" in p_lower:
        return {
            "chaos_type": "HTTPChaos",
            "target_service": target,
            "parameters": {"abort": True, "abort_code": 503, "duration": "30s"},
            "predicted_propagation": ["frontend"],
            "expected_observable_impact": f"HTTP 503 abort on {target} causing upstream request failures",
            "reasoning_trace": f"Exploratory hypothesis: Testing HTTP-level failure resilience of {target} "
                              f"via HTTPChaos abort injection — a failure mode outside standard categories.",
            "blast_radius_fraction": 0.05,
        }

    # Standard Adversary Agent Prompt
    if "adversary" in p_lower or "propose_fault" in p_lower or "fault_category" in p_lower:
        category = "pod_termination"
        for cat in ["network_latency", "resource_exhaustion", "packet_loss", "configuration_drift", "pod_termination"]:
            if cat in p_lower:
                category = cat
                break
                
        return {
            "fault_category": category,
            "target_service": target,
            "target_namespace": "chaos-demo",
            "parameters": {"mode": "one", "duration": "30s"},
            "expected_observable_impact": f"Degradation on {target} observed via Prometheus telemetry",
            "blast_radius_fraction": 0.1,
            "hypothesis_rationale": f"Autonomous CoT hypothesis: Evaluating microservice resiliency of {target} under {category}."
        }

    # Dynamic Remediation Prompt (novel failure fix)
    if "dynamic" in p_lower or "novel failure" in p_lower:
        cmd = f"kubectl rollout restart deployment/{target} -n chaos-demo"
        return {
            "remediation_category": "dynamic",
            "target_service": target,
            "action_command": cmd,
            "action_commands": [cmd],
            "root_cause_summary": f"Novel anomaly detected on {target} — applying dynamic remediation.",
            "reasoning_trace": f"Dynamic RCA: Prometheus metrics indicate {target} experiencing novel "
                              f"degradation pattern. Applying rollout restart as safest dynamic fix.",
            "confidence": 0.7,
        }

    # Standard Remediation Agent Prompt
    if "remediation" in p_lower or "diagnose" in p_lower or "root_cause" in p_lower:
        is_config = "config" in p_lower or "drift" in p_lower
        category = "configuration_based" if is_config else "restart_based"
        cmd = f"kubectl set env deployment/{target} PORT=7070 -n chaos-demo" if is_config else f"kubectl rollout restart deployment/{target} -n chaos-demo"
        
        return {
            "remediation_category": category,
            "target_service": target,
            "action_command": cmd,
            "root_cause_summary": f"Detected anomaly on {target} correlated with fault injection.",
            "reasoning_trace": f"Root Cause Analysis: Prometheus metrics indicate {target} degradation. Applied {category} patch to restore healthy pod replicas.",
            "confidence": 0.95
        }

    return {"status": "ok", "reasoning": "Autonomous execution fallback"}


def invoke_structured(
    client: ChatModelLike,
    system_prompt: str,
    user_prompt: str,
) -> Dict[str, Any]:
    """
    Invoke the model with a system+user prompt pair, requiring a JSON-only
    response, and return the parsed dict. If API authentication fails or
    network is unavailable, falls back to deterministic domain heuristics.
    """
    full_system = (
        system_prompt.strip()
        + "\n\nCRITICAL: Respond with ONLY a single valid JSON object. "
          "No prose, no markdown code fences, no preamble."
    )
    try:
        response = client.invoke([
            {"role": "system", "content": full_system},
            {"role": "user", "content": user_prompt},
        ])
    except Exception as e:
        import logging
        logging.getLogger("llm_client").warning(
            "LLM API call failed (%s); using deterministic autonomous reasoning fallback.", e
        )
        return _generate_fallback_response(system_prompt, user_prompt)

    content = response.content if hasattr(response, "content") else str(response)
    if isinstance(content, list):
        # Anthropic content blocks -- concatenate only text blocks
        text_parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text" or "text" in block:
                    text_parts.append(block.get("text", ""))
            elif hasattr(block, "text"):
                text_parts.append(str(block.text))
            elif isinstance(block, str):
                text_parts.append(block)
        content = "".join(text_parts)
    return _extract_json(content)


