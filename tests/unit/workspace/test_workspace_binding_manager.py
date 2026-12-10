"""Workspace binding manager tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from intent_claw.store import init_global_db, reset_engines, set_global_root


def _init_git(path: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(path), capture_output=True, check=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "initial"],
                   cwd=str(path), capture_output=True, check=True)


@pytest.fixture(autouse=True)
def _setup_db(tmp_path):
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    yield
    reset_engines()


def _make_manager(tmp_path: Path):
    from intent_core.config.manager import AideConfig
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.workspace.manager import WorkspaceManager

    config = AideConfig(claw={"workspace": str(tmp_path / "managed-root")})
    config.claw.workspace = str(tmp_path / "managed-root")
    event_bus = EventBus()
    cron = CronScheduler()

    manager = WorkspaceManager(
        config=config,
        executor=None,
        event_bus=event_bus,
        cron_scheduler=cron,
        resource_root=tmp_path / "global-resources",
    )
    gateway = ExecutionGateway(manager, default_workspace="default")
    manager.set_gateway(gateway)
    return manager, gateway


class TestWorkspaceBindingManager:
    def test_bind_rebinds_and_updates_gateway(self, tmp_path):
        from intent_claw.models.execution import ExecutionRequest
        from intent_claw.workspace.binding_store import BindingStore

        manager, gateway = _make_manager(tmp_path)

        alpha = tmp_path / "alpha"
        beta = tmp_path / "beta"
        alpha.mkdir()
        beta.mkdir()
        _init_git(alpha)
        _init_git(beta)

        manager.create_workspace("alpha", project_root=str(alpha))
        manager.create_workspace("beta", project_root=str(beta))

        request = ExecutionRequest(channel="dingtalk", session_id="group-1", content="hello")

        manager.bind_workspace("alpha", "dingtalk", "group-1")
        assert gateway.resolve(request) == "alpha"

        manager.bind_workspace("beta", "dingtalk", "group-1")
        assert gateway.resolve(request) == "beta"

        alpha_info = manager.get_workspace("alpha")
        beta_info = manager.get_workspace("beta")
        assert alpha_info is not None
        assert beta_info is not None
        assert BindingStore().get_workspace("dingtalk", "group-1") == "beta"

    def test_unbind_clears_gateway_binding(self, tmp_path):
        from intent_claw.models.execution import ExecutionRequest

        manager, gateway = _make_manager(tmp_path)

        repo = tmp_path / "bound"
        repo.mkdir()
        _init_git(repo)

        manager.create_workspace("bound", project_root=str(repo))
        manager.bind_workspace("bound", "dingtalk", "group-2")

        request = ExecutionRequest(channel="dingtalk", session_id="group-2", content="hello")
        assert gateway.resolve(request) == "bound"

        removed = manager.unbind_workspace("dingtalk", "group-2")
        assert removed == ["bound"]
        with pytest.raises(ValueError, match="Cannot resolve workspace"):
            gateway.resolve(request)
