# Baseline System Report

## Reference Project
Autonomous Multi-Agent Framework for Chaos Engineering & Self-Healing Microservices

## Source Repository
`https://github.com/KGMS-Projects/Multi-agent-chaos-framework`

## Target Extended Project
DevOps Recovery Simulator (`https://github.com/Hitesh-Sunkari/Devops-Recovery-simulator`)

## Local Implementation Status
- **Status:** Fully present and verified in workspace at `e:\Multi-agent-chaos-framework-main\Multi-agent-chaos-framework-main`.
- **Integrity:** All original files intact, including multi-agent core, orchestration graph, tools, test suite, and evaluation harness.

---

## Existing Baseline Components

### 1. Agent Layer
- **Adversary Agent** (`src/agents/adversary.py`): ReAct + Chain-of-Thought fault proposal targeting microservices with blast-radius constraints.
- **Sentinel Agent** (`src/agents/sentinel.py`): Deterministic FSM-driven monitoring, state classification (`steady`, `degraded`, `critical`, `recovering`), and fault authorization.
- **Remediation Agent** (`src/agents/remediation.py`): Root cause analysis (RCA) and autonomous Kubernetes YAML patch synthesis with fallback to pod restarts.
- **Anomaly Detector Agent** (`src/agents/anomaly_detector.py`): LLM-driven novel cascading fault detection analyzing Prometheus telemetry anomalies.
- **Multi-Provider LLM Client** (`src/agents/llm_client.py`): Structured JSON extraction with multi-provider fallbacks (Anthropic Claude, Google Gemini, OpenAI).

### 2. Orchestration Layer
- **LangGraph 7-Node FSM** (`src/orchestration/graph.py`):
  1. `sentinel_monitor`: Evaluates health status from cluster metrics.
  2. `anomaly_discovery`: Probes for novel anomalies using the AnomalyDetectorAgent.
  3. `adversary_propose`: Proposes structured chaos experiments.
  4. `adversary_explore`: Proposes exploratory / novel chaos types.
  5. `sentinel_authorize`: Checks blast-radius budget, whitelist, and safety gates.
  6. `adversary_inject`: Deploys Chaos Mesh CRD or Kubernetes drift.
  7. `remediation`: Generates and applies Kubernetes fixes.
  8. `confirm_recovered`: Validates steady-state metric stabilization.

### 3. State Management & Schemas
- **Schemas** (`src/state/schemas.py`): Strongly typed Pydantic v2 data models for inter-agent communication, including `GraphState`, `FaultReport`, `RemediationPlan`, `MetricsSnapshot`, and decision enums.

### 4. Safety Guardrails (5 Layers)
- **Operation Whitelisting** (`src/safety/guardrails.py`): Validates fault categories and remediation actions.
- **Blast-Radius Budget Enforcement**: Ensures concurrent experiment blast radius never exceeds ceiling or cumulative budget.
- **Human-in-the-Loop Approval Gate**: Blocks high-risk categories or over-budget faults without explicit human approval.
- **Automatic Rollback Controller**: Forces experiment termination and pod restarts if health degrades to `critical`.
- **Manifest Validator**: Multi-stage AST and pattern validation blocking dangerous operations (namespace deletion, rm -rf, etc.).

### 5. Tool Integrations
- **Chaos Mesh** (`src/tools/chaos_mesh_tools.py`): CRD generation for PodChaos, NetworkChaos, StressChaos, HTTPChaos, DNSChaos, IOChaos, TimeChaos.
- **Kubernetes** (`src/tools/kubernetes_tools.py`): CoreV1/AppsV1 interaction (listing pods, restarts, config drift injection).
- **Prometheus** (`src/tools/prometheus_tools.py`): Metrics collection with auto-detection for Istio and app-native metric schemes.

### 6. Evaluation & Benchmarking
- **Scenarios** (`evaluation/scenarios.py`): 20 standard benchmark scenarios across 5 categories + 8 emergent failure scenarios.
- **Evaluation Harness** (`evaluation/harness.py`): 3-arm empirical comparison (Manual runbook, Rule-based tools, Proposed framework).
- **Sentinel Soak Test** (`evaluation/sentinel_soak_test.py`): 24-hour stability testing harness.
- **Analysis Tools** (`evaluation/analyze_results.py`): Generates thesis tables and performance metrics.

---

## Baseline Execution Results (Phase 0)

All results below were captured directly from real terminal executions in the project virtual environment:

- **Operating System:** Windows 10/11
- **Python Version:** Python 3.12.2
- **Virtual Environment:** `.venv` (created and verified)
- **Dependency Installation:** `pip install -r requirements.txt` completed with 0 errors
- **Baseline Test Suite (`pytest tests/ -v`):**
  - **Total Tests Collected:** 101
  - **Passed:** 101 (100%)
  - **Failed:** 0
  - **Execution Time:** ~12.11 seconds
- **Harness Self-Test (`python main.py selftest`):**
  - **Simulated Scenarios:** 20/20 recovered
  - **Proposed Arm Recovery Rate:** 100% (20/20)
  - **Results Output:** `results/selftest_results.csv` generated
- **Dashboard Server:** Verified importable and functional via FastAPI/Uvicorn (`src/dashboard/server.py`)
