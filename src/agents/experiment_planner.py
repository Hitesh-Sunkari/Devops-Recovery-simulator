"""
Experiment Planner Agent (Methodology Agent 3)
Role: Chaos Hypothesis & Controlled Failure Injection
Responsibility:
  - Formulates controlled failure hypotheses and resilience test scenarios
  - Defines precise experiment parameters (duration, intensity, target pods)
  - Enforces strict safety guardrails and blast radius budget limits
  - Applies Chaos Mesh CRDs / container faults within isolated target environments
"""
from __future__ import annotations
import logging
from typing import Dict, List, Optional, Any

from src.agents.adversary import AdversaryAgent
from src.state.schemas import FaultReport, FaultCategory

logger = logging.getLogger(__name__)


class ExperimentPlannerAgent(AdversaryAgent):
    """Experiment Planner Agent configures and orchestrates controlled failure injection
    experiments to empirically test microservice resilience."""

    def plan_experiment(
        self,
        dependency_graph: Dict[str, List[str]],
        experiment_history: List[FaultReport],
        namespace: str,
        incident_analysis: Optional[Dict[str, Any]] = None,
        target_service: Optional[str] = None,
        category: Optional[FaultCategory] = None,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> FaultReport:
        """Formulate a controlled experiment proposal with validated parameters."""
        proposal = self.propose_fault(
            dependency_graph=dependency_graph,
            experiment_history=experiment_history,
            namespace=namespace,
            incident_analysis=incident_analysis,
        )
        if target_service is not None:
            proposal.target_service = target_service
        if category is not None:
            proposal.fault_category = category
        if parameters:
            proposal.parameters.update(parameters)
        return proposal
