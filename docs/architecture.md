# DevOps Recovery Simulator: System Architecture

## 1. Executive Summary & Overview

The **DevOps Recovery Simulator** extends the reference Autonomous Multi-Agent Framework for Chaos Engineering & Self-Healing Microservices into an end-to-end resilience verification platform. The baseline framework orchestrates autonomous AI agents to explore failure scenarios, monitor cluster health, and synthesize remediation actions under strict safety guardrails.

Phase 2 adds a comprehensive **Code Intelligence** subsystem that empowers the platform to understand source code, trace symbols, evaluate dependency blast radiuses, and correlate Git changes before and after chaos events.

```mermaid
flowchart TD
    subgraph MultiAgentEngine["Multi-Agent Engine (Baseline)"]
        Adv["Adversary Agent"]
        Sent["Sentinel Agent"]
        Det["Anomaly Detector Agent"]
        Rem["Remediation Agent"]
    end

    subgraph Orchestration["LangGraph FSM Orchestration"]
        SM["sentinel_monitor"]
        AD["anomaly_discovery"]
        AP["adversary_propose"]
        AX["adversary_explore"]
        SA["sentinel_authorize"]
        AI["adversary_inject"]
        RM["remediation"]
        CR["confirm_recovered"]
    end

    subgraph Tooling["Infrastructure & Tools"]
        CM["Chaos Mesh v2.6+"]
        K8s["Kubernetes API (CoreV1/AppsV1)"]
        Prom["Prometheus Telemetry"]
    end

    subgraph CodeIntel["Code Intelligence Subsystem (Phase 2 Extension)"]
        CIS["CodeIntelligenceService"]
        AST["Local AST Search & Symbol Index"]
        DEP["Dependency Graph Analyzer"]
        GIT["Git Impact Analyzer"]
        SG["Sourcegraph GraphQL Client"]
    end

    Adv --> AP & AX
    Sent --> SM & SA & CR
    Det --> AD
    Rem --> RM

    AI --> CM & K8s
    SM & CR --> Prom
    RM --> K8s

    CIS --> AST & DEP & GIT & SG
```

---

## 2. LangGraph Finite State Machine (FSM)

The orchestration layer (`src/orchestration/graph.py`) defines a cyclic, conditional state graph built with LangGraph. Every execution cycle is tracked in `GraphState`.

```mermaid
stateDiagram-v2
    [*] --> sentinel_monitor

    sentinel_monitor --> anomaly_discovery : status == steady
    sentinel_monitor --> remediation : status in (degraded, critical)
    sentinel_monitor --> confirm_recovered : status == recovering
    sentinel_monitor --> [*] : cycle >= max_cycles

    anomaly_discovery --> dynamic_remediation : novel anomaly detected
    anomaly_discovery --> adversary_explore : explore novelty
    anomaly_discovery --> adversary_propose : steady (no anomaly)

    dynamic_remediation --> sentinel_monitor : patch applied

    adversary_propose --> sentinel_authorize : proposal generated
    adversary_explore --> sentinel_authorize : exploratory fault generated

    sentinel_authorize --> adversary_inject : approved
    sentinel_authorize --> sentinel_monitor : denied / human_review_pending

    adversary_inject --> sentinel_monitor : fault injected

    remediation --> confirm_recovered : patch applied
    confirm_recovered --> sentinel_monitor : check health stabilization
```

### Node Routing Rules

1. **`sentinel_monitor`**:
   - Gathers Prometheus metrics via `collect_metrics_snapshot()`.
   - Computes health status (`steady`, `degraded`, `critical`, `recovering`).
   - If health is `steady` $\rightarrow$ transitions to `anomaly_discovery`.
   - If health is `degraded` or `critical` $\rightarrow$ transitions directly to `remediation`.
   - If health is `recovering` $\rightarrow$ transitions to `confirm_recovered`.
   - If `cycle >= max_cycles` $\rightarrow$ halts at `END`.

2. **`anomaly_discovery`**:
   - Queries `AnomalyDetectorAgent` to detect emergent anomalies that standard thresholding misses.
   - If a novel cascading anomaly is confirmed $\rightarrow$ transitions to `dynamic_remediation`.
   - If exploratory mode is selected $\rightarrow$ routes to `adversary_explore`.
   - Otherwise $\rightarrow$ routes to standard `adversary_propose`.

3. **`sentinel_authorize`**:
   - Evaluates the proposed experiment against:
     1. Fault Category Whitelist.
     2. Cumulative and per-cycle Blast-Radius Budget ($0.0 \dots 1.0$).
     3. Human-in-the-Loop review policies for high-risk categories.
   - If `approved` $\rightarrow$ routes to `adversary_inject`.
   - If `denied` or `pending_human_review` $\rightarrow$ routes back to `sentinel_monitor` without injecting faults.

4. **`adversary_inject`**:
   - Dispatches the validated fault through `ChaosMeshTool` or `KubernetesTool`.
   - Records the active fault in `GraphState.active_faults`.

5. **`remediation`**:
   - Ingests diagnostic requests from Sentinel.
   - Formulates Root Cause Analysis (RCA) and synthesizes Kubernetes YAML patches.
   - Applies patches via dry-run and atomic update; falls back safely to rolling pod restarts.

