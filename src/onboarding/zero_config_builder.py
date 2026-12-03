"""
Zero-Config Build & Ephemeral Sandbox Generator.

Automatically generates Dockerfile and Kubernetes deployment manifests
for ingested repositories that lack containerization, enabling rootless
Podman container builds and Kind / K8s sandbox deployments without manual config.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger("onboarding.zero_config")


def generate_zero_config_artifacts(
    workspace_path: Path,
    repo_name: str,
    services: List[str],
    languages: List[str],
    commit_sha: str = "HEAD",
) -> Dict[str, Any]:
    """
    Ensure repository has a valid Dockerfile and K8s YAML manifest.
    If missing, synthesizes them from detected language and service topology.
    """
    generated: List[str] = []
    deploy_dir = workspace_path / "deploy"
    deploy_dir.mkdir(parents=True, exist_ok=True)

    # 1. Check or generate Dockerfile
    dockerfile_path = workspace_path / "Dockerfile"
    if not dockerfile_path.exists():
        dockerfile_content = _synthesize_dockerfile(workspace_path, languages)
        dockerfile_path.write_text(dockerfile_content, encoding="utf-8")
        generated.append("Dockerfile")
        logger.info("Generated zero-config Dockerfile for %s", repo_name)

    # 2. Check or generate K8s deployment manifests
    k8s_manifest_path = deploy_dir / "zero_config_k8s.yaml"
    ephemeral_namespace = f"sandbox-{repo_name.lower()[:12]}-{commit_sha[:7]}"
    k8s_content = _synthesize_k8s_manifests(repo_name, services, ephemeral_namespace)
    k8s_manifest_path.write_text(k8s_content, encoding="utf-8")
    generated.append("deploy/zero_config_k8s.yaml")
    logger.info("Generated zero-config K8s manifests for %s (namespace: %s)", repo_name, ephemeral_namespace)

    return {
        "generated_artifacts": generated,
        "ephemeral_namespace": ephemeral_namespace,
        "dockerfile_path": str(dockerfile_path),
        "k8s_manifest_path": str(k8s_manifest_path),
    }


def _synthesize_dockerfile(workspace_path: Path, languages: List[str]) -> str:
    langs_lower = [lang.lower() for lang in languages]

    if "javascript" in langs_lower or "typescript" in langs_lower or (workspace_path / "package.json").exists():
        return """# Auto-generated Zero-Config Dockerfile (Node.js)
FROM node:18-alpine
WORKDIR /app
COPY package*.json ./
RUN npm install --omit=dev --silent || true
COPY . .
EXPOSE 3000
CMD ["node", "index.js"]
"""
    elif "python" in langs_lower or (workspace_path / "requirements.txt").exists():
        return """# Auto-generated Zero-Config Dockerfile (Python)
FROM python:3.11-slim
WORKDIR /app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt || true
COPY . .
EXPOSE 8080
CMD ["python", "app.py"]
"""
    elif "go" in langs_lower or (workspace_path / "go.mod").exists():
        return """# Auto-generated Zero-Config Dockerfile (Go)
FROM golang:1.21-alpine AS builder
WORKDIR /app
COPY go.* ./
RUN go mod download || true
COPY . .
RUN CGO_ENABLED=0 go build -o /app/server .
FROM alpine:3.18
WORKDIR /app
COPY --from=builder /app/server .
EXPOSE 8080
CMD ["/app/server"]
"""
    elif "java" in langs_lower or (workspace_path / "pom.xml").exists():
        return """# Auto-generated Zero-Config Dockerfile (Java)
FROM maven:3.9-eclipse-temurin-17 AS builder
WORKDIR /app
COPY pom.xml .
RUN mvn dependency:go-offline -B || true
COPY src ./src
RUN mvn package -DskipTests -B || true
FROM eclipse-temurin:17-jre-alpine
WORKDIR /app
COPY --from=builder /app/target/*.jar app.jar
EXPOSE 8080
CMD ["java", "-jar", "app.jar"]
"""
    else:
        return """# Auto-generated Zero-Config Dockerfile (Generic)
FROM alpine:3.18
WORKDIR /app
COPY . .
EXPOSE 8080
CMD ["sh", "-c", "echo 'Workload container active' && sleep infinity"]
"""


def _synthesize_k8s_manifests(repo_name: str, services: List[str], namespace: str) -> str:
    manifests: List[str] = [
        f"""apiVersion: v1
kind: Namespace
metadata:
  name: {namespace}
  labels:
    app.kubernetes.io/managed-by: devops-recovery-simulator
    sandbox.environment: ephemeral"""
    ]

    target_svcs = services if services else [f"{repo_name.lower()}-web"]
    for svc in target_svcs:
        is_web = any(w in svc.lower() for w in ("web", "frontend", "ui", "gateway"))
        is_db = any(w in svc.lower() for w in ("db", "mongo", "redis", "postgres", "sql"))
        port = 3000 if is_web else (27017 if is_db else 8080)

        manifests.append(f"""---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {svc}
  namespace: {namespace}
  labels:
    app: {svc}
    tier: {'gateway' if is_web else ('stateful' if is_db else 'core')}
spec:
  replicas: 1
  selector:
    matchLabels:
      app: {svc}
  template:
    metadata:
      labels:
        app: {svc}
    spec:
      containers:
      - name: {svc}
        image: localhost/sandbox/{svc}:latest
        imagePullPolicy: IfNotPresent
        ports:
        - containerPort: {port}
        resources:
          requests:
            cpu: "100m"
            memory: "128Mi"
          limits:
            cpu: "500m"
            memory: "512Mi"
---
apiVersion: v1
kind: Service
metadata:
  name: {svc}
  namespace: {namespace}
  labels:
    app: {svc}
spec:
  type: {'LoadBalancer' if is_web else 'ClusterIP'}
  ports:
  - port: {port}
    targetPort: {port}
  selector:
    app: {svc}""")

    return "\n".join(manifests)
