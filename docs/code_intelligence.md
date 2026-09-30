# Code Intelligence Subsystem

## 1. Motivation: Bridging Code Changes & Runtime Failures

Microservice architectures exhibit complex, non-linear failure modes where minor code-level modifications (such as changing a timeout, altering an HTTP client header, or adjusting a deserialization schema) can trigger cascading outages at runtime. 

Traditional chaos engineering frameworks inject faults blind to code changes, treating microservices as black boxes. The **DevOps Recovery Simulator Code Intelligence subsystem** provides the foundational intelligence layer that allows agents and engineers to:
- Discover which symbols and classes exist across the codebase.
- Trace static dependencies and reverse import graphs across services.
- Quantify the blast radius of Git pull requests or commits before chaos experiments are authorized.
- Assist future remediation agents with exact line numbers, code snippets, and structural contexts.

---

## 2. Architecture & Components

The subsystem is located in `src/code_intelligence/` and provides a modular architecture:

```mermaid
flowchart TD
    Consumer["Caller / Agent / CLI / RAG"] --> Service["CodeIntelligenceService<br><i>(Unified Facade)</i>"]

    subgraph ServiceInternals["Subsystem Internals"]
        Service --> BackendSwitch{"Backend Check<br>(Sourcegraph Configured<br>& Reachable?)"}
        
        BackendSwitch -- "Yes" --> SGClient["SourcegraphClient<br><i>(GraphQL / Streaming API)</i>"]
        BackendSwitch -- "No / Error" --> LocalEngine["LocalCodeIntelligence<br><i>(AST + In-Memory Search)</i>"]

        Service --> SymIndex["SymbolIndex<br><i>(AST Symbol Registry)</i>"]
        Service --> DepAnalyzer["DependencyAnalyzer<br><i>(Static Import Graph)</i>"]
        Service --> ImpactAnalyzer["ImpactAnalyzer<br><i>(Change Blast Radius)</i>"]
        Service --> GitAnalyzer["GitAnalyzer<br><i>(Diff & Commit History)</i>"]
        Service --> RepoAnalyzer["RepositoryAnalyzer<br><i>(Structure Discovery)</i>"]
    end

    SGClient -. "Fallback" .-> LocalEngine
    GitAnalyzer --> ImpactAnalyzer
    ImpactAnalyzer --> DepAnalyzer
    ImpactAnalyzer --> SymIndex
```

---

## 3. Local AST Backend: Capabilities & Honesty Contract

The local backend (`src/code_intelligence/local_search.py`, `symbol_index.py`, `dependency_analyzer.py`) runs 100% locally using Python's standard library `ast` module and lightweight file scanning. It requires **no external server, no GPU, and no API keys**.

### What It Does:
- **AST Parsing for Python:** Traverses Abstract Syntax Trees to extract exact definitions of classes, functions, methods, docstrings, signatures, and imports.
- **In-Memory Symbol Index:** Indexes all symbols on service startup for $O(1)$ lookups.
- **Static Import Graph:** Builds directed dependency graphs mapping which files import which modules (`import x`, `from y import z`).
- **Text Match with Multi-File Fallback:** Scans non-Python files (`.json`, `.yaml`, `.js`, `.ts`, `.go`, `.java`) via regex pattern matching.
- **Reference Resolution:** Uses AST `Name` and `Attribute` node matching combined with contextual word-boundary regexes.

### What It Cannot Do (Honesty Contract):
- **No Dynamic Type Resolution:** It does not run a full Language Server Protocol (LSP) or type-checker; dynamic runtime dispatch (e.g. `getattr(obj, name)()`) cannot be fully resolved statically.
- **No Semantic Vector Embeddings:** Text search matches exact tokens and identifiers, not semantic embeddings (vector search is introduced in Phase 3).
- **Python-Biased AST:** Non-Python files receive regex-based text search with appropriately discounted confidence ($0.50$ vs $0.85+$ for AST-verified symbols).

---

## 4. Sourcegraph Adapter & Fallback Strategy

The Sourcegraph adapter (`src/code_intelligence/sourcegraph_client.py`) provides an optional external backend for enterprise repositories indexed on a Sourcegraph instance:
- **Streaming Search Endpoint:** Uses `/.api/search/stream` (Sourcegraph V3 protocol) for high-performance code queries.
- **GraphQL Endpoint:** Uses `/.api/graphql` for symbol, blob, and reference metadata.
- **Graceful Fallback:** If `SOURCEGRAPH_ENABLED=false`, or if the network ping fails, or if a query errors at runtime, `CodeIntelligenceService` automatically catches the failure and falls back to `LocalCodeIntelligence`.
- **Source Attribution:** Every result model explicitly sets `source="sourcegraph"` or `source="local"`.

---

## 5. Git Change-Impact Analysis Pipeline

The blast-radius calculator traces changes through 5 sequential stages:

