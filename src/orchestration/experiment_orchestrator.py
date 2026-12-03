"""
Safe Experiment Orchestrator (Phase 3.4).

Coordinates the end-to-end flow:
  Repository onboarding -> Environment preflight -> Operator approval ->
  Disposable sandbox -> Application deployment -> Telemetry baseline verification ->
  Live-chaos authorization -> Controlled fault injection -> Anomaly observation ->
  Five-agent recovery pipeline -> Independent post-recovery validation ->
  Empirical results persistence -> Verified ownership-aware cleanup.

Strict safety invariants:
  - Production or unapproved cluster contexts are rejected unconditionally.
  - Live chaos is blocked unless target identity and fresh telemetry are verified.
  - Never marks an experiment RECOVERED if no anomaly was observed or post-recovery telemetry is stale/missing.
  - Safe cleanup removes ONLY resources demonstrably owned by the specific run_id.
"""
from __future__ import annotations

import csv
import json
import logging
import os
import threading
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.config import EVAL, K8S, PROMETHEUS, SAFETY
from src.environment.chaos_authorizer import ChaosAuthorizer
from src.environment.cluster_gate import ClusterGate
from src.environment.disposable_manager import DisposableEnvironmentManager
from src.environment.models import (
    ClusterContextInfo,
    DisposableEnvironmentRecord,
    EndToEndExperimentRecord,
    ExperimentOutcome,
    LifecycleState,
    SafetyBudget,
    TrafficBaselineSummary,
)
from src.environment.telemetry_bootstrap import TelemetryBootstrapper
from src.onboarding.dynamic_topology import get_effective_dependency_graph
from src.onboarding.service import OnboardingService
from src.orchestration.graph import build_5agent_pipeline
from src.rag.knowledge_store import KnowledgeStore
from src.state.schemas import (
    FaultCategory,
    FaultReport,
    HealthStatus,
    MetricsSnapshot,
    RemediationCategory,
)
from src.tools import chaos_mesh_tools, kubernetes_tools, prometheus_tools

