from __future__ import annotations

from evaluation import harness as harness_module


def test_graph_builder_accepts_and_forwards_observation_window(monkeypatch):
    captured = {}

    def fake_build_5agent_pipeline(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(harness_module, "build_5agent_pipeline", fake_build_5agent_pipeline)

    harness = harness_module.EvaluationHarness.__new__(harness_module.EvaluationHarness)
    harness.mode = "simulated"
    harness.auto_approve = False
    harness.knowledge_store = None
    harness.code_intelligence = None
    harness.observation_window_seconds = 30.0

    harness._build_5_agent_graph(
        dependency_graph={},
        namespace="test-namespace",
        metrics_provider=lambda: {},
        fault_injector=lambda _fault: None,
        label_resolver=lambda _service: {},
        execution_mode="live",
        observation_window_seconds=0.25,
    )

    assert captured["observation_window_seconds"] == 0.25

    captured.clear()
    harness._build_5_agent_graph(
        dependency_graph={},
        namespace="test-namespace",
        metrics_provider=lambda: {},
        fault_injector=lambda _fault: None,
        label_resolver=lambda _service: {},
        execution_mode="live",
    )

    assert captured["observation_window_seconds"] == 30.0
