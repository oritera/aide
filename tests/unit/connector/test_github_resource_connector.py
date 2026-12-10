from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from intent_claw.connector.loader import ConnectorLoader
from intent_claw.workspace.github import load_yaml
from intent_config import AideConfig, ConfigManager


def _write_resource_connector(tmp_path: Path) -> tuple[object, object]:
    workspace = tmp_path
    connectors_dir = workspace / "connectors"
    connectors_dir.mkdir()
    code = load_yaml()["connector"]
    connector_path = connectors_dir / "github_connector.py"
    connector_path.write_text(code, encoding="utf-8")

    loader = ConnectorLoader(workspace)
    loader.discover()
    connector = loader.get("github-issues")
    assert connector is not None
    module = sys.modules[connector.__class__.__module__]
    return connector, module


@pytest.fixture
def _restore_config_manager_state():
    manager = ConfigManager()
    original_config = manager._config
    original_config_path = manager._config_path
    original_model = manager._model
    try:
        yield manager
    finally:
        manager._config = original_config
        manager._config_path = original_config_path
        manager._model = original_model


@pytest.fixture
def github_env(monkeypatch: pytest.MonkeyPatch, _restore_config_manager_state):
    for key in (
        "GITHUB_TOKEN",
        "GITHUB_ACTIONS",
        "GITHUB_EVENT_NAME",
        "GITHUB_EVENT_PATH",
        "GITHUB_REPOSITORY",
        "GITHUB_ISSUE_LABELS",
        "AIDE_GITHUB_POLL_CRON",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def github_config(github_env):
    config = AideConfig()
    config.claw.integrations["github"] = {
        "token": "test-token",
        "repo": "owner/repo",
        "labels": "aide",
    }
    ConfigManager().set_runtime_config(config)
    return config


@pytest.mark.asyncio
async def test_issue_comment_maps_to_issue_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_config,
):
    connector, _module = _write_resource_connector(tmp_path)
    payload_path = tmp_path / "event.json"
    payload_path.write_text(json.dumps({
        "sender": {"type": "User"},
        "issue": {"number": 7, "updated_at": "2026-03-13T00:00:00Z"},
        "comment": {"body": "follow-up"},
    }), encoding="utf-8")

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(payload_path))

    events = await connector.fetch()
    assert len(events) == 1
    assert events[0].key == "issue-7"
    assert events[0].content == "follow-up"
    assert events[0].metadata["issue_number"] == 7
    assert events[0].metadata["ingress_channel"] == "github"
    assert events[0].metadata["ingress_session_id"] == "owner/repo#7"
    assert events[0].metadata["hitl_target"]["session_id"] == "owner/repo#7"


@pytest.mark.asyncio
async def test_pr_issue_comment_resolves_branch_issue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_config,
):
    connector, module = _write_resource_connector(tmp_path)
    payload_path = tmp_path / "event.json"
    payload_path.write_text(json.dumps({
        "sender": {"type": "User"},
        "issue": {
            "number": 12,
            "updated_at": "2026-03-13T00:00:00Z",
            "pull_request": {"url": "https://api.github.com/repos/owner/repo/pulls/12"},
        },
        "comment": {"body": "please address review"},
    }), encoding="utf-8")

    async def _fake_get(url: str, token: str) -> dict:
        assert url.endswith("/pulls/12")
        assert token == "test-token"
        return {"head": {"ref": "aide-issue-42"}}

    monkeypatch.setattr(module, "_gh_api_get", _fake_get)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(payload_path))

    events = await connector.fetch()
    assert len(events) == 1
    assert events[0].key == "issue-42"
    assert events[0].content == "please address review"
    assert events[0].metadata["issue_number"] == 42
    assert events[0].metadata["ingress_channel"] == "github"
    assert events[0].metadata["ingress_session_id"] == "owner/repo#42"


@pytest.mark.asyncio
async def test_pr_review_comment_maps_to_issue_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_config,
):
    connector, _module = _write_resource_connector(tmp_path)
    payload_path = tmp_path / "event.json"
    payload_path.write_text(json.dumps({
        "sender": {"type": "User"},
        "pull_request": {
            "updated_at": "2026-03-13T00:00:00Z",
            "head": {"ref": "aide-issue-55"},
        },
        "comment": {
            "body": "nit: rename this",
            "path": "README.md",
            "line": 3,
        },
    }), encoding="utf-8")

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_review_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(payload_path))

    events = await connector.fetch()
    assert len(events) == 1
    assert events[0].key == "issue-55"
    assert "README.md" in events[0].content
    assert "nit: rename this" in events[0].content
    assert events[0].metadata["issue_number"] == 55
    assert events[0].metadata["ingress_channel"] == "github"
    assert events[0].metadata["ingress_session_id"] == "owner/repo#55"


@pytest.mark.asyncio
async def test_repository_env_overrides_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_config,
):
    connector, _module = _write_resource_connector(tmp_path)
    payload_path = tmp_path / "event.json"
    payload_path.write_text(json.dumps({
        "sender": {"type": "User"},
        "issue": {"number": 9, "updated_at": "2026-03-13T00:00:00Z"},
        "comment": {"body": "env override"},
    }), encoding="utf-8")

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(payload_path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "env/repo")

    events = await connector.fetch()

    assert len(events) == 1
    assert events[0].metadata["ingress_session_id"] == "env/repo#9"
