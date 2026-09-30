"""
Sourcegraph Adapter — optional external code intelligence backend.

This adapter uses Sourcegraph's stable REST-based Code Search API
(the `/.api/search/stream` streaming endpoint and `/.api/graphql` for
symbol/reference lookups). The streaming search endpoint is the recommended
integration path for code search per Sourcegraph's documentation.

Fallback strategy (implemented in service.py, not here):
  If Sourcegraph is disabled, unreachable, or returns an error,
  CodeIntelligenceService automatically falls back to local analysis.
  This adapter's job is only to communicate with Sourcegraph; it does NOT
  attempt to run local analysis itself.

Security:
  - Token is NEVER logged
  - Paths are validated before use
  - Requests use a configurable timeout

Configuration (see config.py / .env.example):
  SOURCEGRAPH_ENABLED=true
  SOURCEGRAPH_URL=https://sourcegraph.com
  SOURCEGRAPH_TOKEN=sgp_YOUR_TOKEN_HERE
  SOURCEGRAPH_REPOSITORY=github.com/org/repo
  SOURCEGRAPH_TIMEOUT=10
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from src.code_intelligence.config import CodeIntelligenceConfig, CODE_INTEL
from src.code_intelligence.models import (
    CodeSearchResult,
    ReferenceInfo,
    RepositorySummary,
    SymbolInfo,
)

logger = logging.getLogger(__name__)


class SourcegraphError(Exception):
    """Raised for Sourcegraph API errors (never exposes tokens)."""


class SourcegraphClient:
    """
    Adapter for the Sourcegraph code intelligence API.

    Uses two complementary Sourcegraph APIs:
    1. /.api/search/stream  — streaming search (recommended for code search)
    2. /.api/graphql        — symbol/reference lookups (LSIF/SCIP data)

    If 'requests' is not installed, is_available() returns False and all
    methods return empty results without raising.
    """

    def __init__(self, config: CodeIntelligenceConfig = CODE_INTEL):
        self._config = config
        self._available: Optional[bool] = None
        self._requests = self._try_import_requests()

    # ------------------------------------------------------------------ #
    # Availability check
    # ------------------------------------------------------------------ #

    def is_available(self) -> bool:
        """
        Return True only when:
          1. SOURCEGRAPH_ENABLED=true
          2. URL and token are configured
          3. Sourcegraph instance is reachable
        """
        if not self._config.sourcegraph_is_configured():
            return False
        if self._requests is None:
            logger.debug("SourcegraphClient: 'requests' library not available")
            return False
        if self._available is not None:
            return self._available

        try:
            resp = self._requests.get(
                urljoin(self._config.sourcegraph_url, "/.api/src-cli/versions.json"),
                headers=self._headers(),
                timeout=self._config.sourcegraph_timeout,
            )
            self._available = resp.status_code < 500
        except Exception as e:
            logger.debug("Sourcegraph ping failed: %s", type(e).__name__)
            self._available = False
        return self._available

    # ------------------------------------------------------------------ #
    # Search
    # ------------------------------------------------------------------ #

    def search(
        self,
        query: str,
        repo_filter: Optional[str] = None,
        limit: int = 20,
    ) -> List[CodeSearchResult]:
        """
        Search code using the Sourcegraph streaming search API.
        Returns up to `limit` results.
        """
        if not self.is_available():
            return []

        repo = repo_filter or self._config.sourcegraph_repository
        sg_query = f"repo:{repo} {query}" if repo else query

        try:
            resp = self._requests.get(
                urljoin(self._config.sourcegraph_url, "/.api/search/stream"),
                headers={**self._headers(), "Accept": "text/event-stream"},
                params={"q": sg_query, "v": "V3", "display": str(limit)},
                timeout=self._config.sourcegraph_timeout,
                stream=True,
            )
            resp.raise_for_status()
        except Exception as e:
            logger.warning("Sourcegraph search failed: %s", type(e).__name__)
            self._available = False  # mark as unavailable for this session
            return []

        return self._parse_stream_results(resp, limit)

    # ------------------------------------------------------------------ #
    # File retrieval
    # ------------------------------------------------------------------ #

    def get_file(
        self,
        file_path: str,
        repo: Optional[str] = None,
        revision: str = "HEAD",
    ) -> str:
        """Retrieve file content via Sourcegraph GraphQL API."""
        if not self.is_available():
            return ""

        repo_name = repo or self._config.sourcegraph_repository
        if not repo_name:
            return ""

        query = """
        query GetFileContent($repo: String!, $rev: String!, $path: String!) {
            repository(name: $repo) {
                commit(rev: $rev) {
                    blob(path: $path) {
                        content
                    }
                }
            }
        }
        """
        result = self._graphql(query, {"repo": repo_name, "rev": revision, "path": file_path})
        if result:
            try:
                return result["data"]["repository"]["commit"]["blob"]["content"] or ""
            except (KeyError, TypeError):
                pass
        return ""

    # ------------------------------------------------------------------ #
    # References
    # ------------------------------------------------------------------ #

    def find_references(
        self,
        symbol: str,
        repo: Optional[str] = None,
    ) -> List[ReferenceInfo]:
        """Find references using Sourcegraph symbol search API."""
        if not self.is_available():
            return []

        repo_name = repo or self._config.sourcegraph_repository
        sg_query = f"repo:{repo_name} {symbol} type:symbol" if repo_name else f"{symbol} type:symbol"

        results = self.search(sg_query, limit=20)
        return [
            ReferenceInfo(
                symbol=symbol,
                file_path=r.file_path,
                line=r.line_start,
                context=r.snippet,
                source="sourcegraph",
            )
            for r in results
        ]

    # ------------------------------------------------------------------ #
    # Repository metadata
    # ------------------------------------------------------------------ #

    def repository_metadata(self, repo: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Fetch basic repository metadata from Sourcegraph."""
        if not self.is_available():
            return None

        repo_name = repo or self._config.sourcegraph_repository
        if not repo_name:
            return None

        query = """
        query RepoMeta($name: String!) {
            repository(name: $name) {
                name
                description
                defaultBranch { name }
                stars
            }
        }
        """
        result = self._graphql(query, {"name": repo_name})
        if result:
            try:
                return result["data"]["repository"]
            except (KeyError, TypeError):
                pass
        return None

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _headers(self) -> Dict[str, str]:
        """Build auth headers. Token is never logged."""
        return {
            "Authorization": f"token {self._config.sourcegraph_token}",
            "Content-Type": "application/json",
        }

    def _graphql(
        self, query: str, variables: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Execute a Sourcegraph GraphQL query."""
        if self._requests is None:
            return None
        try:
            resp = self._requests.post(
                urljoin(self._config.sourcegraph_url, "/.api/graphql"),
                headers=self._headers(),
                json={"query": query, "variables": variables or {}},
                timeout=self._config.sourcegraph_timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            if "errors" in data:
                logger.debug("Sourcegraph GraphQL errors: %d error(s)", len(data["errors"]))
            return data
        except Exception as e:
            logger.warning("Sourcegraph GraphQL failed: %s", type(e).__name__)
            self._available = False
            return None

    def _parse_stream_results(self, resp, limit: int) -> List[CodeSearchResult]:
        """Parse Sourcegraph event-stream search response."""
        results: List[CodeSearchResult] = []
        try:
            for raw_line in resp.iter_lines():
                if len(results) >= limit:
                    break
                if raw_line is None:
                    continue
                if isinstance(raw_line, bytes):
                    line = raw_line.decode("utf-8", errors="replace").strip()
                else:
                    line = str(raw_line).strip()

                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "{}":
                    continue
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                if isinstance(payload, list):
                    matches = payload
                elif isinstance(payload, dict):
                    matches = payload.get("Results") or payload.get("results") or []
                else:
                    matches = []

                for match in matches:
                    if len(results) >= limit:
                        break
                    if not isinstance(match, dict):
                        continue
                    try:
                        fm = match.get("file") if isinstance(match.get("file"), dict) else {}
                        file_path = match.get("path") or fm.get("path", "")
                        repo = match.get("repository") or fm.get("repository", {}).get("name", "")
                        lm = match.get("lineMatches") or match.get("matches") or []
                        if not lm and match.get("line"):
                            lm = [{"line": match.get("line"), "lineNumber": match.get("lineNumber", 1)}]

                        for lmatch in lm:
                            lineno = lmatch.get("lineNumber", 1)
                            snippet = lmatch.get("preview") or lmatch.get("line") or ""
                            results.append(CodeSearchResult(
                                repository=str(repo),
                                file_path=str(file_path),
                                line_start=int(lineno),
                                line_end=int(lineno),
                                snippet=str(snippet).strip(),
                                relevance=0.80,
                                source="sourcegraph",
                            ))
                            if len(results) >= limit:
                                break
                    except (KeyError, TypeError, ValueError):
                        continue
        except Exception as e:
            logger.warning("Stream parse error: %s", type(e).__name__)
        return results

    @staticmethod
    def _try_import_requests():
        """Import requests lazily — avoids hard dep if unused."""
        try:
            import requests
            return requests
        except ImportError:
            return None
