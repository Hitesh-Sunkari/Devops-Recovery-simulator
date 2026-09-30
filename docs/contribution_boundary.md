# Contribution Boundary & Attribution

## 1. Upstream Reference Baseline

This project builds directly upon the foundational architecture developed in:
- **Project:** Autonomous Multi-Agent Framework for Chaos Engineering & Self-Healing Microservices
- **Upstream Repository:** `https://github.com/KGMS-Projects/Multi-agent-chaos-framework`
- **License:** MIT License (preserved in full in `LICENSE`)

The upstream repository was preserved in place without rewriting working components.

---

## 2. Boundary Matrix

| System Component | Upstream Baseline (Pre-Existing) | Our Project Contribution (Phase 2) | Future Phases (Not Yet Implemented) |
|---|---|---|---|
| **Multi-Agent Engine** | Adversary, Sentinel, Remediation, Anomaly Detector, and multi-provider LLM client | Unchanged & verified (100% test compatibility) | Investigator Agent (Phase 6), Causal Reasoner |
| **Orchestration** | LangGraph 7-node cyclical FSM | Unchanged & verified | Integration of Code Intelligence hooks into Remediation node (Phase 3/6) |
| **Safety System** | 5-layer guardrails (whitelisting, blast-radius budget, human gate, rollback, manifest validator) | Regression-protected via `test_baseline_regression.py` | Automated policy updates from commit impact (Phase 8) |
| **Infrastructure Tools** | Chaos Mesh CRDs, Kubernetes CoreV1/AppsV1, Prometheus metrics scraper | Unchanged & verified | Service mesh tracing tools, OpenTelemetry collector |
| **Evaluation Harness** | 3-arm benchmark (20 standard + 8 emergent scenarios), soak test, thesis analyzer | Unchanged & verified (20/20 simulated scenarios passing) | Automated scenario synthesis from PR diffs (Phase 5) |
| **Code Intelligence Subsystem** | *None (runtime-only)* | **Fully Implemented (`src/code_intelligence/`):**<br>- `CodeIntelligenceService` facade<br>- `LocalCodeIntelligence` (AST parsing)<br>- `SymbolIndex` (in-memory registry)<br>- `DependencyAnalyzer` (import graphs)<br>- `ImpactAnalyzer` (blast radius)<br>- `GitAnalyzer` (diff/commit parsing)<br>- `SourcegraphClient` (GraphQL adapter)<br>- `RepositoryAnalyzer` (structure summary) | Integration with ChromaDB vector store for semantic code search (Phase 3) |
| **CLI & User Interface** | `main.py` (selftest, run, verify, soak-test, analyze, dashboard) | **Added `main.py code` subparser group:**<br>- `main.py code search`<br>- `main.py code symbol`<br>- `main.py code refs`<br>- `main.py code deps`<br>- `main.py code impact` | Interactive recovery approval UI (Phase 8) |
| **CI/CD Integration** | *None* | *None* | GitHub Actions workflows and pre-merge chaos pipelines (Phase 4) |
| **Testing** | 101 tests across 8 test suites | **Added 32 new tests:**<br>- `test_code_intelligence.py`<br>- `test_local_search.py`<br>- `test_sourcegraph_client.py`<br>- `test_dependency_analyzer.py`<br>- `test_impact_analyzer.py`<br>- `test_git_analyzer.py`<br>- `test_symbol_index.py`<br>- `test_baseline_regression.py`<br>*(Total suite: 133 passing)* | Property-based testing & chaos-driven fuzzing |
| **Documentation & Demos** | Baseline README, thesis paper scripts | Complete Phase 0, 1, 2 architecture documentation, component inventory, runbooks, and `examples/code_intelligence_demo.py` | Full thesis extension chapter and case study results |
