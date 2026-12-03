import json
import pytest
from pathlib import Path
from src.dashboard.report_manager import IncidentReportManager, generate_markdown_report


@pytest.fixture
def temp_report_mgr(tmp_path):
    mgr = IncidentReportManager(reports_dir=tmp_path / "reports")
    return mgr


def test_generate_markdown_report():
    sample = {
        "incident_id": "INC-TEST-001",
        "target_service": "cartservice",
        "target_repository": "Online Boutique",
        "fault_category": "pod_termination",
        "execution_mode": "live",
        "ttr_seconds": 12.4,
        "judge_evaluation": {
            "overall_score": 97,
            "grade": "A+",
            "verdict": "EXEMPLARY RESILIENCE",
            "judge_model": "gemini-2.5-flash",
            "executive_summary": "All 5 agents converged with zero human escalation.",
            "criteria_breakdown": {
                "causal": {"name": "Root-Cause Attribution", "score": 98, "verdict": "EXEMPLARY", "critique": "Solid commit isolation", "evidence": "b5a92d1"}
            }
        },
        "agent_dossiers": {
            "agent1": {"supervisor": "Autonomous ClusterWatchdog", "status": "NOMINAL"},
            "agent2": {"causal_verdict": "Defect isolated"},
            "agent3": {"guardrails_verified": ["Stateful DB protected"]},
            "agent4": {"execution_engine": "Podman Rootless Engine 6.1.4"},
            "agent5": {"validation_verdict": "PASSED"}
        },
        "patch_diff": "--- a/test\n+++ b/test\n"
    }

    md = generate_markdown_report(sample)
    assert "# SRE Incident & Autonomous Resilience Post-Mortem Report" in md
    assert "INC-TEST-001" in md
    assert "cartservice" in md
    assert "gemini-2.5-flash" in md
    assert "97 / 100" in md
    assert "Podman Rootless Engine 6.1.4" in md
    assert "Root-Cause Attribution" in md


def test_save_and_retrieve_report(temp_report_mgr):
    sample = {
        "incident_id": "INC-2026-UNIT",
        "target_service": "frontend",
        "target_repository": "Online Boutique",
        "fault_category": "network_delay",
        "execution_mode": "simulated",
        "ttr_seconds": 15.0,
        "judge_evaluation": {
            "overall_score": 95,
            "grade": "A",
            "verdict": "STRONG",
            "judge_model": "gemini-2.5-flash",
            "executive_summary": "High resilience score achieved."
        }
    }

    entry = temp_report_mgr.save_report(sample)
    assert entry["incident_id"] == "INC-2026-UNIT"
    assert entry["overall_score"] == 95

    # Check files exist
    assert (temp_report_mgr.reports_dir / "INC-2026-UNIT.json").exists()
    assert (temp_report_mgr.reports_dir / "INC-2026-UNIT.md").exists()

    # List reports
    all_reports = temp_report_mgr.list_reports()
    assert len(all_reports) == 1
    assert all_reports[0]["incident_id"] == "INC-2026-UNIT"

    # Get JSON
    retrieved = temp_report_mgr.get_report("INC-2026-UNIT")
    assert retrieved is not None
    assert retrieved["target_service"] == "frontend"

    # Get Markdown
    md_content = temp_report_mgr.get_report_markdown("INC-2026-UNIT")
    assert md_content is not None
    assert "INC-2026-UNIT" in md_content
