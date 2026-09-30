# Component Inventory

This document provides a comprehensive inventory of all core modules in the framework, their architectural responsibilities, interfaces, dependencies, and disposition across project phases.

---

### 1. `src/agents/adversary.py`
- **Responsibility:** Formulates targeted chaos engineering proposals against microservices using ReAct and Chain-of-Thought prompting, calculating blast radius and selecting appropriate fault parameters.
- **Inputs:** `GraphState`, `dependency_graph`, `service_catalog`, `MetricsSnapshot`.
- **Outputs:** `FaultReport` containing proposed fault type, target service, parameters, and estimated blast radius.
- **Key Public Classes/Functions:** `AdversaryAgent.propose_fault()`, `AdversaryAgent.explore_novel_fault()`.
- **Dependencies:** `src.agents.llm_client`, `src.state.schemas`, `src.config`.
- **Integration Points:** Invoked by LangGraph nodes `adversary_propose` and `adversary_explore`.
- **Disposition:** Reused (baseline intact; to be enhanced with Code Intelligence in later phases).

---

### 2. `src/agents/sentinel.py`
- **Responsibility:** Deterministic health assessment and safety authorization engine. Evaluates Prometheus telemetry against baseline thresholds and enforces blast-radius limits without LLM hallucinations.
- **Inputs:** `MetricsSnapshot`, proposed `FaultReport`, human review callbacks.
- **Outputs:** `HealthStatus` (`steady`, `degraded`, `critical`, `recovering`), `AuthorizationDecision`, and `DiagnosticRequest`.
- **Key Public Classes/Functions:** `SentinelAgent.assess_health()`, `SentinelAgent.authorize_experiment()`, `SentinelAgent.summarize_state()`.
- **Dependencies:** `src.safety.guardrails`, `src.state.schemas`, `src.config`.
- **Integration Points:** Core driver of `sentinel_monitor`, `sentinel_authorize`, and `confirm_recovered` nodes.
- **Disposition:** Reused (baseline intact).

---

### 3. `src/agents/remediation.py`
- **Responsibility:** Performs Root Cause Analysis (RCA) on degraded metrics and generates self-healing actions (Kubernetes manifest patches or rolling pod restarts).
- **Inputs:** `DiagnosticRequest`, `MetricsSnapshot`, active fault history.
- **Outputs:** `RemediationPlan` with diagnosed root cause and synthesized executable action.
- **Key Public Classes/Functions:** `RemediationAgent.diagnose_and_remediate()`, `RemediationAgent.execute_remediation()`.
- **Dependencies:** `src.agents.llm_client`, `src.tools.kubernetes_tools`, `src.safety.guardrails`, `src.state.schemas`.
- **Integration Points:** Invoked by LangGraph node `remediation`.
- **Disposition:** Reused (baseline intact).

---

### 4. `src/agents/anomaly_detector.py`
- **Responsibility:** Advisory anomaly detection agent utilizing LLM reasoning to identify complex, multi-metric cascading anomalies that static thresholding fails to capture.
- **Inputs:** `MetricsSnapshot` timeseries, service call graph, historical telemetry window.
- **Outputs:** `AnomalyDetectionResult` with detected anomalies, anomaly confidence, and evidence.
- **Key Public Classes/Functions:** `AnomalyDetectorAgent.detect_anomalies()`.
- **Dependencies:** `src.agents.llm_client`, `src.state.schemas`.
- **Integration Points:** Invoked by LangGraph node `anomaly_discovery`.
- **Disposition:** Reused (baseline intact).

---

### 5. `src/agents/llm_client.py`
- **Responsibility:** Shared abstraction layer for multi-provider LLM inference (Anthropic Claude, Google Gemini, OpenAI) with guaranteed JSON structure validation and parse error catching.
- **Inputs:** System prompt, user prompt, client model instance.
- **Outputs:** Parsed Python dictionary matching expected schema.
- **Key Public Classes/Functions:** `invoke_structured()`, `build_reasoning_client()`, `build_monitor_client()`, `LLMParseError`.
- **Dependencies:** `langchain_anthropic`, `langchain_google_genai`, `langchain_core`.
- **Integration Points:** Consumed across all four agents (`adversary`, `sentinel`, `remediation`, `anomaly_detector`).
- **Disposition:** Reused (baseline intact).

---

