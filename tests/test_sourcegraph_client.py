"""
Unit tests for SourcegraphClient with mocked HTTP layer.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch
import pytest

from src.code_intelligence.config import CodeIntelligenceConfig
from src.code_intelligence.sourcegraph_client import SourcegraphClient


def test_sourcegraph_client_disabled_by_default():
    config = CodeIntelligenceConfig(
        sourcegraph_enabled=False,
        sourcegraph_url="https://sourcegraph.example.com",
        sourcegraph_token="sgp_fake",
    )
    client = SourcegraphClient(config=config)
    assert not client.is_available()
    assert client.search("query") == []
    assert client.get_file("foo.py") == ""
    assert client.find_references("symbol") == []


def test_sourcegraph_client_unreachable():
    config = CodeIntelligenceConfig(
        sourcegraph_enabled=True,
        sourcegraph_url="https://invalid.sourcegraph.local",
        sourcegraph_token="sgp_fake",
    )
    client = SourcegraphClient(config=config)
    # Mock requests.get raising connection error
    with patch.object(client._requests, "get", side_effect=Exception("Connection refused")):
        assert not client.is_available()
        assert client.search("test") == []


def test_sourcegraph_client_streaming_search_mock():
    config = CodeIntelligenceConfig(
        sourcegraph_enabled=True,
        sourcegraph_url="https://sourcegraph.example.com",
        sourcegraph_token="sgp_fake",
        sourcegraph_repository="github.com/org/repo",
    )
    client = SourcegraphClient(config=config)

    # Mock ping response
    mock_ping = MagicMock()
    mock_ping.status_code = 200

    # Mock streaming response
    mock_stream = MagicMock()
    mock_stream.status_code = 200
    mock_stream.iter_lines.return_value = [
        b"event: matches",
        b'data: [{"type": "content", "path": "src/main.py", "repository": "github.com/org/repo", "lineMatches": [{"lineNumber": 15, "line": "def process():"}]}]',
        b"event: done",
        b"data: {}",
    ]

    with patch.object(client._requests, "get", side_effect=[mock_ping, mock_stream]):
        assert client.is_available()
        results = client.search("process", limit=5)
        assert len(results) == 1
        res = results[0]
        assert res.file_path == "src/main.py"
        assert res.line_start == 15
        assert res.source == "sourcegraph"
        assert "process" in res.snippet


def test_sourcegraph_client_get_file_mock():
    config = CodeIntelligenceConfig(
        sourcegraph_enabled=True,
        sourcegraph_url="https://sourcegraph.example.com",
        sourcegraph_token="sgp_fake",
        sourcegraph_repository="github.com/org/repo",
    )
    client = SourcegraphClient(config=config)

    mock_ping = MagicMock()
    mock_ping.status_code = 200

    mock_post = MagicMock()
    mock_post.status_code = 200
    mock_post.json.return_value = {
        "data": {
            "repository": {
                "commit": {
                    "blob": {
                        "content": "print('hello from sourcegraph')"
                    }
                }
            }
        }
    }

    with patch.object(client._requests, "get", return_value=mock_ping):
        with patch.object(client._requests, "post", return_value=mock_post):
            content = client.get_file("src/test.py")
            assert content == "print('hello from sourcegraph')"