logger = logging.getLogger("orchestration.experiment")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SafeExperimentOrchestrator:
    """Coordinates end-to-end disposable sandbox failure simulation and agentic recovery."""

    def __init__(
        self,
        onboarding_service: Optional[OnboardingService] = None,
        budget: Optional[SafetyBudget] = None,
        results_dir: Optional[Path | str] = None,
        core_v1: Optional[Any] = None,
        apps_v1: Optional[Any] = None,
        custom_api: Optional[Any] = None,
        prom_client: Optional[Any] = None,
    ):
        self.budget = budget or SafetyBudget()
        self.onboarding = onboarding_service or OnboardingService()
        self.cluster_gate = ClusterGate(self.budget)
        self.env_manager = DisposableEnvironmentManager(core_v1=core_v1, apps_v1=apps_v1, budget=self.budget)
        self.telemetry_bootstrapper = TelemetryBootstrapper()
        self.chaos_authorizer = ChaosAuthorizer()
        self.results_dir = Path(results_dir or EVAL.results_dir)
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.knowledge_store = KnowledgeStore(storage_dir=self.results_dir)

        self.core_v1 = core_v1
        self.apps_v1 = apps_v1
        self.custom_api = custom_api
        self.prom_client = prom_client

        self._active_runs: Dict[str, EndToEndExperimentRecord] = {}
        self._cancel_events: Dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def _ensure_clients(self) -> None:
        if self.core_v1 is None or self.apps_v1 is None:
            c1, a1 = kubernetes_tools.load_kube_clients()
            if self.core_v1 is None:
                self.core_v1 = c1
            if self.apps_v1 is None:
                self.apps_v1 = a1
        if self.custom_api is None:
            try:
                from kubernetes import client as k8s_client
                self.custom_api = k8s_client.CustomObjectsApi()
            except Exception:
                self.custom_api = None
        if self.prom_client is None:
            try:
                self.prom_client = prometheus_tools.get_prometheus_client()
            except Exception:
                self.prom_client = None

        if self.env_manager.core_v1 is None:
            self.env_manager.core_v1 = self.core_v1
        if self.env_manager.apps_v1 is None:
            self.env_manager.apps_v1 = self.apps_v1

    def get_experiment_status(self, experiment_id: str) -> Optional[EndToEndExperimentRecord]:
        with self._lock:
            return self._active_runs.get(experiment_id)

    def cancel_experiment(self, experiment_id: str) -> bool:
        with self._lock:
            evt = self._cancel_events.get(experiment_id)
            if evt:
                evt.set()
                logger.info("Cancellation requested for experiment %s", experiment_id)
                return True
        return False

    def run_experiment(
        self,
        operator_identity: str,
        target_service: str = "frontend",
        fault_category: str = "pod_termination",
        mode: str = "live",
        repo_url: Optional[str] = None,
        manifest_yaml: Optional[str] = None,
        timeout_seconds: float = 300.0,
        cancel_event: Optional[threading.Event] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        custom_context: Optional[str] = None,
        experiment_id: Optional[str] = None,
        blast_radius_fraction: float = 0.10,
        observation_window_seconds: float = 30.0,
        harness_factory: Optional[Callable[[str, str], Any]] = None,
        operator_approved: bool = False,
        simulate_anomaly: bool = True,
        simulate_recovery: bool = True,
        simulate_validation: bool = True,
    ) -> EndToEndExperimentRecord:
        """
        Executes the full end-to-end pipeline in an isolated, operator-approved sandbox.
        """
        experiment_id = experiment_id or f"exp-{uuid.uuid4().hex[:8]}"
        run_cancel = cancel_event or threading.Event()

        with self._lock:
            self._cancel_events[experiment_id] = run_cancel

        record = EndToEndExperimentRecord(
            experiment_id=experiment_id,
            run_id="",
            namespace="",
            target_service=target_service,
            fault_category=fault_category,
            operator_identity=operator_identity,
            mode=mode,
            is_simulated=(mode == "simulated"),
            outcome=ExperimentOutcome.BLOCKED,
        )

        with self._lock:
            self._active_runs[experiment_id] = record

        def emit(phase: str, status: str, msg: str, details: Optional[List[str]] = None):
            logger.info("[%s] [%s] %s", phase, status, msg)
            record.trace_summary.append(f"{phase}: {msg}")
            if progress_callback:
                try:
                    progress_callback({
                        "experiment_id": experiment_id,
                        "phase": phase,
                        "status": status,
                        "message": msg,
                        "details": details or [],
                        "timestamp": _iso_now(),
                    })
                except Exception:
                    pass

        def is_cancelled() -> bool:
            return run_cancel.is_set()

        start_time = time.monotonic()
        env_record: Optional[DisposableEnvironmentRecord] = None

        try:
            emit("PREFLIGHT", "RUNNING", "Inspecting Kubernetes cluster identity and operator approval.")

            # ---------------------------------------------------------------- #
            # Step 1: Preflight & Context Safety Verification
            # ---------------------------------------------------------------- #
            if mode == "live":
                self._ensure_clients()

            ctx_info = self.cluster_gate.inspect_current_context(
                core_v1=self.core_v1 if mode == "live" else None,
                custom_context=custom_context,
            )

            if not ctx_info.is_safe_disposable:
                msg = f"Cluster context safety check rejected: {ctx_info.rejection_reason}"
                emit("PREFLIGHT", "BLOCKED", msg)
                record.outcome = ExperimentOutcome.BLOCKED
                record.errors.append(msg)
                return record

            # ---------------------------------------------------------------- #
            # Step 2: Operator Approval Gate
            # ---------------------------------------------------------------- #
            ok, env_rec, app_msg = self.cluster_gate.request_approval(
                repo_url=repo_url or "https://github.com/GoogleCloudPlatform/microservices-demo",
                repo_commit="phase34-sandbox",
                context_info=ctx_info,
                operator_identity=operator_identity,
                operator_notes="End-to-end safe failure simulation and validation",
            )
            if not ok or not env_rec:
                emit("APPROVAL", "BLOCKED", app_msg)
                record.outcome = ExperimentOutcome.BLOCKED
                record.errors.append(app_msg)
                return record

            env_record = env_rec
            record.run_id = env_rec.run_id
            record.namespace = env_rec.namespace
            record.repo_url = env_rec.repo_url
            record.repo_commit = env_rec.repo_commit
            emit("APPROVAL", "PASSED", f"Approval audited for sandbox namespace '{env_rec.namespace}'")

            if is_cancelled():
                record.outcome = ExperimentOutcome.CANCELLED
                return record

            # ---------------------------------------------------------------- #
            # Step 3: Disposable Sandbox Provisioning (Quotas & Limits)
            # ---------------------------------------------------------------- #
            emit("PROVISIONING", "RUNNING", f"Creating isolated namespace '{env_rec.namespace}' with quotas.")
            if mode == "live":
                ok, prov_msg = self.env_manager.provision_namespace(env_rec)
                if not ok:
                    emit("PROVISIONING", "FAILED", prov_msg)
                    record.outcome = ExperimentOutcome.BLOCKED
                    record.errors.append(prov_msg)
                    return record
            else:
                env_rec.transition(LifecycleState.PROVISIONING)

            emit("PROVISIONING", "COMPLETED", "Sandbox namespace and resource quotas provisioned.")

            if is_cancelled():
                record.outcome = ExperimentOutcome.CANCELLED
                return record

            # ---------------------------------------------------------------- #
            # Step 4: Workload Deployment & Manifest Sanitization
            # ---------------------------------------------------------------- #
            emit("DEPLOYMENT", "RUNNING", "Validating and sanitizing workload manifests.")
            default_yaml = manifest_yaml
            if not default_yaml:
                default_yaml = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: frontend