### 6. `src/orchestration/graph.py`
- **Responsibility:** LangGraph state graph defining the 7-node cyclical FSM that coordinates agent execution, health verification, and fault recovery loops.
- **Inputs:** Initial `GraphState` configuration and cluster client objects.
- **Outputs:** Compiled executable LangGraph application.
- **Key Public Classes/Functions:** `build_chaos_graph()`.
- **Dependencies:** `langgraph.graph.StateGraph`, `src.agents.*`, `src.state.schemas`.
- **Integration Points:** Main orchestration entry point executed by `main.py` and evaluation harness.
- **Disposition:** Reused (baseline intact).

---

### 7. `src/state/schemas.py`
- **Responsibility:** Typed data contract definitions using Pydantic v2 for all inter-agent messages, states, decisions, and metrics.
- **Inputs/Outputs:** Serialization and deserialization across FSM nodes.
- **Key Public Classes/Functions:** `GraphState`, `FaultReport`, `RemediationPlan`, `MetricsSnapshot`, `FaultCategory`, `HealthStatus`, `AuthorizationDecision`.
- **Dependencies:** `pydantic`.
- **Integration Points:** Consumed across all modules in the framework.
- **Disposition:** Reused (baseline intact).

---

### 8. `src/safety/guardrails.py`
- **Responsibility:** 5-layer safety subsystem enforcing strict operational boundaries, blast-radius budgeting, human authorization gates, automatic rollback, and YAML patch validation.
- **Inputs:** Experiment proposals, remediation manifests, cluster health state.
- **Outputs:** Approved operations or raised `SafetyViolation` exceptions.
- **Key Public Classes/Functions:** `enforce_fault_whitelist()`, `enforce_remediation_whitelist()`, `BlastRadiusGuard`, `HumanApprovalGate`, `RollbackController`, `ManifestValidator`.
- **Dependencies:** `src.state.schemas`, `src.config`.
- **Integration Points:** Gatekeeper called prior to any Chaos Mesh or Kubernetes modification.
- **Disposition:** Reused (baseline intact).

---

### 9. `src/tools/chaos_mesh_tools.py`
- **Responsibility:** Generates, applies, and deletes Chaos Mesh Custom Resources (CRDs) via the Kubernetes CustomObjectsApi.
- **Inputs:** Target pod labels, namespace, duration, fault category parameters.
- **Outputs:** Kubernetes CustomResource response dictionary.
- **Key Public Classes/Functions:** `inject_fault()`, `delete_experiment()`, `create_pod_chaos()`, `create_network_chaos()`, `create_stress_chaos()`, `create_http_chaos()`.
- **Dependencies:** `kubernetes.client.CustomObjectsApi`, `src.config.CHAOS_MESH`.
- **Integration Points:** Called by `adversary_inject` node.
- **Disposition:** Reused (baseline intact).

---

### 10. `src/tools/kubernetes_tools.py`
- **Responsibility:** Direct interaction with Kubernetes CoreV1 and AppsV1 APIs for pod listing, health inspection, deletion, and deployment rollouts.
- **Inputs:** `CoreV1Api`, `AppsV1Api`, target namespace, pod names, label selectors.
- **Outputs:** Pod status dictionaries and operation booleans.
- **Key Public Classes/Functions:** `list_pods()`, `delete_pod()`, `get_pod_health()`, `inject_configuration_drift()`.
- **Dependencies:** `kubernetes.client`.
- **Integration Points:** Used by Sentinel for health checks and Remediation for pod restarts.
- **Disposition:** Reused (baseline intact).

---

### 11. `src/tools/prometheus_tools.py`
- **Responsibility:** Collects real-time cluster metrics, latency percentiles (p50, p95, p99), error rates, and CPU/memory utilization, auto-probing Istio vs app-native metric names.
- **Inputs:** `PrometheusConnect` client, target namespace, service names.
- **Outputs:** Populated `MetricsSnapshot`.
- **Key Public Classes/Functions:** `collect_metrics_snapshot()`, `get_prometheus_client()`, `detect_metric_scheme()`.
- **Dependencies:** `prometheus_api_client.PrometheusConnect`, `src.config.PROMETHEUS`.
- **Integration Points:** Polled on every cycle by `sentinel_monitor`.
- **Disposition:** Reused (baseline intact).

---