```mermaid
flowchart LR
    Diff["1. Git Diff<br>(base_ref vs HEAD)"] --> Syms["2. Changed Symbols<br>(AST / Regex)"]
    Syms --> Direct["3. Direct Dependents<br>(Reverse Import Graph)"]
    Direct --> Trans["4. Transitive Dependents<br>(BFS Depth <= 4)"]
    Trans --> Svcs["5. Inferred Services<br>(Directory Mapping)"]
```

Example result from `src/code_intelligence/impact_analyzer.py`:
- **Changed Files:** `['src/code_intelligence/dependency_analyzer.py']`
- **Changed Symbols:** `['DependencyAnalyzer', 'get_dependents', 'get_transitive_dependents']`
- **Affected Files:** `['src/code_intelligence/impact_analyzer.py', 'src/code_intelligence/service.py', 'tests/test_dependency_analyzer.py']`
- **Affected Services:** `['code_intelligence', 'tests']`
- **Confidence Score:** $0.85$

---

## 6. Public API Reference

### `CodeIntelligenceService` (`src/code_intelligence/service.py`)

```python
class CodeIntelligenceService:
    def __init__(self, config: Optional[CodeIntelligenceConfig] = None) -> None: ...

    @property
    def backend(self) -> str:
        """Returns 'sourcegraph' or 'local'."""

    def search_code(
        self, query: str, file_pattern: Optional[str] = None, limit: int = 20
    ) -> List[CodeSearchResult]:
        """Search repository source files for code snippet matches."""

    def find_symbol(self, name: str) -> List[SymbolInfo]:
        """Look up a code symbol (class/function/method) by exact name."""

    def find_symbols(self, query: str, kind: Optional[str] = None) -> List[SymbolInfo]:
        """Substring symbol lookup with optional kind filter ('class', 'function', etc.)."""

    def find_references(self, symbol_name: str) -> List[ReferenceInfo]:
        """Find occurrences and usages of symbol across repository."""

    def get_file_context(
        self, file_path: str, start_line: int = 1, end_line: Optional[int] = None
    ) -> str:
        """Extract a slice of lines from a source file."""

    def get_file(self, file_path: str) -> str:
        """Retrieve complete file text."""

    def analyze_dependencies(self, file_path: str) -> List[DependencyInfo]:
        """Extract import relationships for a file."""

    def build_dependency_graph(self) -> Dict[str, List[str]]:
        """Return complete map of {file: [imported_modules]}."""

    def analyze_change_impact(
        self, changed_files: Optional[List[str]] = None, base_ref: Optional[str] = None
    ) -> ImpactAnalysis:
        """Calculate blast radius and affected files/services."""

    def analyze_repository(self) -> RepositorySummary:
        """Return structural repository overview."""
```

---

## 7. Configuration Reference

All settings match the frozen dataclass pattern in `src/code_intelligence/config.py`:

| Environment Variable | Default | Description |
|---|---|---|
| `SOURCEGRAPH_ENABLED` | `false` | Enable Sourcegraph backend (`true`/`false`) |
| `SOURCEGRAPH_URL` | `""` | Sourcegraph instance endpoint (e.g. `https://sourcegraph.com`) |
| `SOURCEGRAPH_TOKEN` | `""` | Personal access token (never logged or exposed) |
| `SOURCEGRAPH_REPOSITORY` | `""` | Sourcegraph repository slug (e.g. `github.com/org/repo`) |
| `SOURCEGRAPH_TIMEOUT` | `10` | HTTP request timeout in seconds |
| `CI_REPO_ROOT` | `.` | Root directory of the repository to index |
| `CI_INDEX_ON_STARTUP` | `true` | Precompute AST symbol index on service instantiation |
| `CI_MAX_FILE_SIZE_KB` | `512` | Maximum file size in KB to parse / search |

---

## 8. Usage Examples

### CLI Interface
```bash
# Code search
python main.py code search "SentinelAgent" --limit 5

# Symbol definition lookup
python main.py code symbol "AdversaryAgent"

# Cross-reference search
python main.py code refs "SentinelAgent"

# Static import dependencies
python main.py code deps "src/agents/sentinel.py"

# Git change impact analysis
python main.py code impact
```

### Python API
```python
from src.code_intelligence import CodeIntelligenceService

service = CodeIntelligenceService()

# 1. Search code
results = service.search_code("SentinelAgent")
for r in results:
    print(f"{r.file_path}:{r.line_start} -> {r.snippet}")

# 2. Lookup symbol
symbols = service.find_symbol("SentinelAgent")
for s in symbols:
    print(f"Found {s.kind} in {s.file_path}:{s.line_start}")

# 3. Analyze change blast radius
impact = service.analyze_change_impact(changed_files=["src/agents/sentinel.py"])
print("Affected files:", impact.affected_files)
print("Affected services:", impact.affected_services)
```

---

## 9. Future Integration: Phase 3 RAG Pipeline

In Phase 3, the RAG subsystem will consume this layer directly:
1. `RepositoryAnalyzer` identifies source chunks.
2. `SymbolIndex` provides symbol anchors and docstrings to enrich vector chunk metadata.
3. `DependencyAnalyzer` adds graph-relational edges to vector search results, enabling hybrid retrieval (dense embeddings + AST dependency graph traversal).
