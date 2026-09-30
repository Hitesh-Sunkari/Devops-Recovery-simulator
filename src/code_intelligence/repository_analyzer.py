"""
Repository analyzer — discovers source structure and builds a RepositorySummary.

Responsibilities:
- Walk the repository directory tree (respecting ignore rules)
- Identify source files by language/extension
- Detect test directories, config files, dependency manifests
- Identify top-level Python packages
- Infer logical services from directory structure
- Return a structured RepositorySummary

Does NOT scan:
  .venv/, venv/, env/, .git/, node_modules/, __pycache__/, build/, dist/
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import List, Set

from src.code_intelligence.models import RepositorySummary

# Directories to skip entirely during traversal
_SKIP_DIRS: Set[str] = {
    ".venv", "venv", "env", ".env",
    ".git", ".hg", ".svn",
    "__pycache__", ".mypy_cache", ".pytest_cache",
    "node_modules",
    "build", "dist", ".eggs", "*.egg-info",
    ".tox", ".nox",
    "htmlcov", ".coverage",
}

# Language detection by extension
_EXTENSION_TO_LANG: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".rs": "rust",
    ".rb": "ruby",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".c": "c",
    ".sh": "shell",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".md": "markdown",
}

_DEPENDENCY_FILES = {
    "requirements.txt", "requirements-dev.txt", "requirements-test.txt",
    "setup.py", "setup.cfg", "pyproject.toml", "Pipfile", "Pipfile.lock",
    "package.json", "package-lock.json", "yarn.lock",
    "go.mod", "go.sum",
    "Cargo.toml", "Cargo.lock",
    "pom.xml", "build.gradle",
}

_CONFIG_FILES = {
    ".env.example", ".env.sample", "config.yaml", "config.yml", "config.toml",
    "settings.py", "settings.yaml", ".flake8", ".pylintrc", "mypy.ini",
    "pytest.ini", "tox.ini", "Makefile", "Dockerfile", "docker-compose.yml",
    "docker-compose.yaml", ".github",
}


class RepositoryAnalyzer:
    """Analyzes the structure of a repository and produces a RepositorySummary."""

    def __init__(self, repo_root: str = ".", max_file_size_kb: int = 512):
        self.repo_root = str(Path(repo_root).resolve())
        self.max_file_size_kb = max_file_size_kb
        self._summary: RepositorySummary | None = None

    def analyze(self) -> RepositorySummary:
        """Walk the repo and build a RepositorySummary. Cached after first call."""
        if self._summary is not None:
            return self._summary

        languages: Set[str] = set()
        source_dirs: Set[str] = set()
        test_dirs: Set[str] = set()
        config_files: List[str] = []
        dep_files: List[str] = []
        top_level_packages: Set[str] = set()
        total_files = 0
        total_source_files = 0
        python_files = 0

        root = Path(self.repo_root)

        for dirpath, dirnames, filenames in os.walk(root):
            # Prune skip directories in-place
            dirnames[:] = [
                d for d in dirnames
                if d not in _SKIP_DIRS and not d.endswith(".egg-info")
            ]

            rel_dir = Path(dirpath).relative_to(root)
            rel_dir_str = str(rel_dir)

            for filename in filenames:
                total_files += 1
                ext = Path(filename).suffix.lower()
                lang = _EXTENSION_TO_LANG.get(ext)

                if lang and lang not in ("yaml", "json", "toml", "markdown", "shell"):
                    total_source_files += 1
                    languages.add(lang)
                    if lang == "python":
                        python_files += 1

                if lang and lang not in ("yaml", "json", "toml", "markdown"):
                    if rel_dir_str.startswith("test") or "test" in rel_dir_str.split(os.sep):
                        test_dirs.add(rel_dir_str)
                    elif rel_dir_str not in (".", ""):
                        source_dirs.add(rel_dir_str.split(os.sep)[0])

                if filename in _DEPENDENCY_FILES:
                    dep_files.append(str(rel_dir / filename))

                if filename in _CONFIG_FILES or Path(filename).stem in {
                    f.split(".")[0] for f in _CONFIG_FILES
                }:
                    config_files.append(str(rel_dir / filename))

            # Detect top-level Python packages (__init__.py in immediate children)
            if Path(dirpath).parent == root:
                if "__init__.py" in filenames:
                    top_level_packages.add(Path(dirpath).name)

        services = self._infer_services(root, top_level_packages)

        self._summary = RepositorySummary(
            repository_root=self.repo_root,
            languages=sorted(languages),
            source_directories=sorted(source_dirs),
            test_directories=sorted(test_dirs),
            configuration_files=sorted(set(config_files)),
            dependency_files=sorted(set(dep_files)),
            total_files=total_files,
            total_source_files=total_source_files,
            python_files=python_files,
            services_detected=sorted(services),
            top_level_packages=sorted(top_level_packages),
        )
        return self._summary

    def get_python_files(self) -> List[str]:
        """Return all Python source files in the repository (excluding skip dirs)."""
        result = []
        root = Path(self.repo_root)
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                if fn.endswith(".py"):
                    result.append(str(Path(dirpath) / fn))
        return result

    def _infer_services(self, root: Path, packages: Set[str]) -> List[str]:
        """Infer logical services from directory structure."""
        services: Set[str] = set()

        # Look for agent-like subdirectories
        agents_dir = root / "src" / "agents"
        if agents_dir.exists():
            for item in agents_dir.iterdir():
                if item.suffix == ".py" and item.stem != "__init__":
                    services.add(f"agent:{item.stem}")

        # Look for top-level service directories (common patterns)
        for candidate in ["services", "apps", "microservices", "components"]:
            svc_dir = root / candidate
            if svc_dir.exists() and svc_dir.is_dir():
                for item in svc_dir.iterdir():
                    if item.is_dir():
                        services.add(item.name)

        return sorted(services)