spec:
  replicas: 1
  template:
    spec:
      containers:
      - name: server
        image: gcr.io/google-samples/microservices-demo/frontend:v0.8.0
        resources:
          requests:
            cpu: "100m"
            memory: "128Mi"
---
apiVersion: v1
kind: Service
metadata:
  name: frontend
spec:
  ports:
  - port: 80
"""
            if mode == "live":
                ok, dep_msg = self.env_manager.deploy_manifests(env_rec, default_yaml)
                if not ok:
                    emit("DEPLOYMENT", "FAILED", dep_msg)
                    record.outcome = ExperimentOutcome.BLOCKED
                    record.errors.append(dep_msg)
                    return record
            else:
                env_rec.transition(LifecycleState.TELEMETRY_CHECK)

            emit("DEPLOYMENT", "COMPLETED", "Sanitized workloads deployed into sandbox.")

            if is_cancelled():
                record.outcome = ExperimentOutcome.CANCELLED
                return record

            # ---------------------------------------------------------------- #
            # Step 5: Telemetry Baseline Verification
            # ---------------------------------------------------------------- #
            emit("TELEMETRY_CHECK", "RUNNING", f"Evaluating baseline telemetry for target '{target_service}'.")
            if mode == "live":
                tel_summary = self.telemetry_bootstrapper.verify_baseline(
                    target_service=target_service,
                    namespace=env_rec.namespace,
                    prom_client=self.prom_client,
                )
                env_rec.telemetry_summary = tel_summary
            else:
                tel_summary = TrafficBaselineSummary(
                    provider_reachable=True,
                    signals_available=True,
                    target_verified=True,
                    baseline_sufficient=True,
                    request_rate_rps=12.5,
                    sample_count=10,
                    freshness_seconds=5.0,
                )
                env_rec.telemetry_summary = tel_summary

            if not (tel_summary.provider_reachable and tel_summary.signals_available and tel_summary.target_verified):
                msg = f"Telemetry verification failed: {'; '.join(tel_summary.details)}"
                emit("TELEMETRY_CHECK", "BLOCKED", msg)
                record.outcome = ExperimentOutcome.BLOCKED
                record.errors.append(msg)
                return record

            env_rec.transition(LifecycleState.READY)
            emit("TELEMETRY_CHECK", "COMPLETED", f"Baseline telemetry verified (Freshness: {tel_summary.freshness_seconds}s).")

            # ---------------------------------------------------------------- #
            # Step 6: Live-Chaos Authorization Gate
            # ---------------------------------------------------------------- #
            emit("CHAOS_AUTHORIZATION", "RUNNING", "Checking live-chaos authorization gates.")
            gate_res = self.chaos_authorizer.authorize_experiment(
                record=env_rec,
                target_service=target_service,
                fault_category=fault_category,
                blast_radius_fraction=blast_radius_fraction,
                operator_approved=(mode == "simulated" or operator_approved),
                matched_targets=[target_service],
                telemetry_summary=tel_summary,
            )

            if not gate_res.authorized:
                msg = f"Live chaos gate rejected: {'; '.join(gate_res.block_reasons)}"
                emit("CHAOS_AUTHORIZATION", "BLOCKED", msg)
                record.outcome = ExperimentOutcome.BLOCKED
                record.errors.append(msg)
                return record

            emit("CHAOS_AUTHORIZATION", "PASSED", "All safety gates passed; live fault authorized.")

            # Record pre-fault baseline
            pre_metrics = MetricsSnapshot(metrics_available=False)
            if mode == "live":
                try:
                    if self.prom_client is None:
                        raise RuntimeError("Prometheus client is unavailable")
                    pre_metrics = prometheus_tools.collect_metrics_snapshot(
                        self.prom_client, target_service, env_rec.namespace, window="1m"
                    )
                except Exception as exc:
                    pre_metrics = MetricsSnapshot(metrics_available=False)
                    record.errors.append(f"Pre-fault telemetry collection failed: {exc}")
                if not pre_metrics.metrics_available:
                    msg = "Live experiment blocked: fresh target telemetry could not be collected for the pre-fault baseline."
                    emit("TELEMETRY_CHECK", "BLOCKED", msg)
                    record.outcome = ExperimentOutcome.BLOCKED
                    record.errors.append(msg)
                    return record
            else:
                pre_metrics = MetricsSnapshot(error_rate=0.0, p99_latency_ms=45.0, pod_restarts=0)
            record.pre_fault_telemetry = pre_metrics.model_dump(mode="json")

            if is_cancelled():
                record.outcome = ExperimentOutcome.CANCELLED
                return record

            # ---------------------------------------------------------------- #
            # Step 7: Five-Agent Diagnosis, Authorization, Injection, Recovery
            # ---------------------------------------------------------------- #
            emit("PIPELINE", "RUNNING", "Starting the five-agent workflow; diagnosis and policy authorization precede injection.")
            if is_cancelled():
                record.outcome = ExperimentOutcome.CANCELLED
                return record

            try:
                if harness_factory is not None:
                    harness = harness_factory(env_rec.namespace, str(self.results_dir))
                else:
                    from evaluation.harness import EvaluationHarness
                    harness = EvaluationHarness(
                        mode=mode,
                        namespace=env_rec.namespace,
                        results_dir=str(self.results_dir),
                        auto_approve=(mode == "simulated" or operator_approved),
                        cancel_event=run_cancel,
                        knowledge_store=self.knowledge_store,
                        experiment_id=experiment_id,
                        run_id=env_rec.run_id,
                        observation_window_seconds=observation_window_seconds,
                    )
                # Preserve the caller's IDs across custom harness adapters too.
                if hasattr(harness, "experiment_id"):
                    harness.experiment_id = experiment_id
                if hasattr(harness, "run_id"):
                    harness.run_id = env_rec.run_id
                from evaluation.scenarios import ScenarioDefinition, default_parameters_for_category

                sc = ScenarioDefinition(
                    scenario_id=f"sandbox-{fault_category}",
                    fault_category=FaultCategory(fault_category),
                    target_service=target_service,
                    namespace=env_rec.namespace,
                    parameters=default_parameters_for_category(FaultCategory(fault_category)),
                )
                run_res = harness.run_proposed_framework(sc)
            except Exception as exc:
                emit("PIPELINE", "FAILED", f"Five-agent execution failed: {exc}")
                injection_error = "injection" in str(exc).lower() or "chaos crd" in str(exc).lower()
                record.outcome = ExperimentOutcome.INJECTION_FAILED if injection_error else ExperimentOutcome.RECOVERY_FAILED
                record.errors.append(f"Five-agent pipeline error: {exc}")
                return record

            trace = run_res.trace_data if isinstance(run_res.trace_data, dict) else {}
            fault_cleanup = trace.get("fault_cleanup", {})
            record.fault_cleanup_verified = (
                mode == "simulated"
                or (isinstance(fault_cleanup, dict) and fault_cleanup.get("verified") is True)
            )
            record.agent_results = trace.get("agent_results", {}) if isinstance(trace.get("agent_results", {}), dict) else {}
            logs = trace.get("experiment_log", [])
            injection_events = [
                item.get("detail", {}) for item in logs
                if isinstance(item, dict) and item.get("phase") == "fault_injector"
            ]
            reported_resource_created = getattr(run_res, "fault_resource_created", None)
            reported_activation = getattr(run_res, "fault_activation_verified", None)
            record.fault_resource_created = bool(
                reported_resource_created
                if isinstance(reported_resource_created, bool)
                else any(item.get("resource_created") is True for item in injection_events)
            )
            record.fault_activation_verified = bool(
                reported_activation
                if isinstance(reported_activation, bool)
                else any(item.get("activation_verified") is True for item in injection_events)
            )
            record.fault_injected = record.fault_activation_verified
            record.anomaly_observed = bool(run_res.vulnerability_detected)
            if mode == "simulated" and not simulate_anomaly:
                record.anomaly_observed = False
            system_samples = [
                item.get("detail", {}).get("metrics")
                for item in logs
                if isinstance(item, dict) and item.get("phase") == "system_intelligence"
            ]
            if system_samples:
                record.pre_fault_telemetry = system_samples[0]
                if record.fault_injected and len(system_samples) > 1:
                    record.fault_telemetry = system_samples[1]
            validation = trace.get("validation_result", {})
            if mode == "simulated" and not simulate_recovery:
                run_res.recovered = False
            if mode == "simulated" and not simulate_validation:
                validation = {**validation, "verification_passed": False}
            healing = trace.get("healing_confirmations", [])
            if healing:
                last_healing = healing[-1]
                record.recovery_action = last_healing.get("action_taken") if isinstance(last_healing, dict) else str(last_healing)
            post_metrics = trace.get("current_metrics")
            if isinstance(post_metrics, dict):
                record.post_recovery_telemetry = post_metrics

            if not record.fault_injected:
                record.outcome = (
                    ExperimentOutcome.INJECTION_FAILED
                    if run_res.execution_error and ("injection" in run_res.execution_error.lower() or "chaos crd" in run_res.execution_error.lower())
                    else ExperimentOutcome.BLOCKED
                )
                gate_reasons = [
                    str(item.get("detail", {}).get("reason"))
                    for item in logs
                    if isinstance(item, dict)
                    and item.get("phase") in ("baseline_safety_gate", "safety_gate")
                    and item.get("detail", {}).get("reason")
                ]
                plan_reasons = [
                    str(item.get("detail", {}).get("authorization_reason"))
                    for item in logs
                    if isinstance(item, dict)
                    and item.get("phase") == "experiment_planner"
                    and item.get("detail", {}).get("authorization_reason")
                ]
                reason = "; ".join(gate_reasons + plan_reasons) or run_res.execution_error or run_res.notes or "The planner did not inject a fault."
                record.errors.append(str(reason))
                emit("PIPELINE", "BLOCKED", str(reason))
                return record
            if not record.anomaly_observed:
                record.outcome = ExperimentOutcome.ANOMALY_NOT_OBSERVED
                msg = "The pipeline injected a fault but did not observe supporting telemetry evidence."
                record.errors.append(msg)
                emit("ANOMALY_DETECTION", "INCONCLUSIVE", msg)
                return record
            if not bool(run_res.recovered):
                record.outcome = ExperimentOutcome.RECOVERY_FAILED
                msg = run_res.notes or "The five-agent pipeline did not verify recovery."
                record.errors.append(str(msg))
                emit("RECOVERY", "FAILED", str(msg))
                return record

            validation_ok = bool(
                validation.get("verification_passed")
                and isinstance(post_metrics, dict)
                and post_metrics.get("metrics_available") is True
                and str(trace.get("health_status", "")).lower() in ("steady", HealthStatus.STEADY.value)
                and record.fault_cleanup_verified
            )
            record.validation_passed = validation_ok
            if not validation_ok:
                record.outcome = ExperimentOutcome.VALIDATION_FAILED
                record.errors.append("The five-agent result lacked valid fresh telemetry or an independent passing validation result.")
                emit("VALIDATION", "FAILED", record.errors[-1])
                return record

            record.ttr_seconds = run_res.ttr_seconds
            record.outcome = ExperimentOutcome.RECOVERED
            emit("VALIDATION", "PASSED", f"Five-agent recovery passed independent validation (TTR: {record.ttr_seconds}s).")

            return record

        except Exception as exc:
            logger.exception("Unexpected error during experiment %s", experiment_id)
            record.outcome = ExperimentOutcome.RECOVERY_FAILED
            record.errors.append(f"Unexpected orchestration exception: {exc}")
            return record

        finally:
            record.end_time = _iso_now()
            # ---------------------------------------------------------------- #
            # Step 11: Ownership-Aware Cleanup
            # ---------------------------------------------------------------- #
            if env_record and env_record.namespace:
                emit("CLEANUP", "RUNNING", f"Tearing down disposable sandbox '{env_record.namespace}'.")
                try:
                    ok, clean_msg = self.env_manager.cleanup_environment(env_record)
                    record.cleanup_verified = ok
                    emit("CLEANUP", "COMPLETED" if ok else "FAILED", clean_msg)
                except Exception as exc:
                    record.cleanup_verified = False
                    emit("CLEANUP", "FAILED", f"Cleanup exception: {exc}")

            if record.outcome == ExperimentOutcome.RECOVERED and not record.cleanup_verified:
                record.validation_passed = False
                record.outcome = ExperimentOutcome.VALIDATION_FAILED
                record.errors.append("Recovery was not accepted because sandbox/fault cleanup could not be verified.")

            # Closed-loop memory: Ingest only demonstrably verified recoveries
            if record.outcome == ExperimentOutcome.RECOVERED and record.validation_passed and record.cleanup_verified:
                try:
                    self.knowledge_store.record_verified_incident(record)
                except Exception as exc:
                    message = f"Verified recovery memory was not persisted: {exc}"
                    record.persistence_errors.append(message)
                    record.errors.append(message)
                    record.trace_summary.append(f"RAG: {message}")
                    logger.exception(message)

            # Persist experiment record
            self._persist_experiment_record(record)
            with self._lock:
                self._cancel_events.pop(experiment_id, None)

    def replay_experiment(self, experiment_id: str) -> Optional[Dict[str, Any]]:
        """Reconstruct a recorded experiment run from persisted events and results."""
        results = self.get_experiment_results()
        record_data = None
        for r in reversed(results):
            if r.get("experiment_id") == experiment_id:
                record_data = r
                break
        if not record_data:
            return None

        timeline = []
        for line in record_data.get("trace_summary", []):
            parts = line.split(":", 1)
            phase = parts[0].strip() if len(parts) > 1 else "EXECUTION"
            msg = parts[1].strip() if len(parts) > 1 else line.strip()
            timeline.append({
                "phase": phase,
                "message": msg,
            })

        return {
            "experiment_id": record_data.get("experiment_id"),
            "run_id": record_data.get("run_id"),
            "namespace": record_data.get("namespace"),
            "target_service": record_data.get("target_service"),
            "fault_category": record_data.get("fault_category"),
            "outcome": record_data.get("outcome"),
            "is_replay": True,
            "audit_source": "persisted_results_store",
            "start_time": record_data.get("start_time"),
            "end_time": record_data.get("end_time"),
            "ttr_seconds": record_data.get("ttr_seconds"),
            "recovery_action": record_data.get("recovery_action"),
            "validation_passed": record_data.get("validation_passed"),
            "cleanup_verified": record_data.get("cleanup_verified"),
            "timeline": timeline,
            "telemetry": {
                "pre_fault": record_data.get("pre_fault_telemetry"),
                "fault": record_data.get("fault_telemetry"),
                "post_recovery": record_data.get("post_recovery_telemetry"),
            },
            "errors": record_data.get("errors", []),
        }

    def get_experiment_results(self) -> List[Dict[str, Any]]:
        """Retrieve all persisted experiment records from results/experiments.json."""
        json_path = self.results_dir / "experiments.json"
        if json_path.exists():
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as exc:
                logger.error("Failed to read experiments.json: %s", exc)
        return []

    def _persist_experiment_record(self, record: EndToEndExperimentRecord) -> None:
        """Persist the authoritative JSON record atomically; report export failures."""
        json_path = self.results_dir / "experiments.json"
        self.results_dir.mkdir(parents=True, exist_ok=True)
        experiments = []
        try:
            if json_path.exists():
                with open(json_path, "r", encoding="utf-8") as f:
                    experiments = json.load(f)
                if not isinstance(experiments, list):
                    raise ValueError("experiments.json root must be a list")
        except Exception as exc:
            message = f"Could not read existing experiment history; refusing to overwrite it: {exc}"
            record.persistence_errors.append(message)
            record.errors.append(message)
            record.persistence_verified = False
            logger.error(message)
            return

        def atomic_write(rows):
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", newline="", delete=False,
                    dir=self.results_dir, prefix="experiments-", suffix=".tmp",
                ) as temp_file:
                    temp_name = temp_file.name
                    json.dump(rows, temp_file, indent=2)
                    temp_file.flush()
                    os.fsync(temp_file.fileno())
                os.replace(temp_name, json_path)
            finally:
                if temp_name and os.path.exists(temp_name):
                    os.unlink(temp_name)

        record.persistence_verified = False
        payload = record.to_dict()
        payload["persistence_verified"] = True
        try:
            atomic_write([*experiments, payload])
            record.persistence_verified = True
        except Exception as exc:
            message = f"Failed to persist experiment record to experiments.json: {exc}"
            record.persistence_errors.append(message)
            record.errors.append(message)
            logger.exception(message)
            return

        # Append to results.csv
        csv_path = self.results_dir / "results.csv"
        try:
            file_exists = csv_path.exists()
            with open(csv_path, "a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                if not file_exists:
                    writer.writerow([
                        "scenario_id", "arm", "fault_category", "ttr_seconds",
                        "recovered", "vulnerability_detected", "is_simulated", "notes", "repetition", "timestamp"
                    ])
                writer.writerow([
                    f"p34-{record.experiment_id}",
                    "proposed",
                    record.fault_category,
                    str(record.ttr_seconds) if record.ttr_seconds is not None else "",
                    "true" if record.outcome == ExperimentOutcome.RECOVERED else "false",
                    "true" if record.anomaly_observed else "false",
                    "false",
                    f"Phase 3.4 e2e run ({record.outcome.value}): {record.recovery_action or ''}",
                    1,
                    record.end_time or _iso_now(),
                ])
        except Exception as exc:
            message = f"Failed to append experiment CSV export: {exc}"
            record.persistence_errors.append(message)
            record.errors.append(message)
            logger.exception(message)
            try:
                experiments.append(record.to_dict())
                atomic_write(experiments)
            except Exception as rewrite_exc:
                record.persistence_errors.append(f"Could not update JSON with CSV export error: {rewrite_exc}")
