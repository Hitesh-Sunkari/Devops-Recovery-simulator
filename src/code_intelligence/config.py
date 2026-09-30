"""
Code Intelligence configuration.

Follows the EXACT same pattern used throughout this project in src/config.py:
- frozen dataclasses (immutable after construction)
- environment variable loading via python-dotenv
- safe defaults so the system works out-of-the-box without any external services

Environment variables:

SOURCEGRAPH_ENABLED      - Enable Sourcegraph backend (default: false)
SOURCEGRAPH_URL          - Sourcegraph instance URL
SOURCEGRAPH_TOKEN        - Sourcegraph personal access token (never logged)
SOURCEGRAPH_REPOSITORY   - Target repository in Sourcegraph (e.g. github.com/org/repo)
SOURCEGRAPH_TIMEOUT      - HTTP timeout in seconds (default: 10)
CI_REPO_ROOT             - Repository root for local analysis (default: .)
CI_INDEX_ON_STARTUP      - Build symbol index on service init (default: true)
CI_MAX_FILE_SIZE_KB      - Skip files larger than this threshold (default: 512)
"""
from __future__ import annotations
import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class CodeIntelligenceConfig:
    """Immutable configuration for the Code Intelligence subsystem.

    Follows the same frozen-dataclass + env-var pattern as ModelConfig,
    KubernetesConfig, etc. in src/config.py.
    """

    # Sourcegraph backend
    sourcegraph_enabled: bool = (
        os.getenv("SOURCEGRAPH_ENABLED", "false").lower() == "true"
    )
    sourcegraph_url: str = os.getenv("SOURCEGRAPH_URL", "")
    # NOTE: token is never logged — consumers must treat this as a secret
    sourcegraph_token: str = os.getenv("SOURCEGRAPH_TOKEN", "")
    sourcegraph_repository: str = os.getenv("SOURCEGRAPH_REPOSITORY", "")
    sourcegraph_timeout: int = int(os.getenv("SOURCEGRAPH_TIMEOUT", "10"))

    # Local analysis
    repo_root: str = os.getenv("CI_REPO_ROOT", ".")
    index_on_startup: bool = (
        os.getenv("CI_INDEX_ON_STARTUP", "true").lower() == "true"
    )
    max_file_size_kb: int = int(os.getenv("CI_MAX_FILE_SIZE_KB", "512"))

    def sourcegraph_is_configured(self) -> bool:
        """True only if Sourcegraph is enabled AND URL/token are provided."""
        return (
            self.sourcegraph_enabled
            and bool(self.sourcegraph_url)
            and bool(self.sourcegraph_token)
        )

    def redacted_repr(self) -> str:
        """Safe string representation that never exposes the token."""
        return (
            f"CodeIntelligenceConfig("
            f"sourcegraph_enabled={self.sourcegraph_enabled}, "
            f"sourcegraph_url={self.sourcegraph_url!r}, "
            f"sourcegraph_token='***REDACTED***', "
            f"sourcegraph_repository={self.sourcegraph_repository!r}, "
            f"repo_root={self.repo_root!r})"
        )


# Module-level singleton — imported by service.py and other consumers
CODE_INTEL = CodeIntelligenceConfig()
