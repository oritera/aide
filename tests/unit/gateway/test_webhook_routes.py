"""Tests for per-channel webhook routes."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from intent_claw.channels.base import BaseChannel
from intent_claw.gateway.routes.webhooks import webhook_router
from intent_claw.models.ingress import SourceConfig


class _StubChannel(BaseChannel):
    """Minimal channel that supports webhooks."""

    def __init__(self) -> None:
        super().__init__(SourceConfig(name="stub"))

    async def start(self, event_bus):
        pass

    async def stop(self):
        pass

    async def send(self, msg):
        pass

    @property
    def webhook_path(self) -> str | None:
        return "stub"

    async def verify_webhook(self, headers, body):
        return headers.get("x-valid") == "true"

    async def handle_webhook(self, headers, body):
        data = json.loads(body)
        return {"received": data.get("text", "")}


class _NoWebhookChannel(BaseChannel):
    """Channel without webhook support."""

    def __init__(self) -> None:
        super().__init__(SourceConfig(name="nowebhook"))

    async def start(self, event_bus):
        pass

    async def stop(self):
        pass

    async def send(self, msg):
        pass


def _make_app(channels: dict) -> FastAPI:
    app = FastAPI()
    cm = MagicMock()
    cm._channels = channels
    from intent_claw.gateway.deps import AppDependencies
    app.state.deps = AppDependencies(
        workspace_manager=MagicMock(),
        event_bus=MagicMock(),
        cron_scheduler=MagicMock(),
        channel_manager=cm,
    )
    app.include_router(webhook_router)
    return app


class TestWebhookRoutes:
    def test_webhook_unknown_channel(self):
        app = _make_app({})
        client = TestClient(app)
        resp = client.post("/webhooks/unknown", content=b"{}")
        assert resp.status_code == 404
        assert "unknown" in resp.json()["detail"]

    def test_webhook_no_support(self):
        ch = _NoWebhookChannel()
        app = _make_app({"nowebhook": ch})
        client = TestClient(app)
        resp = client.post("/webhooks/nowebhook", content=b"{}")
        assert resp.status_code == 400
        assert "does not support" in resp.json()["detail"]

    def test_webhook_signature_fail(self):
        ch = _StubChannel()
        app = _make_app({"stub": ch})
        client = TestClient(app)
        resp = client.post(
            "/webhooks/stub",
            content=json.dumps({"text": "hello"}).encode(),
            headers={"x-valid": "false"},
        )
        assert resp.status_code == 403

    def test_webhook_valid(self):
        ch = _StubChannel()
        app = _make_app({"stub": ch})
        client = TestClient(app)
        resp = client.post(
            "/webhooks/stub",
            content=json.dumps({"text": "hello"}).encode(),
            headers={"x-valid": "true"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"received": "hello"}

    def test_webhook_dingtalk_valid(self):
        """Test DingTalk webhook happy path (no signature = stream mode)."""
        from intent_claw.channels.config import DingTalkConfig
        from intent_claw.channels.dingtalk import DingTalkChannel

        config = DingTalkConfig(name="dingtalk", client_id="test_id", client_secret="test_secret")

        with patch("intent_claw.channels.dingtalk.DINGTALK_AVAILABLE", False):
            ch = DingTalkChannel(config)
            ch._event_bus = MagicMock()
            ch._event_bus.submit_input = MagicMock()

        app = _make_app({"dingtalk": ch})
        client = TestClient(app)
        body = json.dumps({
            "text": {"content": "hello"},
            "senderStaffId": "user123",
        })
        resp = client.post("/webhooks/dingtalk", content=body.encode())
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    def test_webhook_feishu_challenge(self):
        """Test Feishu verification challenge response."""
        from intent_claw.channels.config import FeishuConfig
        from intent_claw.channels.feishu import FeishuChannel

        config = FeishuConfig(name="feishu", app_id="test", app_secret="test")

        ch = FeishuChannel(config)
        app = _make_app({"feishu": ch})
        client = TestClient(app)
        body = json.dumps({"challenge": "test_challenge_token"})
        resp = client.post("/webhooks/feishu", content=body.encode())
        assert resp.status_code == 200
        assert resp.json() == {"challenge": "test_challenge_token"}

    def test_webhook_telegram_valid(self):
        """Test Telegram webhook happy path (no secret = polling mode)."""
        from intent_claw.channels.config import TelegramConfig
        from intent_claw.channels.telegram import TelegramChannel

        config = TelegramConfig(name="telegram", token="test_token")

        ch = TelegramChannel(config)
        ch._event_bus = MagicMock()
        ch._event_bus.submit_input = MagicMock()

        app = _make_app({"telegram": ch})
        client = TestClient(app)
        body = json.dumps({
            "message": {
                "text": "hello",
                "from": {"id": 12345},
                "chat": {"id": 67890},
            }
        })
        resp = client.post("/webhooks/telegram", content=body.encode())
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    @pytest.mark.asyncio
    async def test_github_issue_comment_maps_pr_to_issue_session(self):
        from intent_claw.channels.config import GitHubConfig
        from intent_claw.channels.github import GitHubChannel

        ch = GitHubChannel(GitHubConfig(name="github", token="test-token"))
        ch._handle_message = AsyncMock()  # type: ignore[method-assign]
        ch._resolve_issue_from_pr = AsyncMock(return_value=42)  # type: ignore[method-assign]

        payload = {
            "action": "created",
            "sender": {"type": "User", "login": "alice"},
            "repository": {"full_name": "owner/repo"},
            "issue": {
                "number": 12,
                "pull_request": {"url": "https://api.github.com/repos/owner/repo/pulls/12"},
            },
            "comment": {"id": 9, "body": "please address this"},
        }
        result = await ch.handle_webhook({"x-github-event": "issue_comment"}, json.dumps(payload).encode())

        assert result["status"] == "ok"
        assert result["session_id"] == "owner/repo#42"
        ch._handle_message.assert_awaited_once()
        kwargs = ch._handle_message.await_args.kwargs
        assert kwargs["session_id"] == "owner/repo#42"
        assert kwargs["metadata"]["issue_number"] == 42
        assert kwargs["metadata"]["hitl_target"]["session_id"] == "owner/repo#42"

    @pytest.mark.asyncio
    async def test_github_pr_review_comment_maps_to_issue_session(self):
        from intent_claw.channels.config import GitHubConfig
        from intent_claw.channels.github import GitHubChannel

        ch = GitHubChannel(GitHubConfig(name="github", token="test-token"))
        ch._handle_message = AsyncMock()  # type: ignore[method-assign]

        payload = {
            "action": "created",
            "sender": {"type": "User", "login": "alice"},
            "repository": {"full_name": "owner/repo"},
            "pull_request": {"number": 12, "head": {"ref": "aide-issue-55"}},
            "comment": {"id": 10, "body": "nit: rename this", "path": "README.md", "line": 3},
        }
        result = await ch.handle_webhook(
            {"x-github-event": "pull_request_review_comment"},
            json.dumps(payload).encode(),
        )

        assert result["status"] == "ok"
        assert result["session_id"] == "owner/repo#55"
        kwargs = ch._handle_message.await_args.kwargs
        assert kwargs["session_id"] == "owner/repo#55"
        assert "README.md" in kwargs["content"]
