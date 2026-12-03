"""
Multi-Agent Architecture Module (Methodology 5-Agent Pipeline)

Implements the five specialized agents defined in the project architecture.
Importing this package should remain lightweight so startup does not eagerly
pull in cluster integration libraries or large Kubernetes client dependencies.
"""

__all__ = [
    "SystemIntelligenceAgent",
    "IncidentInvestigatorAgent",
    "ExperimentPlannerAgent",
    "RecoveryAgent",
    "ValidationAgent",
    "AdversaryAgent",
    "SentinelAgent",
    "RemediationAgent",
    "AnomalyDetectorAgent",
    "build_reasoning_client",
    "build_monitor_client",
    "invoke_structured",
    "call_json_prompt",
    "LLMParseError",
]


def __getattr__(name: str):
    if name in {"SystemIntelligenceAgent", "IncidentInvestigatorAgent", "ExperimentPlannerAgent", "RecoveryAgent", "ValidationAgent"}:
        from src.agents.system_intelligence import SystemIntelligenceAgent
        from src.agents.incident_investigator import IncidentInvestigatorAgent
        from src.agents.experiment_planner import ExperimentPlannerAgent
        from src.agents.recovery import RecoveryAgent
        from src.agents.validation import ValidationAgent
        mapping = {
            "SystemIntelligenceAgent": SystemIntelligenceAgent,
            "IncidentInvestigatorAgent": IncidentInvestigatorAgent,
            "ExperimentPlannerAgent": ExperimentPlannerAgent,
            "RecoveryAgent": RecoveryAgent,
            "ValidationAgent": ValidationAgent,
        }
        return mapping[name]
    if name in {"AdversaryAgent", "SentinelAgent", "RemediationAgent", "AnomalyDetectorAgent"}:
        from src.agents.adversary import AdversaryAgent
        from src.agents.sentinel import SentinelAgent
        from src.agents.remediation import RemediationAgent
        from src.agents.anomaly_detector import AnomalyDetectorAgent
        mapping = {
            "AdversaryAgent": AdversaryAgent,
            "SentinelAgent": SentinelAgent,
            "RemediationAgent": RemediationAgent,
            "AnomalyDetectorAgent": AnomalyDetectorAgent,
        }
        return mapping[name]
    if name in {"build_reasoning_client", "build_monitor_client", "invoke_structured", "LLMParseError"}:
        from src.agents.llm_client import (
            build_reasoning_client,
            build_monitor_client,
            invoke_structured,
            LLMParseError,
        )
        mapping = {
            "build_reasoning_client": build_reasoning_client,
            "build_monitor_client": build_monitor_client,
            "invoke_structured": invoke_structured,
            "LLMParseError": LLMParseError,
        }
        return mapping[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(__all__)


call_json_prompt = None

def _load_invoke_structured():
    from src.agents.llm_client import invoke_structured
    return invoke_structured


call_json_prompt = _load_invoke_structured