6. **`confirm_recovered`**:
   - Observes cluster telemetry for stabilization periods.
   - Transitions state back to `steady` once error rates and latencies return to baseline.

---

## 3. Agent Architecture & Decision Boundaries

| Agent | Module | Primary Role | Decision Boundary & Constraints |
|---|---|---|---|
| **AdversaryAgent** | `src/agents/adversary.py` | Proposes chaos experiments targeting vulnerable services. | Uses ReAct + CoT reasoning. Proposes faults within blast-radius bounds. Never executes unvalidated commands. |
| **SentinelAgent** | `src/agents/sentinel.py` | Continuous health assessment and gatekeeper for all actions. | **Deterministic FSM** logic (no LLM in the authorization control path) to avoid hallucinations. Enforces safety budgets. |
| **RemediationAgent** | `src/agents/remediation.py` | Diagnoses failures and synthesizes recovery actions. | Validates YAML patches against Kubernetes OpenAPI schemas and safety guardrails. Falls back to deterministic pod restarts. |
| **AnomalyDetectorAgent** | `src/agents/anomaly_detector.py` | Detects multi-metric cascading anomalies. | Advisory role: highlights non-linear interactions across microservices. Confidence filtering ($>0.70$) prevents false positives. |

---

## 4. Multi-Layer Safety Architecture

The framework incorporates a defense-in-depth safety system (`src/safety/guardrails.py`):

```mermaid
graph TD
    subgraph SafetyEnforcement["5-Layer Safety Pipeline"]
        L1["Layer 1: Operation Whitelisting<br>(enforce_fault_whitelist)"]
        L2["Layer 2: Blast-Radius Budgeting<br>(BlastRadiusGuard)"]
        L3["Layer 3: Human-in-the-Loop Gate<br>(HumanApprovalGate)"]
        L4["Layer 4: Automatic Rollback Controller<br>(RollbackController)"]
        L5["Layer 5: Manifest Safety Validator<br>(ManifestValidator)"]
    end

    FaultProp["Proposed Fault / Patch"] --> L1
    L1 --> L2
    L2 --> L3
    L3 --> L4
    L4 --> L5
    L5 --> Exec["Safe Execution"]
```

1. **Layer 1 — Operation Whitelisting:** Restricts operations to approved categories (`pod_termination`, `network_latency`, `resource_exhaustion`, `packet_loss`, `configuration_drift`, `emergent`). Destructive system operations are immediately rejected.
2. **Layer 2 — Blast-Radius Budget Enforcement:** Calculates blast radius based on affected replicas and service criticality. Rejects any experiment exceeding single-experiment limits or exhausting the cycle budget.
3. **Layer 3 — Human-in-the-Loop Approval Gate:** Enforces human approval callbacks for high-blast or high-risk categories. Auto-approves only low-risk, budgeted actions.
4. **Layer 4 — Automatic Rollback Controller:** Continuously checks cluster state. If health falls to `critical`, forcefully terminates all active Chaos Mesh experiments and triggers emergency pod rollbacks.
5. **Layer 5 — Manifest Safety Validator:** Parses YAML patches and command strings with regex and AST checks. Strictly blocks namespace deletion, privilege escalation, and destructive bash execution.

---

## 5. Tool Integrations

- **Chaos Mesh (`src/tools/chaos_mesh_tools.py`):** Integrates via Kubernetes CustomObjectsApi. Handles non-standard CRD plurals correctly (`podchaos`, `networkchaos`, `stresschaos`, `httpchaos`, `dnschaos`, `iochaos`, `timechaos`).
- **Kubernetes Client (`src/tools/kubernetes_tools.py`):** Wraps `CoreV1Api` and `AppsV1Api` to provide pod querying, graceful termination, and replica inspection.
- **Prometheus Client (`src/tools/prometheus_tools.py`):** Probes metrics for request counts, error rates, and p95 latencies. Features an automatic probe that detects whether the cluster uses Istio sidecar metrics (`istio_requests_total`) or application-native instrumentation (`http_requests_total`).

---

## 6. Evaluation Harness Architecture

The evaluation harness (`evaluation/harness.py`) provides an empirical 3-arm benchmark:
1. **Arm 1: Manual Runbook Execution** (`docs/manual_runbook.md`): Baseline engineer response times and actions.
2. **Arm 2: Rule-Based Automated Tools**: Traditional static heuristic alert-and-restart scripts.
3. **Arm 3: Proposed Multi-Agent Framework**: Full autonomous diagnosis and remediation.

Metrics measured:
- **TTR (Time-to-Recovery):** Wall-clock seconds and FSM cycle count until `steady` state is restored.
- **Recovery Rate (%):** Percentage of chaos scenarios successfully resolved without human intervention.
- **Safety Violation Count:** Violations caught and blocked by guardrails.

---

## 7. Multi-Provider LLM Client

The unified LLM client (`src/agents/llm_client.py`) provides a robust fallback abstraction:
- Supports **Anthropic Claude** (`claude-sonnet-4-6`, `claude-haiku-4-5`), **Google Gemini** (`gemini-2.5-flash`), and **OpenAI**.
- Enforces structured JSON output via `invoke_structured()`.
- Catches malformed outputs with `LLMParseError` and enables automated retry / fallback logic so that LLM failures never crash the orchestration graph.
