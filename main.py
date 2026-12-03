#!/usr/bin/env python3
"""
CLI entry point for the Multi-Agent Autonomous Chaos Engineering Framework.

Examples
--------
# Quick self-test with no cluster required (validates the harness end-to-end):
python main.py selftest

# Pre-flight infrastructure check (Kubernetes, Prometheus, Chaos Mesh, API key):
python main.py verify

# Run all 20 scenarios against your live minikube cluster (needs kubeconfig,
# Chaos Mesh, Prometheus reachable, and ANTHROPIC_API_KEY set):
python main.py run --mode live

# Run with 3 repetitions per scenario (for statistical significance):
python main.py run --mode live --repetitions 3

# Run just the pod_termination scenarios, simulated:
python main.py run --mode simulated --category pod_termination

# Load your hand-timed manual-baseline runbook results:
python main.py load-manual results/manual_baseline.csv

# Run the 24-hour Sentinel soak test for RO6 evidence:
python main.py soak-test --duration 24h

# Analyze all results and generate thesis tables:
python main.py analyze
"""
from __future__ import annotations
import argparse
import sys

# Ensure UTF-8 output on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from evaluation.harness import EvaluationHarness
from evaluation.scenarios import generate_scenarios, generate_emergent_scenarios
from src.state.schemas import FaultCategory


def cmd_code_search(args):
    from src.code_intelligence.service import CodeIntelligenceService
    service = CodeIntelligenceService()
    print(f"\n--- Code Search: {args.query!r} (Backend: {service.backend}) ---")
    results = service.search_code(args.query, limit=args.limit)
    if not results:
        print("No matching code found.")
        return
    for i, r in enumerate(results, 1):
        print(f"[{i}] {r.file_path}:{r.line_start} (relevance: {r.relevance:.2f}, source: {r.source})")
        print(f"    {r.snippet}")


def cmd_code_symbol(args):
    from src.code_intelligence.service import CodeIntelligenceService
    service = CodeIntelligenceService()
    print(f"\n--- Symbol Lookup: {args.name!r} (Backend: {service.backend}) ---")
    results = service.find_symbol(args.name)
    if not results:
        results = service.find_symbols(args.name)
    if not results:
        print(f"Symbol {args.name!r} not found.")
        return
    for i, s in enumerate(results, 1):
        parent_str = f" in {s.parent}" if s.parent else ""
        print(f"[{i}] {s.kind} {s.name}{parent_str} ({s.file_path}:{s.line_start}-{s.line_end})")
        if s.signature:
            print(f"    Signature: {s.signature}")
        if s.docstring:
            print(f"    Docstring: {s.docstring.strip().splitlines()[0]}")


def cmd_code_refs(args):
    from src.code_intelligence.service import CodeIntelligenceService
    service = CodeIntelligenceService()
    print(f"\n--- References: {args.name!r} (Backend: {service.backend}) ---")
    refs = service.find_references(args.name)
    if not refs:
        print(f"No references found for {args.name!r}.")
        return
    print(f"Found {len(refs)} reference(s):")
    for i, r in enumerate(refs[:20], 1):
        print(f"[{i}] {r.file_path}:{r.line} (source: {r.source})")
        if r.context:
            print(f"    {r.context}")


def cmd_code_deps(args):
    from src.code_intelligence.service import CodeIntelligenceService
    service = CodeIntelligenceService()
    print(f"\n--- Dependencies: {args.file} ---")
    deps = service.analyze_dependencies(args.file)
    if not deps:
        print(f"No dependencies found for {args.file}.")
        return
    print(f"Found {len(deps)} static dependencies:")
    for d in deps:
        print(f"  - [{d.relationship}] {d.target} (confidence: {d.confidence:.2f})")


def cmd_code_impact(args):
    from src.code_intelligence.service import CodeIntelligenceService
    service = CodeIntelligenceService()
    print("\n--- Git Change Impact Analysis ---")
    impact = service.analyze_change_impact(base_ref=args.base)
    print(f"Confidence: {impact.confidence:.2f} (Source: {impact.source})")
    print(f"Changed Files ({len(impact.changed_files)}):")
    for f in impact.changed_files:
        print(f"  * {f}")
    print(f"Changed Symbols ({len(impact.changed_symbols)}):")
    for s in impact.changed_symbols:
        print(f"  * {s}")
    print(f"Affected Files ({len(impact.affected_files)}):")
    for af in impact.affected_files:
        print(f"  * {af}")
    print(f"Affected Services ({len(impact.affected_services)}):")
    for svc in impact.affected_services:
        print(f"  * {svc}")
    if impact.evidence:
        print("Evidence:")
        for ev in impact.evidence:
            print(f"  - {ev}")


