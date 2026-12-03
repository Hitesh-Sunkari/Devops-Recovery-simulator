"""
Manifest and Capability Detector (Phase 3.1).

Statically inspects an ingested repository tree to discover:
  - Languages: Python, JavaScript/TypeScript, Go, Java, etc.
  - Package/Dependency managers
  - Containerization manifests: Dockerfiles
  - Orchestration manifests: Docker Compose, Kubernetes, Kustomize, Helm
  - Telemetry configurations: Prometheus, OpenTelemetry, Istio

ACADEMIC INTEGRITY INVARIANT:
  Static detection of a Dockerfile or Kubernetes YAML does NOT mean the application
  is deployable or verified at runtime. `runtime_verified` is strictly decoupled
  from static manifest discovery.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Dict, List, Set

from src.onboarding.models import ManifestSummary, RepositoryCapabilities

logger = logging.getLogger("onboarding.manifest_detector")

# Directories to skip entirely during manifest traversal
_SKIP_DIRS: Set[str] = {
    ".git", ".venv", "venv", "env", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache",
    "build", "dist", ".idea", ".vscode", ".tox",
}

# Known language file indicators
_LANGUAGE_INDICATORS: Dict[str, List[str]] = {
    "python": [
        "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg",
        "Pipfile", "environment.yml", "Pipfile.lock",
    ],
    "javascript": [
        "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    ],
    "typescript": [
        "tsconfig.json", "tsconfig.base.json",
    ],
    "go": [
        "go.mod", "go.sum",
    ],
    "java": [
        "pom.xml", "build.gradle", "build.gradle.kts", "gradlew", "mvnw",
    ],
    "csharp": [
        "*.csproj", "*.sln",
    ],
    "rust": [
        "Cargo.toml", "Cargo.lock",
    ],
}


class ManifestDetector:
    """Discovers configuration manifests and infrastructure capabilities in a repository."""

    def __init__(self, repo_root: Path | str, max_depth: int = 8) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.max_depth = max_depth

    def detect_capabilities(self) -> RepositoryCapabilities:
        """Scan repository and return structured capabilities."""
        if not self.repo_root.exists() or not self.repo_root.is_dir():
            return RepositoryCapabilities(
                verification_notes=[f"Repository root does not exist or is not a directory: {self.repo_root}"]
            )

        manifests = ManifestSummary()
        detected_languages: Set[str] = set()
        detected_services: Set[str] = set()
        telemetry_types: Set[str] = set()

        root_depth = len(self.repo_root.parts)

        for dirpath, dirnames, filenames in os.walk(self.repo_root):
            # Prune skipped directories
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]

            current_depth = len(Path(dirpath).parts) - root_depth
            if current_depth > self.max_depth:
                dirnames.clear()
                continue

            rel_dir = os.path.relpath(dirpath, self.repo_root).replace("\\", "/")
            if rel_dir == ".":
                rel_dir = ""

            for fname in filenames:
                rel_path = f"{rel_dir}/{fname}".lstrip("/")
                lower_name = fname.lower()

                # 1. Detect Languages & Package Manifests
                for lang, indicators in _LANGUAGE_INDICATORS.items():
                    for ind in indicators:
                        if lower_name == ind or (ind.startswith("*.") and lower_name.endswith(ind[1:])):
                            detected_languages.add(lang)
                            manifests.package_manifests.append(rel_path)

                # Extension-based language hints
                if lower_name.endswith(".py"):
                    detected_languages.add("python")
                elif lower_name.endswith(".ts") or lower_name.endswith(".tsx"):
                    detected_languages.add("typescript")
                elif lower_name.endswith(".js") or lower_name.endswith(".jsx"):
                    detected_languages.add("javascript")
                elif lower_name.endswith(".go"):
                    detected_languages.add("go")
                elif lower_name.endswith(".java"):
                    detected_languages.add("java")

                # 2. Detect Dockerfiles
                if lower_name == "dockerfile" or lower_name.startswith("dockerfile.") or lower_name.endswith(".dockerfile"):
                    manifests.dockerfiles.append(rel_path)
                    # Infer service name from parent directory or file suffix
                    svc_name = self._infer_service_from_path(rel_path)
                    if svc_name:
                        detected_services.add(svc_name)

                # 3. Detect Docker Compose
                if lower_name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
                    manifests.docker_compose_files.append(rel_path)

                # 4. Detect Kustomize
                if lower_name in ("kustomization.yaml", "kustomization.yml", "kustomization"):
                    manifests.kustomize_files.append(rel_path)

                # 5. Detect Helm Charts
                if lower_name in ("chart.yaml", "chart.yml"):
                    manifests.helm_charts.append(rel_path)

                # 6. Detect Kubernetes Manifests (YAML inspection)
                if lower_name.endswith(".yaml") or lower_name.endswith(".yml"):
                    if self._is_kubernetes_manifest(dirpath, fname):
                        manifests.kubernetes_manifests.append(rel_path)
                    if self._is_telemetry_config(dirpath, fname):
                        manifests.telemetry_configs.append(rel_path)
                        t_type = self._classify_telemetry_type(dirpath, fname)
                        if t_type:
                            telemetry_types.add(t_type)

        # Infer additional service directories (e.g. src/cartservice, services/frontend)
        for svc in self._detect_service_directories():
            detected_services.add(svc)

        has_container = (
            len(manifests.dockerfiles) > 0
            or len(manifests.docker_compose_files) > 0
            or len(manifests.kubernetes_manifests) > 0
        )
        has_k8s = len(manifests.kubernetes_manifests) > 0 or len(manifests.kustomize_files) > 0 or len(manifests.helm_charts) > 0
        has_compose = len(manifests.docker_compose_files) > 0
        has_orchestration = has_k8s or has_compose
        has_telemetry = len(manifests.telemetry_configs) > 0

        notes: List[str] = [
            f"Detected {len(manifests.dockerfiles)} Dockerfile(s) and {len(manifests.kubernetes_manifests)} Kubernetes manifest(s).",
            "Manifest presence indicates infrastructure blueprint, NOT runtime readiness.",
            "Runtime verification must be confirmed via live adapter probe before chaos testing.",
        ]

        return RepositoryCapabilities(
            detected_languages=sorted(detected_languages),
            manifests=manifests,
            detected_services=sorted(detected_services),
            has_container_support=has_container,
            has_orchestration_support=has_orchestration,
            has_k8s_support=has_k8s,
            has_compose_support=has_compose,
            has_telemetry_config=has_telemetry,
            detected_telemetry_types=sorted(telemetry_types),
            config_only_analysis_available=True,
            runtime_verified=False,  # Unverified until active adapter probe
            verification_notes=notes,
        )

    def _is_kubernetes_manifest(self, dirpath: str, filename: str) -> bool:
        """Lightweight static check for Kubernetes manifest structure without external dependencies."""
        fpath = Path(dirpath) / filename
        try:
            # Inspect first 8KB for standard Kubernetes headers
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read(8192)
                if "kind:" in content and ("apiVersion:" in content or "metadata:" in content):
                    k8s_kinds = {
                        "Deployment", "Service", "Pod", "StatefulSet",
                        "DaemonSet", "ConfigMap", "Secret", "Namespace",
                        "Ingress", "HorizontalPodAutoscaler", "VirtualService",
                        "DestinationRule", "CronJob", "Job", "Gateway",
                        "ServiceMonitor", "PodMonitor", "NetworkPolicy", "Rollout",
                    }
                    return any(f"kind: {k}" in content or f"kind: '{k}'" in content or f'kind: "{k}"' in content for k in k8s_kinds)
        except Exception:
            pass
        return False

    def _is_telemetry_config(self, dirpath: str, filename: str) -> bool:
        """Check for Prometheus, OpenTelemetry, or Istio metrics config."""
        lower = filename.lower()
        if any(token in lower for token in ("prometheus", "otel", "grafana", "metrics", "tracing")):
            return True
        fpath = Path(dirpath) / filename
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read(4096)
                if any(k in content for k in ("prometheus.io/scrape", "prometheus.io/port", "otel-collector", "telemetry.istio.io")):
                    return True
        except Exception:
            pass
        return False

    def _classify_telemetry_type(self, dirpath: str, filename: str) -> str:
        lower = filename.lower()
        if "prometheus" in lower:
            return "prometheus"
        if "otel" in lower or "opentelemetry" in lower:
            return "opentelemetry"
        if "istio" in lower:
            return "istio"
        return "custom_metrics"

    def _infer_service_from_path(self, rel_path: str) -> Optional[str]:
        parts = Path(rel_path).parts
        if len(parts) >= 2:
            candidate = parts[0]
            if candidate in ("src", "services", "apps", "microservices") and len(parts) >= 3:
                return parts[1]
            if candidate not in ("deploy", "kubernetes", "manifests", "k8s", "helm", "docker", ".github"):
                return candidate
        return None

    def _detect_service_directories(self) -> List[str]:
        services = []
        for prefix in ("src", "services", "apps"):
            target_dir = self.repo_root / prefix
            if target_dir.exists() and target_dir.is_dir():
                for sub in target_dir.iterdir():
                    if sub.is_dir() and not sub.name.startswith((".", "_")) and sub.name not in _SKIP_DIRS:
                        services.append(sub.name)
        return services