### 12. `src/config.py`
- **Responsibility:** Centralized, immutable configuration management using frozen dataclasses and environment variable loading via `python-dotenv`.
- **Inputs:** Environment variables (`.env`).
- **Outputs:** Typed singleton configurations: `MODEL`, `K8S`, `CHAOS_MESH`, `PROMETHEUS`, `SAFETY`, `HARNESS`.
- **Key Public Classes/Functions:** `ModelConfig`, `KubernetesConfig`, `ChaosMeshConfig`, `PrometheusConfig`, `SafetyConfig`, `HarnessConfig`.
- **Dependencies:** `dotenv`, `dataclasses`.
- **Integration Points:** Used system-wide.
- **Disposition:** Reused (baseline pattern replicated for Code Intelligence).

---

### 13. `src/dashboard/server.py`
- **Responsibility:** FastAPI web server and static asset host providing a real-time web dashboard showing live agent state, FSM transitions, and metrics.
- **Inputs:** `GraphState` updates and REST query requests.
- **Outputs:** HTML/CSS/JS web interface and JSON telemetry feeds.
- **Key Public Classes/Functions:** `create_app()`, `run_server()`.
- **Dependencies:** `fastapi`, `uvicorn`.
- **Integration Points:** Standalone CLI command `python main.py dashboard`.
- **Disposition:** Reused (baseline intact).

---

### 14. `evaluation/harness.py`
- **Responsibility:** Empirical 3-arm benchmark harness running simulated and live scenarios across manual runbook, rule-based automation, and the multi-agent framework.
- **Inputs:** Scenario definitions, repetitions, mode (`simulated` vs `live`).
- **Outputs:** `selftest_results.csv`, benchmark execution logs, recovery statistics.
- **Key Public Classes/Functions:** `EvaluationHarness.run_full_comparison()`, `EvaluationHarness.export_csv()`, `load_manual_baseline()`.
- **Dependencies:** `src.orchestration.graph`, `src.state.schemas`.
- **Integration Points:** Executed via `python main.py selftest` and `python main.py run`.
- **Disposition:** Reused (baseline intact).

---

### 15. `evaluation/scenarios.py`
- **Responsibility:** Definitive registry of 20 benchmark chaos scenarios spanning 5 fault categories, plus 8 emergent novel cascading scenarios.
- **Inputs:** Target Kubernetes namespace.
- **Outputs:** List of `Scenario` objects with fault specifications and baseline expectations.
- **Key Public Classes/Functions:** `generate_scenarios()`, `generate_emergent_scenarios()`.
- **Dependencies:** `src.state.schemas.FaultCategory`.
- **Integration Points:** Feeds scenarios into `evaluation/harness.py`.
- **Disposition:** Reused (baseline intact).

---

### 16. `evaluation/sentinel_soak_test.py`
- **Responsibility:** 24-hour continuous monitoring test validating Sentinel agent stability, Prometheus connectivity, and memory leak prevention over long runtimes.
- **Inputs:** Polling interval, test duration (e.g. `24h`), target namespace.
- **Outputs:** `sentinel_soak_log.json` and `sentinel_soak_summary.csv`.
- **Key Public Classes/Functions:** `run_soak_test()`.
- **Dependencies:** `src.agents.sentinel`, `src.tools.prometheus_tools`.
- **Integration Points:** Executed via `python main.py soak-test`.
- **Disposition:** Reused (baseline intact).

---

### 17. `scripts/verify_infra.py`
- **Responsibility:** Pre-flight sanity script validating Kubernetes cluster access, Prometheus reachability, Chaos Mesh CRD presence, and LLM API credentials.
- **Inputs:** Cluster configuration and environment variables.
- **Outputs:** Formatted console checklist with pass/fail indicators.
- **Key Public Classes/Functions:** `verify_all()`.
- **Dependencies:** `kubernetes`, `prometheus_api_client`, `src.config`.
- **Integration Points:** Executed via `python main.py verify`.
- **Disposition:** Reused (baseline intact).

---

### 18. `tests/` (Test Suite Overview)
- **Responsibility:** Unit, integration, and property test coverage verifying all agents, state schemas, guardrails, tools, orchestration, and evaluation logic using mocks.
- **Key Files:** `test_agents.py`, `test_orchestration.py`, `test_safety.py`, `test_state.py`, `test_tools.py`, `test_evaluation.py`, `test_soak.py`, `test_unpredictable_detection.py`, `test_baseline_regression.py`, `test_code_intelligence.py`, `test_local_search.py`, `test_sourcegraph_client.py`, `test_dependency_analyzer.py`, `test_impact_analyzer.py`, `test_git_analyzer.py`, `test_symbol_index.py`.
- **Total Test Count:** 133 tests passing with 0 failures (100% pass rate).
- **Disposition:** Extended with 32 Phase 2 test cases while preserving all 101 original baseline tests.
