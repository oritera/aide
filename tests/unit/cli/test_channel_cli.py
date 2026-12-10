from __future__ import annotations

from typer.testing import CliRunner

from aide.cli.cmd.channel import channel_app
from aide.cli.cmd.workspace import workspace_app


runner = CliRunner()


def test_channel_types_lists_registered_types(monkeypatch) -> None:
    monkeypatch.setattr(
        "intent_claw.channels.config.list_channel_types",
        lambda: ["github", "webhook"],
    )

    result = runner.invoke(channel_app, ["types"])

    assert result.exit_code == 0
    assert "github" in result.stdout
    assert "webhook" in result.stdout


def test_channel_add_saves_offline_when_gateway_is_unavailable(monkeypatch) -> None:
    saved: dict[str, object] = {}

    monkeypatch.setattr("aide.cli.cmd.channel._get_global_channel", lambda name: None)
    monkeypatch.setattr(
        "aide.cli.cmd.channel._validate_payload",
        lambda **kwargs: {
            "name": kwargs["name"],
            "type": kwargs["channel_type"],
            "enabled": True,
            "repo": "owner/repo",
        },
    )
    monkeypatch.setattr(
        "aide.cli.cmd.channel._save_global_channel",
        lambda name, payload: saved.update({"name": name, "payload": payload}),
    )
    monkeypatch.setattr("aide.cli.cmd.channel._maybe_online_gateway", lambda *args, **kwargs: None)

    result = runner.invoke(
        channel_app,
        [
            "add",
            "github-main",
            "--type",
            "github",
            "--json",
            '{"repo":"owner/repo"}',
        ],
    )

    assert result.exit_code == 0
    assert saved == {
        "name": "github-main",
        "payload": {
            "name": "github-main",
            "type": "github",
            "enabled": True,
            "repo": "owner/repo",
        },
    }
    assert "Gateway offline; live apply skipped." in result.stdout


def test_workspace_channel_add_is_wired_under_workspace_app(monkeypatch) -> None:
    saved: dict[str, object] = {}

    monkeypatch.setattr("aide.cli.cmd.channel._resolve_workspace_name", lambda value: "alpha")
    monkeypatch.setattr("aide.cli.cmd.channel._get_workspace_channel", lambda workspace, name: None)
    monkeypatch.setattr(
        "aide.cli.cmd.channel._validate_payload",
        lambda **kwargs: {
            "name": kwargs["name"],
            "type": kwargs["channel_type"],
            "enabled": True,
            "room": "ops",
        },
    )
    monkeypatch.setattr(
        "aide.cli.cmd.channel._save_workspace_channel",
        lambda workspace, name, payload: saved.update(
            {"workspace": workspace, "name": name, "payload": payload}
        ),
    )
    monkeypatch.setattr("aide.cli.cmd.channel._maybe_online_gateway", lambda *args, **kwargs: None)

    result = runner.invoke(
        workspace_app,
        [
            "channel",
            "add",
            "alpha",
            "ops-feed",
            "--type",
            "webhook",
            "--json",
            '{"room":"ops"}',
        ],
    )

    assert result.exit_code == 0
    assert saved == {
        "workspace": "alpha",
        "name": "ops-feed",
        "payload": {
            "name": "ops-feed",
            "type": "webhook",
            "enabled": True,
            "room": "ops",
        },
    }
    assert "Saved workspace channel 'ops-feed' in 'alpha'" in result.stdout
    assert "Gateway offline; live apply" in result.stdout
    assert "skipped." in result.stdout
