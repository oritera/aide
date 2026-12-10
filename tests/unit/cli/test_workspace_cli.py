from __future__ import annotations

import subprocess
from types import SimpleNamespace

from typer.testing import CliRunner

from aide.cli.cmd.workspace import workspace_app


runner = CliRunner()


def test_workspace_new_without_name_initializes_current_directory(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def _attach_workspace(path: str, *, name: str = "", **kwargs):
        called["path"] = path
        called["name"] = name
        called["kwargs"] = kwargs

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "aide.cli.cmd._bootstrap.init_platform",
        lambda need_executor=False: SimpleNamespace(
            workspace_manager=SimpleNamespace(attach_workspace=_attach_workspace),
        ),
    )

    result = runner.invoke(workspace_app, ["new"])

    assert result.exit_code == 0
    assert called == {
        "path": str(tmp_path),
        "name": tmp_path.name,
        "kwargs": {},
    }
    assert f"Workspace '{tmp_path.name}' initialized at {tmp_path}" in result.stdout


def test_workspace_new_without_name_accepts_name_override(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def _attach_workspace(path: str, *, name: str = "", **kwargs):
        called["path"] = path
        called["name"] = name
        called["kwargs"] = kwargs

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "aide.cli.cmd._bootstrap.init_platform",
        lambda need_executor=False: SimpleNamespace(
            workspace_manager=SimpleNamespace(attach_workspace=_attach_workspace),
        ),
    )

    result = runner.invoke(workspace_app, ["new", "--name", "custom-ws"])

    assert result.exit_code == 0
    assert called == {
        "path": str(tmp_path),
        "name": "custom-ws",
        "kwargs": {},
    }
    assert f"Workspace 'custom-ws' initialized at {tmp_path}" in result.stdout


def test_workspace_new_without_name_rejects_external_path(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "aide.cli.cmd._bootstrap.init_platform",
        lambda need_executor=False: SimpleNamespace(
            workspace_manager=SimpleNamespace(attach_workspace=lambda *args, **kwargs: None),
        ),
    )

    other = tmp_path / "other"
    other.mkdir()
    result = runner.invoke(workspace_app, ["new", "--path", str(other)])

    assert result.exit_code == 1
    assert "only initializes the current directory" in result.stdout
    assert "workspace attach <path>" in result.stdout


def test_workspace_new_named_creates_directory_then_attaches(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}
    git_calls: list[tuple[str, ...]] = []

    def _attach_workspace(path: str, *, name: str = "", **kwargs):
        called["path"] = path
        called["name"] = name
        called["kwargs"] = kwargs

    def _run(args, cwd=None, capture_output=None, text=None):
        git_calls.append(tuple(args))
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        "aide.cli.cmd._bootstrap.init_platform",
        lambda need_executor=False: SimpleNamespace(
            workspace_manager=SimpleNamespace(attach_workspace=_attach_workspace),
        ),
    )
    monkeypatch.setattr("aide.cli.cmd.workspace.subprocess.run", _run)

    result = runner.invoke(workspace_app, ["new", "demo", "--path", str(tmp_path)])

    target = tmp_path / "demo"
    assert result.exit_code == 0
    assert target.is_dir()
    assert git_calls == [
        ("git", "init"),
        ("git", "commit", "--allow-empty", "-m", "initial"),
    ]
    assert called == {
        "path": str(target),
        "name": "demo",
        "kwargs": {},
    }
    assert f"Workspace 'demo' created at {target}" in result.stdout


def test_workspace_init_command_is_removed(tmp_path) -> None:
    result = runner.invoke(workspace_app, ["init"], catch_exceptions=False)

    assert result.exit_code != 0
    assert "No such command 'init'" in result.output
