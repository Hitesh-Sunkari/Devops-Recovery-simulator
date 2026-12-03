from __future__ import annotations

from src.dashboard import server


def _handler():
    handler = object.__new__(server.DashboardRequestHandler)
    handler.responses = []
    handler._send_json = lambda data, status=200: handler.responses.append((data, status))
    return handler


def test_results_api_does_not_invent_comparison_baselines(monkeypatch):
    handler = _handler()
    monkeypatch.setattr(handler, "_load_results_csv", lambda: [])
    monkeypatch.setattr(handler, "_load_manual_csv", lambda: [])

    handler._api_results()

    data, status = handler.responses[0]
    assert status == 200
    assert all(row["manual_ttr_min"] is None for row in data["table_iv"])
    assert data["table_v"]["mean_ttr"]["manual"] == "No recorded data"
    assert data["table_v"]["monthly_cost"]["proposed"] == "No recorded data"


def test_status_metrics_exclude_simulated_and_zero_second_recovery_rows(monkeypatch):
    handler = _handler()
    monkeypatch.setattr(handler, "_load_results_csv", lambda: [
        {"arm": "proposed", "is_simulated": "true", "recovered": "true", "ttr_seconds": "1", "vulnerability_detected": "true"},
        {"arm": "proposed", "is_simulated": "false", "recovered": "true", "ttr_seconds": "0", "vulnerability_detected": "true"},
        {"arm": "proposed", "is_simulated": "false", "recovered": "true", "ttr_seconds": "12", "vulnerability_detected": "true"},
    ])
    monkeypatch.setattr(handler, "_load_manual_csv", lambda: [])
    monkeypatch.setattr(handler, "_get_cluster_telemetry", lambda: {"connected": False, "node_count": 0, "cluster_state": "UNREACHABLE"})

    handler._api_status()

    data, status = handler.responses[0]
    assert status == 200
    assert data["metrics"]["total_scenarios_evaluated"] == 2
    assert data["metrics"]["live_data_rows"] == 2
    assert data["metrics"]["proposed_mean_ttr_min"] == 0.2
    assert data["metrics"]["manual_mean_ttr_min"] is None
    assert data["metrics"]["mttr_improvement_pct"] is None


def test_soak_api_reports_no_data_without_synthetic_24_hour_success(monkeypatch, tmp_path):
    handler = _handler()
    monkeypatch.setattr(server, "RESULTS_DIR", tmp_path)

    handler._api_soak()

    data, status = handler.responses[0]
    assert status == 200
    assert data["summary"] is None
    assert data["recent_logs"] == []


def test_evaluation_summary_uses_only_recorded_outcome_and_action(monkeypatch):
    class Store:
        def get_experiment_results(self):
            return [
                {
                    "experiment_id": "blocked-run",
                    "fault_category": "network_latency",
                    "target_service": "paymentservice",
                    "outcome": "BLOCKED",
                    "validation_passed": False,
                    "cleanup_verified": False,
                    "errors": ["Prometheus unavailable"],
                },
                {
                    "experiment_id": "verified-run",
                    "fault_category": "pod_termination",
                    "target_service": "cartservice",
                    "outcome": "RECOVERED",
                    "validation_passed": True,
                    "cleanup_verified": True,
                    "recovery_action": "Restarted pod cartservice-abc",
                    "ttr_seconds": 12.0,
                    "errors": [],
                },
            ]

    handler = _handler()
    monkeypatch.setattr(server, "_EXPERIMENT_ORCHESTRATOR", Store())

    handler._api_evaluation_summary()

    data, status = handler.responses[0]
    assert status == 200
    assert len(data["good"]) == 1
    assert data["good"][0]["title"].startswith("Verified recovery:")
    assert len(data["bad_vulnerabilities"]) == 1
    assert data["bad_vulnerabilities"][0]["issue"] == "Prometheus unavailable"
    assert data["fixed"][0]["action"].startswith("Restarted pod cartservice-abc")
    assert "sub-20ms" not in str(data)
