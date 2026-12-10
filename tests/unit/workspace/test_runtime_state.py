from __future__ import annotations

import os


def test_workspace_manager_persists_ioa_runtime_state(tmp_path) -> None:
    from intent_core.config.manager import AideConfig
    from intent_claw.store import init_global_db, reset_engines, set_global_root
    from intent_claw.workspace.manager import WorkspaceManager

    set_global_root(tmp_path / "db")
    init_global_db()
    try:
        project = tmp_path / "project"
        project.mkdir()
        manager = WorkspaceManager(
            config=AideConfig(claw={"workspace": str(tmp_path / "managed")}),
            executor=None,
        )
        manager.create_workspace("project", project_root=str(project))

        manager.set_runtime_mode("ioa", host="127.0.0.1", port=8231, workspace="project")

        state_path = project / ".aide" / "runtime.json"
        assert state_path.exists()
        state = manager.get_runtime_state("project")
        assert state is not None
        assert state.mode == "ioa"
        assert state.pid == os.getpid()
        assert state.port == 8231

        manager.clear_runtime_mode(workspace="project")
        assert not state_path.exists()
    finally:
        reset_engines()