def cmd_selftest(args):
    print("Running harness self-test in SIMULATED mode (no cluster required)...")
    harness = EvaluationHarness(mode="simulated", results_dir=args.results_dir)
    scenarios = generate_scenarios()
    if getattr(args, "include_emergent", False):
        print("  -> Including 8 Emergent / Novel unpredictable failure scenarios...")
        scenarios.extend(generate_emergent_scenarios())
    results = harness.run_full_comparison(scenarios=scenarios, include_rule_based=True)
    proposed = [r for r in results if r.arm == "proposed"]
    recovered = sum(1 for r in proposed if r.recovered)
    print(f"\n{recovered}/{len(proposed)} proposed-framework scenarios recovered.")
    path = harness.export_csv("selftest_results.csv")
    print(f"Results written to {path}")
    print("\nIf this all looks sane, rerun with `python main.py run --mode live` "
          "against your actual minikube/GKE cluster for real thesis data.")


def cmd_run(args):
    harness = EvaluationHarness(
        mode=args.mode, namespace=args.namespace, results_dir=args.results_dir,
        cooldown_seconds=args.cooldown, repetitions=args.repetitions,
    )
    if args.category == "emergent":
        scenarios = generate_emergent_scenarios(namespace=args.namespace)
    else:
        scenarios = generate_scenarios(namespace=args.namespace)
        if getattr(args, "include_emergent", False):
            scenarios.extend(generate_emergent_scenarios(namespace=args.namespace))
        if args.category:
            scenarios = [s for s in scenarios if s.fault_category.value == args.category]
            if not scenarios:
                print(f"No scenarios match category '{args.category}'. Valid: {[c.value for c in FaultCategory]}")
                sys.exit(1)

    print(f"Running {len(scenarios)} scenario(s) x {args.repetitions} repetition(s) "
          f"in mode='{args.mode}'...")
    harness.run_full_comparison(scenarios=scenarios, include_rule_based=not args.skip_rule_based)

    csv_path = harness.export_csv()
    json_path = harness.export_json()
    print(f"\nResults written to:\n  {csv_path}\n  {json_path}")



def cmd_load_manual(args):
    harness = EvaluationHarness(mode="simulated", results_dir=args.results_dir)
    rows = harness.load_manual_baseline(args.csv_path)
    print(f"Loaded {len(rows)} manual-baseline rows from {args.csv_path}")
    harness.export_json("manual_baseline_loaded.json")


def cmd_verify(args):
    from scripts.verify_infra import run_all_checks
    success = run_all_checks(live_llm=getattr(args, "live_llm", False))
    sys.exit(0 if success else 1)


def cmd_soak_test(args):
    from evaluation.sentinel_soak_test import SentinelSoakTest, _parse_duration

    duration = _parse_duration(args.duration)
    print(f"Starting {args.duration} Sentinel soak test (RO6 evidence)...")
    soak = SentinelSoakTest(
        duration_seconds=duration,
        poll_interval=args.interval,
        results_dir=args.results_dir,
        namespace=args.namespace,
    )
    soak.run()


def cmd_analyze(args):
    from evaluation.analyze_results import main as analyze_main
    sys.argv = ["analyze_results", "--results-dir", args.results_dir]
    analyze_main()


