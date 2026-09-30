"""
Code Intelligence Demonstration Script.

Runs end-to-end code intelligence workflows completely offline/locally without
requiring a cluster, Sourcegraph instance, or LLM API keys.

Usage:
    python examples/code_intelligence_demo.py
"""
from __future__ import annotations

import sys
from pathlib import Path

# Ensure project root is in sys.path
repo_root = Path(__file__).resolve().parent.parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.code_intelligence.config import CodeIntelligenceConfig
from src.code_intelligence.service import CodeIntelligenceService


def main() -> None:
    print("================================================================================")
    print("          DEVOPS RECOVERY SIMULATOR - CODE INTELLIGENCE DEMO (PHASE 2)         ")
    print("================================================================================")

    # 1. Initialize CodeIntelligenceService with local backend
    config = CodeIntelligenceConfig(
        sourcegraph_enabled=False,
        repo_root=str(repo_root),
        index_on_startup=True,
    )
    print("\n[Step 1] Initializing CodeIntelligenceService...")
    service = CodeIntelligenceService(config=config)
    print(f"  -> Active Backend : {service.backend}")
    print(f"  -> Indexed Symbols: {service.symbol_index.symbol_count}")

    # 2. Search for 'SentinelAgent'
    query = "SentinelAgent"
    print(f"\n[Step 2] Searching code for query: {query!r}...")
    search_results = service.search_code(query, limit=5)
    print(f"  -> Found {len(search_results)} search match(es):")
    for i, res in enumerate(search_results, 1):
        print(f"     [{i}] {res.file_path}:{res.line_start} (relevance: {res.relevance:.2f}, source: {res.source})")
        print(f"         {res.snippet}")

    # 3. Find the symbol 'SentinelAgent'
    print(f"\n[Step 3] Locating symbol definition: {query!r}...")
    symbols = service.find_symbol(query)
    print(f"  -> Found {len(symbols)} symbol record(s):")
    primary_symbol = None
    for i, sym in enumerate(symbols, 1):
        parent_info = f" (parent: {sym.parent})" if sym.parent else ""
        print(f"     [{i}] {sym.kind} '{sym.name}' in {sym.file_path}:{sym.line_start}-{sym.line_end}{parent_info}")
        if sym.kind == "class" and not primary_symbol:
            primary_symbol = sym

    # 4. Show file context around the class definition
    if primary_symbol:
        print(f"\n[Step 4] Extracting file context for {primary_symbol.name} ({primary_symbol.file_path}:{primary_symbol.line_start})...")
        start = max(1, primary_symbol.line_start - 2)
        end = primary_symbol.line_start + 12
        context = service.get_file_context(primary_symbol.file_path, start_line=start, end_line=end)
        print("  " + "-" * 70)
        for line in context.splitlines():
            print(f"  | {line}")
        print("  " + "-" * 70)

    # 5. Find references to 'SentinelAgent'
    print(f"\n[Step 5] Finding all references to symbol: {query!r}...")
    references = service.find_references(query)
    print(f"  -> Found {len(references)} cross-reference(s):")
    for i, ref in enumerate(references[:6], 1):
        print(f"     [{i}] {ref.file_path}:{ref.line} -> {ref.context}")
    if len(references) > 6:
        print(f"     ... and {len(references) - 6} more references.")

    # 6. Analyze dependencies of src/agents/sentinel.py
    target_file = "src/agents/sentinel.py"
    print(f"\n[Step 6] Analyzing static dependencies for {target_file}...")
    deps = service.analyze_dependencies(target_file)
    print(f"  -> Found {len(deps)} static dependencies:")
    for d in deps:
        print(f"     * [{d.relationship}] {d.target} (confidence: {d.confidence:.2f})")

    # 7. Analyze Git change impact
    print("\n[Step 7] Analyzing Git change impact...")
    impact = service.analyze_change_impact()
    print(f"  -> Confidence : {impact.confidence:.2f} (Source: {impact.source})")
    print(f"  -> Changed Files   : {impact.changed_files}")
    print(f"  -> Changed Symbols : {impact.changed_symbols}")
    print(f"  -> Affected Files  : {impact.affected_files}")
    print(f"  -> Affected Svcs   : {impact.affected_services}")

    # 8. Repository Summary
    print("\n[Step 8] Generating Structural Repository Summary...")
    repo_summary = service.analyze_repository()
    print(f"  -> Total Files        : {repo_summary.total_files}")
    print(f"  -> Total Source Files : {repo_summary.total_source_files} (Python: {repo_summary.python_files})")
    print(f"  -> Languages          : {', '.join(repo_summary.languages)}")
    print(f"  -> Top-level Packages : {', '.join(repo_summary.top_level_packages)}")
    print(f"  -> Detected Services  : {', '.join(repo_summary.services_detected)}")

    print("\n================================================================================")
    print("                     CODE INTELLIGENCE DEMO COMPLETED SUCCESSFULLY               ")
    print("================================================================================")


if __name__ == "__main__":
    main()
