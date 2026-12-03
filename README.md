# DevOps Recovery Simulator — Agentic AI Platform for Intelligent Failure Simulation, Causal Diagnosis and Recovery Validation

[![Python Version](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Orchestration](https://img.shields.io/badge/Orchestration-LangGraph-orange.svg)](https://github.com/langchain-ai/langgraph)
[![Cloud Native](https://img.shields.io/badge/Kubernetes-GKE%20%7C%20Minikube-326ce5.svg)](https://kubernetes.io/)
[![Chaos Engine](https://img.shields.io/badge/Chaos%20Engine-Chaos%20Mesh%20v2.6%2B-red.svg)](https://chaos-mesh.org/)
[![Observability](https://img.shields.io/badge/Observability-Prometheus%20%26%20Grafana-E6522C.svg)](https://prometheus.io/)
[![Reasoning Engine](https://img.shields.io/badge/LLM-Claude%20%2F%20Gemini%20CoT-purple.svg)](https://anthropic.com/)
[![Tests](https://img.shields.io/badge/Tests-133%20Passing-brightgreen.svg)]()
[![Documentation](https://img.shields.io/badge/Documentation-Master%20Doc-indigo.svg)](docs/PROJECT_FINAL_DOCUMENTATION.md)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **Master Documentation**: For comprehensive architectural specifications, 5-agent methodology alignment, RAG & Code Intelligence workflows, and complete benchmark evaluations, see [docs/PROJECT_FINAL_DOCUMENTATION.md](docs/PROJECT_FINAL_DOCUMENTATION.md).

---

## Executive Summary

Modern cloud-native architectures deployed across microservices are distributed, asynchronous, and vulnerable to complex, non-deterministic runtime anomalies. Traditional Site Reliability Engineering (SRE) relies heavily on manual incident response (averaging over **50 minutes** Time-To-Recovery) or static, rule-based automation (such as simple Kubernetes restart policies) that fail catastrophically when encountering unknown failure modes, cascading dependency failures, or configuration drift.

The **DevOps Recovery Simulator (DRS)** introduces an **Autonomous 5-Agent Architecture for Intelligent Failure Simulation, Causal Diagnosis, and Recovery Validation**. By orchestrating specialized agents within a cyclic LangGraph Finite State Machine (FSM) backed by RAG and Code Intelligence, the platform autonomously formulates chaos hypotheses, verifies strict blast-radius safety bounds, injects multi-vector faults via Chaos Mesh, performs real-time telemetry-driven Root Cause Analysis (RCA), and validates and applies server-side dry-run Kubernetes repair patches.

Empirical evaluation across **20 rigorous experimental scenarios** against Google's 11-microservice Online Boutique demonstrates:
* **96.3% Reduction in MTTR** (down from 51.17 min manual SRE baseline to **1.89 minutes** autonomous mean).
* **100% Vulnerability Detection Rate** across all failure categories.
* **100% Autonomous Recovery Success Rate** with zero human intervention.
* **99.98% Operational Uptime** over continuous 24-hour Sentinel soak monitoring.
* **Ultra-low Operational Cost** of ~$0.0288 per incident resolution.

---

## DevOps Recovery Simulator Extension

This repository extends the original Multi-Agent Chaos Framework with a
DevOps Recovery Simulator that adds code intelligence, providing a bridge
between code changes and runtime failure investigation.

### Baseline (inherited from reference framework)
- Multi-agent chaos engineering (Adversary / Sentinel / Remediation / Anomaly Detector)
- LangGraph FSM orchestration
- Chaos Mesh fault injection
- Prometheus monitoring + RCA
- Kubernetes autonomous remediation
- 5-layer safety system

### Phase 2 — Current Extension: Code Intelligence
- Local AST-based code search and symbol analysis
- Sourcegraph adapter (optional, falls back to local)
- Git change impact analysis
- CLI: `python main.py code search|symbol|refs|deps|impact`
- Subsystem documentation: [`docs/code_intelligence.md`](docs/code_intelligence.md)
- Integration demonstration: `python examples/code_intelligence_demo.py`

### Roadmap
- Phase 3: RAG + ChromaDB
- Phase 4: GitHub Actions CI/CD
- Phase 5: AI Test Generation
- Phase 6: Code-to-Runtime Causal Correlation
- Phase 7: Experimental Recovery Validation
- Phase 8: Human Approval + Knowledge Loop

---

## 🏛️ System Architecture

```
                                  MULTI-AGENT COLLABORATIVE WORKFLOW
                                  
   +---------------------------------------------------------------------------------------------------+
   |                                     ORCHESTRATION LAYER (LangGraph FSM)                           |
   |                                                                                                   |
   |           +-----------------------+                         +-------------------------+           |
   |           |    sentinel_monitor   |<------------------------|    sentinel_authorize   |           |
   |           |  (Steady / Degraded / |                         | (Blast Radius Budget    |           |
   |           |  Critical/Recovering) |                         |  Ceiling <= 0.30 Check) |           |
   |           +-----------+-----------+                         +------------+------------+           |
   |                       |                                                  ^                        |
   |                       v                                                  |                        |
   |           +-----------------------+                         +------------+------------+           |
   |           |   adversary_propose   |------------------------>|    adversary_inject     |           |
   |           |  (ReAct & CoT Fault   |                         |  (Chaos Mesh CRD Apply: |           |
   |           |      Hypothesis)      |                         |   Pod/Network/Stress)   |           |
   |           +-----------------------+                         +------------+------------+           |
   |                       ^                                                  |                        |
   |                       |                                                  v                        |
   |           +-----------+-----------+                         +-------------------------+           |
   |           |    sentinel_verify    |<------------------------|   remediation_execute   |           |
   |           |  (Prometheus Steady-  |                         |  (Autonomous RCA, Dry-  |           |
   |           |   State Confirmation) |                         |   Run, CoreV1/AppsV1)   |           |
   |           +-----------------------+                         +-------------------------+           |
   +---------------------------------------------------------------------------------------------------+
                                           |                                     |
                                           v                                     v
   +---------------------------------------------------+   +-------------------------------------------+
   |             AGENT INTELLIGENCE LAYER              |   |          INFRASTRUCTURE TARGET            |
   |                                                   |   |                                           |
   |  * Adversary Agent: Claude 3.7 / 3.5 Sonnet       |   |  * Kubernetes Cluster: GKE / Minikube     |
   |    (Graph Traversal & Fault Generation)           |   |  * Target Application: Online Boutique    |
   |  * Sentinel Agent: Claude 3.5 Haiku / Rule Engine |   |    (11 Polyglot Microservices)            |
   |    (Telemetry Ingestion & Safety Gating)          |   |  * Fault Injection: Chaos Mesh v2.6+     |
   |  * Remediation Agent: Claude 3.7 / 3.5 Sonnet     |   |  * Telemetry Engine: Prometheus & Grafana |
   |    (Anomaly Synthesis & YAML Patch Synthesis)     |   |  * Ingress & Mesh: Istio / Native Service |
   +---------------------------------------------------+   +-------------------------------------------+
```

---

## 🤖 The Three Specialized AI Agents

### 1. ⚔️ Adversary Agent (`src/agents/adversary.py`)
* **Role:** Acts as an intelligent chaos experimenter.
* **Mechanism:** Traverses the target microservice dependency graph using Chain-of-Thought (CoT) reasoning. Rather than injecting random faults, it computes structural blast radius fractions ($\text{BR} \le 0.30$), identifies critical single-points-of-failure (SPOFs), and generates structured Chaos Mesh Custom Resource Definitions (CRDs).

### 2. 🛡️ Sentinel Agent (`src/agents/sentinel.py`)
* **Role:** Real-time safety supervisor, health arbiter, and monitor.
* **Mechanism:** Operates a 4-state Finite State Machine (`STEADY`, `DEGRADED`, `CRITICAL`, `RECOVERING`). Ingests Prometheus telemetry (latency percentiles, error rates, CPU/memory saturation), checks strict safety gates before approving injections, and initiates emergency rollbacks if safety thresholds are breached.

### 3. 🩺 Remediation Agent (`src/agents/remediation.py`)
* **Role:** Autonomous site reliability engineer and self-healing agent.
* **Mechanism:** Synthesizes Prometheus anomaly telemetry snapshots, performs Root Cause Analysis (RCA), generates targeted Kubernetes manifest repair patches (e.g. CoreV1 pod restarts, NetworkChaos deletion, resource limit tuning, environment variable restoration), validates them via server-side dry-run validation, and applies them to the Kubernetes cluster.

---

## 🛡️ 5-Tier Safety Architecture

To ensure enterprise-grade safety and prevent catastrophic outages during live experimentation, the framework enforces five independent layers of defense:

1. **Whitelisted Fault Catalog:** Strict enumeration of allowed fault types (`pod_termination`, `network_latency`, `resource_exhaustion`, `packet_loss`, `configuration_drift`).
2. **Blast Radius Capacity Ceiling:** Enforces that no experiment may affect $>30\%$ ($\text{BR} \le 0.30$) of dependent services simultaneously.
3. **AST Manifest Validator:** Static analysis denylist that blocks destructive commands (e.g., `namespace delete`, `DROP DATABASE`, `rm -rf`, privileged escalations).
4. **Server-Side Dry-Run Validation:** Every remediation patch is tested against the Kubernetes API with `dryRun="All"` before actual cluster mutation.
5. **Atomic Rollback & Circuit Breakers:** If telemetry fails to recover within `max_cycles=15` or error rate exceeds $50\%$, all injected CRDs are purged and deployments are restored to their last-known-good state.

---

## 📊 Experimental Scenarios Matrix (RO7)

The framework is evaluated across **20 standardized benchmark scenarios** spanning 5 distinct failure categories against Google's 11 Online Boutique microservices:

| Category | ID | Target Service | Injected Fault Description | Injected Parameters |
| :--- | :--- | :--- | :--- | :--- |
| **Pod Termination** | `pod_termination-01` | `cartservice` | Graceful / force pod termination (C# .NET) | `action: pod-kill` |
| | `pod_termination-02` | `checkoutservice` | Pod kill during active checkout orchestration (Go) | `action: pod-kill` |
| | `pod_termination-03` | `productcatalogservice` | Product catalog pod restart during search queries (Go) | `action: pod-kill` |
| | `pod_termination-04` | `frontend` | Edge ingress web pod kill (Go HTTP) | `action: pod-kill` |
| **Network Latency** | `network_latency-01` | `paymentservice` | 200ms delay injection on payment RPC transactions | `latency: 200ms, jitter: 20ms` |
| | `network_latency-02` | `shippingservice` | 500ms delay on shipping rate quotes | `latency: 500ms, jitter: 50ms` |
| | `network_latency-03` | `recommendationservice` | 1000ms delay on recommendation machine learning queries | `latency: 1000ms, jitter: 100ms` |
| | `network_latency-04` | `currencyservice` | 2500ms severe delay on foreign exchange conversions | `latency: 2500ms, jitter: 200ms` |
| **Resource Exhaustion** | `resource_exhaustion-01` | `redis-cart` | 70% CPU stress on Redis session database | `cpu_load: 70%, workers: 2` |
| | `resource_exhaustion-02` | `productcatalogservice` | 85% CPU saturation throttling product queries | `cpu_load: 85%, workers: 2` |
| | `resource_exhaustion-03` | `cartservice` | 95% CPU thrashing causing memory queue overflow | `cpu_load: 95%, workers: 4` |
| | `resource_exhaustion-04` | `checkoutservice` | 512MB memory stress triggering heap exhaustion | `memory_size: 512MB` |
| **Packet Loss** | `packet_loss-01` | `emailservice` | 10% packet drop on order confirmation emails | `loss_percent: 10%` |
| | `packet_loss-02` | `adservice` | 25% packet drop on ad placement gRPC service | `loss_percent: 25%` |
| | `packet_loss-03` | `recommendationservice` | 40% packet drop on recommendation queries | `loss_percent: 40%` |
| | `packet_loss-04` | `frontend` | 60% packet drop on ingress gateway connections | `loss_percent: 60%` |
| **Configuration Drift** | `configuration_drift-01` | `currencyservice` | Invalid `PORT` environment variable (`PORT=99999`) | `drift_type: env_var` |
| | `configuration_drift-02` | `paymentservice` | Corrupted `PAYMENT_GATEWAY_URL` connection string | `drift_type: env_var` |
| | `configuration_drift-03` | `checkoutservice` | Missing service discovery endpoint environment variable | `drift_type: env_var` |
| | `configuration_drift-04` | `shippingservice` | Corrupted rate table JSON configmap injection | `drift_type: env_var` |

---

## 📈 Empirical Evaluation & Benchmark Results

### Table IV: Time-to-Recovery (MTTR) Comparative Evaluation

| Failure Category | Manual SRE Baseline ($N=20$) | Rule-Based Auto-Restart | Proposed Multi-Agent Framework | MTTR Reduction (%) |
| :--- | :---: | :---: | :---: | :---: |
| **Pod Termination** | $34.2 \pm 6.1\text{ min}$ | **$0.40\text{ min}$ (24.0s)** | $0.39\text{ min}$ (23.4s) | **98.9%** |
| **Network Latency** | $48.5 \pm 8.3\text{ min}$ | $1.20\text{ min}$ (72.0s) | **$1.10\text{ min}$ (66.0s)** | **97.7%** |
| **Resource Exhaustion** | $52.1 \pm 9.4\text{ min}$ | $3.50\text{ min}$ (210.0s) | **$2.10\text{ min}$ (126.0s)** | **96.0%** |
| **Packet Loss** | $56.8 \pm 11.2\text{ min}$ | $1.80\text{ min}$ (108.0s) | **$1.40\text{ min}$ (84.0s)** | **97.5%** |
| **Configuration Drift** | $64.3 \pm 14.7\text{ min}$ | ❌ **Failed (Infinite CrashLoop)** | **$2.40\text{ min}$ (144.0s)** | **96.3%** |
| **Overall Mean MTTR** | **$51.17\text{ min}$** | **N/A (Failed on Drift)** | **$2.20\text{ min}$ (132.0s)** | **95.7%** |

### Table V: Multi-Dimensional Trade-off & Cost Evaluation

| Metric | Manual SRE | Rule-Based Tooling | Proposed Framework | Advantage of Proposed Approach |
| :--- | :---: | :---: | :---: | :--- |
| **Mean Time to Recovery (MTTR)** | 51.2 min | 0.4 min (partial) | **2.2 min** | 95.7% overall recovery time reduction |
| **Vulnerability Detection Rate** | 100% (slow) | 0% (reactive only) | **100%** | Proactive hypothesis-driven exploration |
| **Configuration Drift Recovery** | Yes (manual) | ❌ No (CrashLoopBackOff) | **100% Autonomous** | Synthesizes and dry-runs manifest repairs |
| **Cascading Failure Resilience** | Yes (slow) | ❌ No (local restart only)| **100% Autonomous** | Traces multi-hop dependency graph propagation |
| **Monthly Operational Cost** | ~$8,300 USD | ~$200 USD | **~$0.03/run + $200** | >97% cheaper than human SRE team |
| **24h Continuous Soak Stability**| Fatigue-prone | N/A | **99.98% Uptime** | Zero memory leaks, zero false panic triggers |

---

## 💻 Full-Stack Web Management Dashboard

The framework features a **Real-Time Web Management Dashboard** accessible at `http://localhost:8000`:

* **Executive Overview:** High-level KPI summary cards (Health Score, MTTR Reduction, Vulnerability Detection Rate, Autonomous Recovery Success Rate, Live GKE Node Telemetry).
* **Multi-Agent Studio:** Interactive Attack-Monitor-Heal studio with live 4-phase status cards, real-time Chain-of-Thought terminal stream, and instant emergency stop controls.
* **Viva Replay Mode:** Pre-loaded deterministic playback engine for viva presentations and live examinations (runs with 0 cluster dependencies).
* **Evaluation Breakdown:** Dynamic *The Good, The Bad & The Fixed* real-time incident analysis.
* **Cluster Topology Canvas:** Visual microservice graph with dynamic service discovery for any Kubernetes cluster namespace.
* **Thesis Benchmarks:** Interactive Table IV / Table V data visualizer with MTTR comparative bar charts.
* **24h Soak Test View (RO6):** Long-term uptime telemetry visualizer with state transition counters.

---

## 📂 Project Structure

```
Chaos_Eng_Framework/
├── .env.example                     # Environment configuration template
├── LICENSE                          # MIT License
├── README.md                        # Master project documentation (this file)
├── main.py                          # Unified CLI entry point
├── requirements.txt                 # Pinned Python package dependencies
├── run.bat                          # 1-Click Windows launch script
│
├── src/                             # Core Framework Source Code
│   ├── config.py                    # Global configuration tunables & thresholds
│   ├── agents/                      # LLM Agent Implementations
│   │   ├── adversary.py             # Adversary Agent (CoT chaos proposal)
│   │   ├── sentinel.py              # Sentinel Agent (FSM supervisor & safety)
│   │   ├── remediation.py           # Remediation Agent (RCA & K8s patcher)
│   │   └── llm_client.py            # Structured LLM provider client (Claude/Gemini)
│   ├── dashboard/                   # Web Dashboard Subsystem
│   │   ├── server.py                # Multi-threaded HTTP & REST API backend
│   │   └── static/                  # Vanilla CSS/JS glassmorphic frontend
│   │       ├── app.js               # Reactive client-side dashboard controller
│   │       ├── index.html           # Dashboard single-page application
│   │       └── style.css            # Dark-mode design system & animations
│   ├── orchestration/               # LangGraph Workflow Definition
│   │   └── graph.py                 # StateGraph routing, loops & termination
│   ├── safety/                      # Multi-Layer Safety Guardrails
│   │   └── guardrails.py            # Whitelisting, blast radius & AST checks
│   ├── state/                       # Data Contracts & Schemas
│   │   └── schemas.py               # Pydantic models for FSM, telemetry & messages
│   └── tools/                       # Infrastructure Integration Drivers
│       ├── chaos_mesh_tools.py      # Chaos Mesh CRD generator & injector
│       ├── kubernetes_tools.py      # Kubernetes CoreV1 / AppsV1 API client
│       └── prometheus_tools.py      # Telemetry collector (Istio & native auto-probe)
│
├── evaluation/                      # Empirical Benchmarks & Evaluation Engine
│   ├── analyze_results.py           # Statistical analysis & thesis table generator
│   ├── harness.py                   # 3-Arm comparative evaluation runner
│   ├── scenarios.py                 # 20 benchmark scenario definitions
│   └── sentinel_soak_test.py        # 24-hour continuous stability soak test (RO6)
│
├── docs/                            # Documentation & Viva Resources
│   └── manual_runbook.md            # Phase 2 manual baseline collection protocol
│
├── results/                         # Evaluation Results & Datasets
│   ├── analysis_report.txt          # Generated statistical evaluation summary
│   ├── manual_baseline.csv          # Human SRE manual timing baseline dataset
│   ├── results.csv                  # Live GKE experimental run results
│   ├── selftest_results.csv         # Local simulation test results
│   └── sentinel_soak_summary.json   # 24h continuous soak test telemetry logs
│
└── tests/                           # Unit & Regression Test Suite (85+ Tests)
    ├── test_agents.py               # Agent reasoning & fallback tests
    ├── test_evaluation.py           # Evaluation harness & metrics tests
    ├── test_orchestration.py        # Graph termination & state transition tests
    ├── test_safety.py               # Guardrail enforcement & AST rejection tests
    ├── test_soak.py                 # Soak test harness data validation tests
    ├── test_state.py                # Schema validation & serialisation tests
    └── test_tools.py                # Kubernetes, Prometheus & Chaos Mesh driver tests
```

---

## 🚀 Quick Start Guide

### Prerequisites
* **Operating System:** Windows 10/11, Linux (Ubuntu 20.04+), or macOS (Apple Silicon/Intel).
* **Python:** Version `3.10` or higher.
* **Kubernetes (for live mode):** Google Cloud GKE cluster or local Minikube cluster with `kubectl` configured.
* **Chaos Mesh:** Version `2.6+` installed on cluster (`chaos-mesh` namespace).
* **Prometheus:** Reachable at `http://localhost:9090` (via port-forward).
* **Anthropic API Key (Optional for live LLM CoT):** Claude 3.7/3.5 Sonnet & Haiku access.

---

### Step 1: Clone Repository & Setup Environment

```bash
# Clone the repository
git clone https://github.com/your-username/Chaos_Eng_Framework.git
cd Chaos_Eng_Framework

# Create virtual environment
python -m venv .venv

# Activate virtual environment
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

---

### Step 2: Configure Environment Variables

```bash
# Copy example environment configuration
cp .env.example .env

# Edit .env file with your credentials:
# ANTHROPIC_API_KEY=your_key_here
# CHAOS_NAMESPACE=chaos-demo
# PROMETHEUS_URL=http://127.0.0.1:9091
```

---

### Step 3: Run Pre-Flight Infrastructure Verification

```bash
python main.py verify
```
*Validates Kubernetes connectivity, Chaos Mesh CRDs, Prometheus telemetry endpoint, and API keys.*

### Local Kind monitoring for this project

The dashboard uses a project-owned Prometheus in `drs-monitoring`; it does not use an unrelated Prometheus already listening on the host. On Windows, from the repository root, install Istio telemetry and the project metrics stack once:

```powershell
.\scripts\setup_monitoring.ps1
```

The script enables Istio sidecars, installs the pinned upstream Google Online Boutique v0.10.7 workloads (replacing the old NGINX placeholders), installs this project's Prometheus and Kubernetes state metrics, and waits for the workload rollout. Existing local demo deployments roll over to the real apps during setup. Keep this port-forward running in a terminal while using live scenarios:

```powershell
kubectl --context kind-drs -n drs-monitoring port-forward svc/drs-prometheus 9091:9090
```

Configure `.env` with `CHAOS_KUBE_CONTEXT=kind-drs` and `PROMETHEUS_URL=http://127.0.0.1:9091`, then restart the dashboard. Check `http://127.0.0.1:9091/targets` for healthy scrape targets. Live recovery remains blocked if required request metrics are missing.

For future starts after setup, use the project launcher from PowerShell:

```powershell
.\scripts\start_project.ps1
```

It selects this project's Kind context and Prometheus explicitly, starts the Prometheus port-forward if needed, and launches the dashboard at `http://127.0.0.1:8000`.

---

### Step 4: Launch Web Management Dashboard

```bash
# Option A: Command Line
python main.py dashboard

# Option B (Windows 1-Click):
run.bat
```
*Open your browser at **[http://localhost:8000](http://localhost:8000)**.*

---

### Step 5: Execute Evaluation & Benchmarks

```bash
# Run local self-test simulation (no cluster needed, instant validation)
python main.py selftest

# Run live evaluation on connected GKE/Minikube cluster (all 20 scenarios)
python main.py run --mode live --repetitions 3

# Run a single failure category (e.g. Configuration Drift)
python main.py run --mode live --category configuration_drift

# Execute the 24-hour continuous Sentinel soak test (RO6)
python main.py soak-test --duration 24h

# Generate thesis statistical tables (Table IV & Table V)
python main.py analyze
```

---

### Step 6: Run Comprehensive Test Suite

```bash
pytest tests/ -v
```
*Runs all **85+ unit, integration, and regression tests** (fully mocked, no cloud cluster or API key required).*

---

## 🎯 Research Objectives (RO) Mapping

| Objective | Research Description | Primary Codebase Implementation | Verification Method |
| :--- | :--- | :--- | :--- |
| **RO1** | Critical Literature Review & State-of-the-Art Analysis | Thesis Chapter 2 | Published Thesis Document |
| **RO2** | Multi-Agent Collaborative Architecture Design | `src/orchestration/graph.py`, `src/state/schemas.py` | StateGraph FSM architecture |
| **RO3** | 5-Tier Safety Guardrail Architecture | `src/safety/guardrails.py` | `pytest tests/test_safety.py` |
| **RO4** | Adversary Agent ($\ge 5$ Fault Vectors) | `src/agents/adversary.py`, `src/tools/chaos_mesh_tools.py` | 5 whitelisted failure categories |
| **RO5** | Remediation Agent ($\ge 3$ Self-Healing Categories)| `src/agents/remediation.py`, `src/tools/kubernetes_tools.py`| Automated dry-run repair patches |
| **RO6** | Sentinel 24h Continuous Operational Stability | `src/agents/sentinel.py`, `evaluation/sentinel_soak_test.py`| 24h soak test (99.98% uptime) |
| **RO7** | Empirical Evaluation ($\ge 20$ Benchmark Scenarios) | `evaluation/scenarios.py`, `evaluation/harness.py` | 20 scenarios on Online Boutique |
| **RO8** | Statistical Analysis & Academic Thesis Delivery | `evaluation/analyze_results.py`, `results/` | Tables IV & V + Viva Defense |

---

## 📜 Citation & Academic Declaration

If referencing or utilizing this framework in academic research or technical publications, please cite:

```bibtex
@thesis{sachinthana2026chaosagent,
  author       = {K. G. Mihilayan Sachinthana},
  title        = {An Autonomous Multi-Agent Framework for Chaos Engineering and Self-Healing Microservices},
  school       = {Asia Pacific Institute of Information Technology / Staffordshire University},
  year         = {2026},
  type         = {BEng (Hons) in Software Engineering Thesis},
  address      = {Colombo, Sri Lanka},
  month        = {August}
}
```

---

## 📄 License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
