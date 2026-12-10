from __future__ import annotations

from types import SimpleNamespace

from typer.testing import CliRunner

from aide.cli.app import app
from aide.cli.cmd.session import session_app
from aide.cli.cmd.task import task_app
from intent_claw.session.index import SessionIndexStore

runner = CliRunner()


def test_session_list_reads_db_index(tmp_path) -> None:
    SessionIndexStore(tmp_path / ".aide").register_session(
        "api:alpha",
        channel="api",
        source="manual",
    )

    result = runner.invoke(session_app, ["list", "--workspace", str(tmp_path)])

    assert result.exit_code == 0
    assert "api:alpha" in result.stdout
    assert "manual" in result.stdout
    assert "Status" in result.stdout
    assert "Result" in result.stdout


def test_top_level_reindex_rebuilds_session_and_task_indexes(
    monkeypatch, tmp_path
) -> None:
    project_root = tmp_path / "project"
    session_stats = SimpleNamespace(
        scanned=1, created=1, updated=0, skipped=0, errors=0
    )
    task_stats = SimpleNamespace(
        scanned=2,
        created=0,
        updated=1,
        skipped=1,
        deleted=0,
        errors=0,
    )
    called: dict[str, str] = {}

    def _fake_rebuild_session_index(workspace: str):
        called["session"] = workspace
        return session_stats

    def _fake_rebuild_task_index(workspace: str):
        called["task"] = workspace
        return task_stats

    monkeypatch.setattr(
        "aide.cli.cmd.reindex.rebuild_session_index",
        _fake_rebuild_session_index,
    )
    monkeypatch.setattr(
        "aide.cli.cmd.reindex.rebuild_task_index",
        _fake_rebuild_task_index,
    )

    result = runner.invoke(app, ["reindex", "--workspace", str(project_root)])

    assert result.exit_code == 0
    assert "Workspace indexes rebuilt." in result.stdout
    assert "Sessions" in result.stdout
    assert "Tasks" in result.stdout
    assert "scanned: 1" in result.stdout
    assert "deleted: 0" in result.stdout
    assert called == {
        "session": str(project_root),
        "task": str(project_root),
    }


def test_session_subcommand_no_longer_exposes_reindex(tmp_path) -> None:
    result = runner.invoke(session_app, ["reindex", "--workspace", str(tmp_path)])

    assert result.exit_code != 0
    assert "No such command 'reindex'" in result.output


def test_task_subcommand_no_longer_exposes_reindex(tmp_path) -> None:
    result = runner.invoke(task_app, ["reindex", "--workspace", str(tmp_path)])

    assert result.exit_code != 0
    assert "No such command 'reindex'" in result.output


def test_task_import_requires_path_and_points_to_top_level_reindex(
    monkeypatch, tmp_path
) -> None:
    printed: list[str] = []

    monkeypatch.setattr(
        "aide.cli.cmd.task.console.print",
        lambda message: printed.append(str(message)),
    )
    result = runner.invoke(task_app, ["import", "--workspace", str(tmp_path)])

    assert result.exit_code == 1
    assert printed
    assert "TASK.md path is required" in printed[0]
    assert "aide reindex" in printed[0]
