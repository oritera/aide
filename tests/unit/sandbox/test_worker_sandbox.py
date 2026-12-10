from __future__ import annotations

from pathlib import Path

import pytest

from intent_config import AideConfig
from intent_claw.models.sandbox import ExecResult, SandboxConfig, WorkspaceMount
from intent_claw.sandbox.worker import DockerWorkerSandbox


class _RecordingWorkerSandbox(DockerWorkerSandbox):
    def __init__(self, *, repo_root: Path) -> None:
        super().__init__(repo_root=repo_root)
        self.calls: list[tuple[str, ...]] = []

    async def _run(self, *args: str) -> ExecResult:
        self.calls.append(args)
        if args[:2] == ("image", "inspect"):
            return ExecResult(exit_code=1)
        return ExecResult(exit_code=0)


def test_worker_sandbox_runs_full_aide_worker(tmp_path: Path) -> None:
    workspace = tmp_path / "project"
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    workspace.mkdir()
    data.mkdir()
    repo.mkdir()

    runner = DockerWorkerSandbox(repo_root=repo)
    cfg = SandboxConfig(enabled=True, workspace_mount=WorkspaceMount.RW)
    cmd = runner.docker_run_cmd(
        container_id="aide-worker-test",
        image="aide-worker:test",
        workspace=workspace,
        workspace_name="alpha",
        data_root=data,
        runtime_config=AideConfig(),
        sandbox_config=cfg,
        max_threads=3,
        message="hello",
        host="127.0.0.1",
        port=18000,
    )

    assert "/app/_sandbox_entry.py" not in cmd
    image_index = cmd.index("aide-worker:test")
    assert cmd[image_index:] == [
        "aide-worker:test",
        "aide",
        "worker",
        "--workspace",
        "/workspace",
        "--thread",
        "3",
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--workspace-name",
        "alpha",
        "--message",
        "hello",
    ]
    assert "-e" in cmd
    assert "AIDE_SANDBOX_ENABLED=false" in cmd
    assert "AIDE_SANDBOX_WORKER=true" in cmd
    assert f"{workspace.resolve()}:/workspace" in cmd
    assert f"{data.resolve()}:/data/intent" in cmd
    assert f"{repo.resolve()}:/app:ro" in cmd


@pytest.mark.asyncio
async def test_worker_sandbox_daemon_starts_full_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "project"
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    workspace.mkdir()
    data.mkdir()
    repo.mkdir()

    runner = _RecordingWorkerSandbox(repo_root=repo)
    async def _build_image(cfg: SandboxConfig) -> str:
        return "aide-worker:test"

    monkeypatch.setattr(runner, "build_image", _build_image)

    async def _healthy(base_url: str, container_id: str, *, retries: int = 60) -> None:
        return None

    monkeypatch.setattr(runner, "_wait_healthy", _healthy)
    base_url, cid = await runner.start_worker_daemon(
        workspace=workspace,
        workspace_name="alpha",
        data_root=data,
        runtime_config=AideConfig(),
        sandbox_config=SandboxConfig(enabled=True),
        max_threads=2,
        port=18001,
    )

    assert base_url == "http://127.0.0.1:18001"
    assert cid == runner.container_id(workspace, SandboxConfig(enabled=True))
    run_call = runner.calls[-1]
    assert run_call[:3] == ("run", "-d", "--name")
    assert "--rm" not in run_call
    assert "--workspace-name" in run_call
    assert "alpha" in run_call


def test_worker_sandbox_mounts_host_config_when_workspace_has_none(tmp_path: Path) -> None:
    workspace = tmp_path / "project"
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    config = tmp_path / "aide.yaml"
    workspace.mkdir()
    data.mkdir()
    repo.mkdir()
    config.write_text("providers: {}\n", encoding="utf-8")

    runner = DockerWorkerSandbox(repo_root=repo, config_path=config)
    cmd = runner.docker_run_cmd(
        container_id="aide-worker-test",
        image="aide-worker:test",
        workspace=workspace,
        data_root=data,
        runtime_config=AideConfig(),
        sandbox_config=SandboxConfig(enabled=True),
        max_threads=1,
    )

    assert f"{config}:/workspace/aide.yaml:ro" in cmd


def test_worker_sandbox_does_not_overlay_workspace_config(tmp_path: Path) -> None:
    workspace = tmp_path / "project"
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    config = tmp_path / "aide.yaml"
    workspace.mkdir()
    data.mkdir()
    repo.mkdir()
    config.write_text("providers: {}\n", encoding="utf-8")
    (workspace / ".aide").mkdir()
    (workspace / ".aide" / "aide.yaml").write_text("providers: {}\n", encoding="utf-8")

    runner = DockerWorkerSandbox(repo_root=repo, config_path=config)
    cmd = runner.docker_run_cmd(
        container_id="aide-worker-test",
        image="aide-worker:test",
        workspace=workspace,
        data_root=data,
        runtime_config=AideConfig(),
        sandbox_config=SandboxConfig(enabled=True),
        max_threads=1,
    )

    assert f"{config}:/workspace/aide.yaml:ro" not in cmd


@pytest.mark.asyncio
async def test_worker_sandbox_build_uses_configured_pip_prefix(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")

    runner = _RecordingWorkerSandbox(repo_root=repo)
    cfg = SandboxConfig(
        enabled=True,
        image="kalilinux/kali-rolling",
        pip_install_prefix="pip3 install --no-cache-dir --break-system-packages",
        setup_commands=["apt-get update"],
        packages=["nmap"],
    )

    await runner.build_image(cfg)

    build_call = runner.calls[-1]
    assert (
        "AIDE_PIP_INSTALL_PREFIX=pip3 install --no-cache-dir --break-system-packages"
        in build_call
    )
    assert "AIDE_SETUP_COMMANDS=apt-get update" in build_call
    assert "AIDE_APT_PACKAGES=nmap" in build_call
