# DevOps Recovery Simulator: Extension Architecture & Roadmap

## 1. System Vision & Objective

The **DevOps Recovery Simulator** bridges the gap between software code changes (commits, pull requests, dependencies) and autonomous runtime microservice recovery. Traditional chaos engineering tools inject faults arbitrarily into runtime environments without understanding the code underlying those services. Conversely, static code analysis tools cannot observe runtime failure dynamics.

This platform bridges both worlds:
1. **Code Intelligence** models the static structure, symbols, imports, and Git diffs of microservice repositories.
2. **Multi-Agent Chaos Engine** simulates failures, monitors degradation, and tests recovery mechanisms.
3. **Future Causal Layers** will map code-level changes directly to runtime blast radiuses and automate safe rollbacks and patches.

---

## 2. End-to-End System Pipeline

```mermaid
flowchart TD
    Dev["Developer"] --> Git["Git Commit / Diff"]

    Git --> CI["Code Intelligence Subsystem<br><b>[Implemented: Phase 2]</b>"]
    Git --> CICD["CI/CD Pipeline Integration<br>[Phase 4]"]

    CI --> RAG["RAG & Knowledge Retrieval<br>[Phase 3]"]
    CICD --> RAG

    RAG --> Engine["Multi-Agent Autonomous Engine<br><b>[Baseline: Implemented]</b>"]

    Engine --> Adv["Adversary Agent"]
    Engine --> Sent["Sentinel Agent"]
    Engine --> Inv["Investigator Agent<br>[Phase 6]"]

    Adv --> Sim["Chaos Mesh Simulation<br><b>[Baseline: Implemented]</b>"]
    Sent --> Obs["Prometheus Observability<br><b>[Baseline: Implemented]</b>"]

    Sim & Obs --> Corr["Code-Runtime Causal Correlation<br>[Phase 6]"]

    Corr --> Planner["Recovery Planner<br>[Phase 7]"]
    Planner --> ExpVal["Experimental Recovery Validation<br>[Phase 7]"]
    ExpVal --> Approval["Human Approval Gate<br>[Phase 8]"]
    Approval --> Rem["Remediation & Patch Application<br><b>[Baseline: Implemented]</b>"]
    Rem --> KUpdate["Knowledge Base Auto-Update<br>[Phase 8]"]
```

---

## 3. Phased Implementation Roadmap

| Phase | Subsystem | Scope & Status |
|---|---|---|
| **Phase 0** | **Baseline Verification** | **COMPLETE:** Workspace inspection, `.venv` setup, dependency verification, 101/101 baseline tests passing, selftest verified, `baseline_report.md` created. |
| **Phase 1** | **Architecture Documentation** | **COMPLETE:** Documentation of 7-node LangGraph FSM, 4 agents, 5 safety layers, component inventory, extension roadmap, regression test harness (`test_baseline_regression.py`). |
| **Phase 2** | **Code Intelligence Subsystem** | **COMPLETE:** `src/code_intelligence/` module, local AST search, symbol index, dependency graph, change-impact analysis, Sourcegraph GraphQL adapter, CLI subcommands, 32 unit/integration tests, demo script. |
| **Phase 3** | **RAG & Vector Retrieval** | *Planned (Future):* ChromaDB / FAISS integration, codebase embeddings, context retrieval for Remediation RCA. |
| **Phase 4** | **CI/CD Integration** | *Planned (Future):* GitHub Actions workflows, pre-merge chaos simulations, automated deployment gates. |
| **Phase 5** | **AI Test Generation** | *Planned (Future):* Automated chaos scenario generation derived from code diffs and PR analysis. |
| **Phase 6** | **Code-Runtime Causal Correlation** | *Planned (Future):* Cross-referencing Git commit graphs with Prometheus anomaly timestamps to identify regression-inducing code commits. |
| **Phase 7** | **Experimental Recovery Validation** | *Planned (Future):* Multi-strategy recovery planner with empirical scoring across canary and staging clusters. |
| **Phase 8** | **Human Approval & Knowledge Loop** | *Planned (Future):* Interactive human approval dashboard and automated post-mortem knowledge base updates. |

---

## 4. Phase 2 Architecture: Code Intelligence Subsystem

The Phase 2 extension provides a standalone, decoupled Code Intelligence layer consumed through `CodeIntelligenceService`:

```mermaid
classDiagram
    class CodeIntelligenceService {
        +backend: str
        +symbol_index: SymbolIndex
        +dependency_analyzer: DependencyAnalyzer
        +git_analyzer: GitAnalyzer
        +repository_analyzer: RepositoryAnalyzer
        +search_code(query, file_pattern, limit)
        +find_symbol(name)
        +find_symbols(query, kind)
        +find_references(symbol_name)
        +get_file_context(file_path, start_line, end_line)
        +get_file(file_path)
        +analyze_dependencies(file_path)
        +build_dependency_graph()
        +analyze_change_impact(changed_files, base_ref)
        +analyze_repository()
    }

    class LocalCodeIntelligence {
        +search_code(query, file_pattern, limit)
        +find_references(symbol_name)
        +get_file_context(file_path, start_line, end_line)
    }

    class SymbolIndex {
        +build(repo_root)
        +find_symbol(name)
        +find_symbols(query, kind)
        +get_file_symbols(file_path)
        +is_stale(file_path)
        +invalidate(file_path)
    }

    class DependencyAnalyzer {
        +analyze_file(file_path)
        +build_dependency_graph()
        +get_dependents(module_name)
        +get_transitive_dependents(module_name)
    }

    class ImpactAnalyzer {
        +analyze_impact(changed_files, symbol_index, dep_analyzer)
    }

    class GitAnalyzer {
        +is_git_repo()
        +get_current_commit()
        +get_changed_files(base_ref)
        +get_diff(base_ref)
        +get_changed_symbols(base_ref)
        +analyze_change_impact(base_ref)
    }

    class SourcegraphClient {
        +is_available()
        +search(query, limit)
        +get_file(file_path)
        +find_references(symbol)
        +repository_metadata()
    }

    CodeIntelligenceService --> LocalCodeIntelligence
    CodeIntelligenceService --> SymbolIndex
    CodeIntelligenceService --> DependencyAnalyzer
    CodeIntelligenceService --> ImpactAnalyzer
    CodeIntelligenceService --> GitAnalyzer
    CodeIntelligenceService --> SourcegraphClient
```

### Decoupling & Transparency Guarantee
Every model returned to consumers carries `source="local"` or `source="sourcegraph"`, along with explicit confidence metrics. Downstream consumers in Phase 3+ can rely entirely on `CodeIntelligenceService` without coupling to local AST parsers or Sourcegraph APIs.