def cmd_dashboard(args):
    import webbrowser
    from src.dashboard.server import run_dashboard_server
    url = f"http://localhost:{args.port}"
    print(f"\nLaunching DevOps Recovery Simulator dashboard at {url}...")
    if not getattr(args, "no_browser", False):
        try:
            webbrowser.open(url)
        except Exception:
            pass
    run_dashboard_server(host=args.host, port=args.port)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="DevOps Recovery Simulator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # selftest
    p_self = sub.add_parser("selftest", help="Quick self-test in simulated mode (no cluster required)")
    p_self.add_argument("--include-emergent", action="store_true", help="Include 8 emergent novel failure scenarios")
    p_self.add_argument("--results-dir", default="./results")
    p_self.set_defaults(func=cmd_selftest)

    # run
    p_run = sub.add_parser("run", help="Run the full evaluation comparison")
    p_run.add_argument("--mode", choices=["simulated", "live"], default="simulated",
                        help="Execution mode (default: simulated)")
    p_run.add_argument("--namespace", default="chaos-demo")
    p_run.add_argument("--category", choices=[c.value for c in FaultCategory], default=None,
                        help="Only run scenarios for this fault category (default: all 20)")
    p_run.add_argument("--include-emergent", action="store_true", help="Include 8 emergent novel failure scenarios")
    p_run.add_argument("--skip-rule-based", action="store_true",
                        help="Skip the rule-based-tool comparison arm")
    p_run.add_argument("--repetitions", type=int, default=1,
                        help="Number of repetitions per scenario (default: 1, paper uses 3)")
    p_run.add_argument("--cooldown", type=float, default=30.0,
                        help="Seconds to wait between scenarios in live mode (default: 30)")
    p_run.add_argument("--results-dir", default="./results")
    p_run.set_defaults(func=cmd_run)


    # load-manual
    p_manual = sub.add_parser("load-manual", help="Load your hand-timed manual-baseline CSV")
    p_manual.add_argument("csv_path")
    p_manual.add_argument("--results-dir", default="./results")
    p_manual.set_defaults(func=cmd_load_manual)

    # verify
    p_verify = sub.add_parser("verify", help="Pre-flight infrastructure check")
    p_verify.add_argument("--live-llm", action="store_true", help="Perform a bounded live API connectivity request to the configured LLM provider")
    p_verify.set_defaults(func=cmd_verify)

    # soak-test
    p_soak = sub.add_parser("soak-test", help="Run the 24h Sentinel soak test (RO6)")
    p_soak.add_argument("--duration", default="24h",
                         help="Test duration, e.g. 24h, 1h, 30m (default: 24h)")
    p_soak.add_argument("--interval", type=float, default=15.0,
                         help="Prometheus poll interval in seconds (default: 15)")
    p_soak.add_argument("--namespace", default="chaos-demo")
    p_soak.add_argument("--results-dir", default="./results")
    p_soak.set_defaults(func=cmd_soak_test)

    # analyze
    p_analyze = sub.add_parser("analyze", help="Analyze results and generate thesis tables")
    p_analyze.add_argument("--results-dir", default="./results")
    p_analyze.set_defaults(func=cmd_analyze)

    # dashboard
    p_dash = sub.add_parser("dashboard", help="Launch interactive web dashboard")
    p_dash.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    p_dash.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")
    p_dash.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    p_dash.set_defaults(func=cmd_dashboard)

    # code (Code Intelligence - Phase 2)
    p_code = sub.add_parser("code", help="Code Intelligence commands")
    code_sub = p_code.add_subparsers(dest="code_command", required=True)

    # code search
    p_cs = code_sub.add_parser("search", help="Search code by query string")
    p_cs.add_argument("query", help="Search query")
    p_cs.add_argument("--limit", type=int, default=10)
    p_cs.set_defaults(func=cmd_code_search)

    # code symbol
    p_csym = code_sub.add_parser("symbol", help="Find a symbol definition")
    p_csym.add_argument("name", help="Symbol name")
    p_csym.set_defaults(func=cmd_code_symbol)

    # code refs
    p_cref = code_sub.add_parser("refs", help="Find references to a symbol")
    p_cref.add_argument("name", help="Symbol name")
    p_cref.set_defaults(func=cmd_code_refs)

    # code deps
    p_cdep = code_sub.add_parser("deps", help="Analyze dependencies of a file")
    p_cdep.add_argument("file", help="File path relative to repo root")
    p_cdep.set_defaults(func=cmd_code_deps)

    # code impact
    p_cimp = code_sub.add_parser("impact", help="Analyze git change impact")
    p_cimp.add_argument("--base", default=None, help="Base git ref (default: HEAD~1)")
    p_cimp.set_defaults(func=cmd_code_impact)

    return parser


if __name__ == "__main__":
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)
