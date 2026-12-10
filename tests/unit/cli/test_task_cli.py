from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from aide.cli.cmd.task import (
    _build_executor_spec,
    _collect_task_toolset_keys,
    _configured_ioa_url,
    _ensure_builtin_task_family_available,
    _load_task_definition,
    _merge_workspace_toolsets,
    _parse_task_run_request,
    _runtime_provider_scope,
    _serialize_executor,
    _task_uses_ioa,
    task_app,
)
from intent_claw.models.execution import ExecutorSpec
from intent_claw.session.identity import DEFAULT_TASK_NAME
from intent_config import AideConfig, ExecutorConfig, ProviderConfig, get_runtime_config

runner = CliRunner()


def test_serialize_executor_accepts_compact_storage_value() -> None:
    assert _serialize_executor("codex") == {"mode": "named", "name": "codex"}


def test_task_run_inherits_when_no_executor_override_exists() -> None:
    spec = _build_executor_spec(
        executor_name=None,
        task_executor=ExecutorSpec.inherit(),
        model=None,
        reasoning_effort=None,
    )

    assert spec.is_inherit()


def test_task_run_attaches_overrides_to_task_pinned_executor() -> None:
    spec = _build_executor_spec(
        executor_name=None,
        task_executor=ExecutorSpec.named("codex"),
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )

    assert spec == ExecutorSpec.named(
        "codex",
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )


def test_task_run_attaches_overrides_to_explicit_cli_executor() -> None:
    spec = _build_executor_spec(
        executor_name="codex",
        task_executor=ExecutorSpec.named("claude-code"),
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )

    assert spec == ExecutorSpec.named(
        "codex",
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )


def test_task_run_default_executor_is_explicit_when_only_model_override_exists() -> (
    None
):
    spec = _build_executor_spec(
        executor_name=None,
        task_executor=ExecutorSpec.inherit(),
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )

    assert spec == ExecutorSpec.default(
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )


def test_task_run_explicit_default_executor_blocks_task_executor_override() -> None:
    spec = _build_executor_spec(
        executor_name="default",
        task_executor=ExecutorSpec.named("codex"),
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )

    assert spec == ExecutorSpec.default(
        model="gpt-5.4",
        reasoning_effort="xhigh",
    )


def test_task_run_defaults_to_default_task_when_name_omitted(
    monkeypatch, tmp_path
) -> None:
    called: dict[str, object] = {}

    async def _fake_task_run(*args, **kwargs):
        called["args"] = args
        called["kwargs"] = kwargs

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr("aide.cli.cmd.task._task_run", _fake_task_run)

    result = runner.invoke(task_app, ["run", "--workspace", str(tmp_path)])

    assert result.exit_code == 0
    assert called["args"] == (
        str(tmp_path),
        DEFAULT_TASK_NAME,
        "",
        None,
    )


def test_task_run_preserves_explicit_name_and_content(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    async def _fake_task_run(*args, **kwargs):
        called["args"] = args
        called["kwargs"] = kwargs

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr("aide.cli.cmd.task._task_run", _fake_task_run)

    result = runner.invoke(
        task_app,
        ["run", "review-python", "scan sample_code", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert called["args"] == (
        str(tmp_path),
        "review-python",
        "scan sample_code",
        None,
    )


def test_task_run_single_argument_uses_default_task_content_when_name_missing(
    monkeypatch, tmp_path
) -> None:
    called: dict[str, object] = {}

    async def _fake_task_run(*args, **kwargs):
        called["args"] = args
        called["kwargs"] = kwargs

    async def _fake_stop() -> None:
        return None

    fake_ctx = SimpleNamespace(workspace_manager=SimpleNamespace(stop=_fake_stop))
    fake_tm = SimpleNamespace(get_by_name=lambda _: None)

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr("aide.cli.cmd.task._task_run", _fake_task_run)
    monkeypatch.setattr(
        "aide.cli.cmd.task._init_task_manager",
        lambda *args, **kwargs: (fake_ctx, str(tmp_path), fake_tm),
    )

    result = runner.invoke(
        task_app, ["run", "scan sample_code", "--workspace", str(tmp_path)]
    )

    assert result.exit_code == 0
    assert called["args"] == (
        str(tmp_path),
        DEFAULT_TASK_NAME,
        "scan sample_code",
        None,
    )


def test_task_run_single_argument_preserves_existing_task_name(
    monkeypatch, tmp_path
) -> None:
    called: dict[str, object] = {}

    async def _fake_task_run(*args, **kwargs):
        called["args"] = args
        called["kwargs"] = kwargs

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr("aide.cli.cmd.task._task_run", _fake_task_run)
    monkeypatch.setattr(
        "aide.cli.cmd.task._load_task_definition",
        lambda workspace, name: object() if name == "review-python" else None,
    )

    result = runner.invoke(
        task_app, ["run", "review-python", "--workspace", str(tmp_path)]
    )

    assert result.exit_code == 0
    assert called["args"] == (
        str(tmp_path),
        "review-python",
        "",
        None,
    )


def test_task_run_single_argument_preserves_builtin_task_name(tmp_path: Path) -> None:
    assert _parse_task_run_request(str(tmp_path), "debate", None) == ("debate", "")
    assert _task_uses_ioa(str(tmp_path), "debate") is True


def test_builtin_debate_family_materializes_and_declares_tools(tmp_path: Path) -> None:
    from intent_claw.store import init_global_db, reset_engines, set_global_root
    from intent_claw.task.manager import TaskManager

    reset_engines()
    set_global_root(tmp_path / "db")
    init_global_db()

    config_root = tmp_path / "project" / ".aide"
    config_root.mkdir(parents=True)
    tm = TaskManager(
        None, workspace_name="ws-debate", config_root=config_root, data_root=config_root
    )
    tm.startup()

    created = _ensure_builtin_task_family_available(tm, "debate")
    toolsets = _collect_task_toolset_keys(
        tm, ["debate", "debate-pro", "debate-con", "debate-analyst"]
    )
    changed = _merge_workspace_toolsets(config_root, toolsets)

    assert {"debate", "debate-pro", "debate-con", "debate-analyst"}.issubset(
        set(created)
    )
    assert {"aide/task_pool", "aide/ioa"}.issubset(set(toolsets))
    assert changed is True
    assert (config_root / "tasks" / "debate" / "TASK.md").exists()
    assert "aide/ioa" in (config_root / "tools.yaml").read_text(encoding="utf-8")


def test_builtin_debate_tasks_require_stable_participant_nodes(tmp_path: Path) -> None:
    debate = _load_task_definition(str(tmp_path), "debate")
    pro = _load_task_definition(str(tmp_path), "debate-pro")
    con = _load_task_definition(str(tmp_path), "debate-con")
    analyst = _load_task_definition(str(tmp_path), "debate-analyst")

    assert debate is not None
    assert "participant_node_id" in debate.task_md
    assert "同一 role 的多个节点" in debate.task_md
    assert "自然语言提供辩题" in debate.task_md
    assert "不得要求用户手动创建 `space_id`" in debate.task_md
    assert "根 message" in debate.task_md
    assert "run_nonce" in debate.task_md
    assert "不得只使用辩题 hash" in debate.task_md
    assert "不得传 `join_mode`" in debate.task_md

    for task in (pro, con, analyst):
        assert task is not None
        assert "participant_node_id" in task.task_md
        assert "不要调用 `ioa_register_node`" in task.task_md


def test_builtin_debate_family_refreshes_existing_materialized_tasks(
    tmp_path: Path,
) -> None:
    from intent_claw.store import init_global_db, reset_engines, set_global_root
    from intent_claw.task.manager import TaskManager

    reset_engines()
    set_global_root(tmp_path / "db")
    init_global_db()

    config_root = tmp_path / "project" / ".aide"
    config_root.mkdir(parents=True)
    tm = TaskManager(
        None, workspace_name="ws-debate", config_root=config_root, data_root=config_root
    )
    tm.startup()

    _ensure_builtin_task_family_available(tm, "debate")
    stale = tm.get_by_name("debate-pro")
    assert stale is not None
    stale_file = Path(stale.task_dir) / "TASK.md"
    stale_file.write_text(
        stale_file.read_text(encoding="utf-8").replace(
            "participant_node_id", "legacy_node_id"
        ),
        encoding="utf-8",
    )
    tm.startup()

    refreshed = _ensure_builtin_task_family_available(tm, "debate")

    assert "debate-pro" in refreshed
    assert "participant_node_id" in stale_file.read_text(encoding="utf-8")


def test_task_run_accepts_provider_overrides(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    async def _fake_task_run(*args, **kwargs):
        called["args"] = args
        called["kwargs"] = kwargs

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr("aide.cli.cmd.task._task_run", _fake_task_run)

    result = runner.invoke(
        task_app,
        [
            "run",
            "debate",
            "topic",
            "--workspace",
            str(tmp_path),
            "--base-url",
            "https://api.deepseek.com",
            "--api-key",
            "sk-test",
            "--model",
            "deepseek-v4-pro",
            "-q",
        ],
    )

    assert result.exit_code == 0
    assert called["args"] == (
        str(tmp_path),
        "debate",
        "topic",
        "deepseek-v4-pro",
    )


def test_runtime_provider_scope_targets_named_executor_provider(monkeypatch) -> None:
    config = AideConfig(
        providers={
            "default": ProviderConfig(
                provider="openai",
                model="default-model",
                api_key="default-key",
                base_url="https://default.example/v1",
            ),
            "aiscan-backend": ProviderConfig(provider="aiscan"),
        },
        executors={
            "aiscan": ExecutorConfig(provider="aiscan-backend"),
        },
    )
    monkeypatch.setattr(
        "intent_config.ConfigManager",
        lambda: SimpleNamespace(config=config),
    )

    with _runtime_provider_scope(
        api_key="aiscan-key",
        base_url="https://aiscan.example/v1",
        provider=None,
        model="aiscan-model",
        executor_name="aiscan",
    ):
        runtime = get_runtime_config()
        assert runtime is not None
        assert runtime.providers["aiscan-backend"] == ProviderConfig(
            provider="aiscan",
            model="aiscan-model",
            api_key="aiscan-key",
            base_url="https://aiscan.example/v1",
        )
        assert runtime.providers["default"] == config.providers["default"]


def test_task_run_resolves_output_before_runtime_cwd_changes(
    monkeypatch, tmp_path
) -> None:
    called: dict[str, object] = {}

    async def _fake_task_run(*args, **kwargs):
        called["args"] = args
        called["kwargs"] = kwargs

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr("aide.cli.cmd.task._task_run", _fake_task_run)

    result = runner.invoke(
        task_app,
        [
            "run",
            "debate",
            "topic",
            "--workspace",
            str(tmp_path),
            "--output",
            "nested/result.json",
        ],
    )

    assert result.exit_code == 0
    assert called["kwargs"]["output"] == (Path.cwd() / "nested/result.json").resolve()


def test_configured_ioa_url_uses_aide_config_when_runtime_is_not_ioa() -> None:
    ctx = SimpleNamespace(
        config=SimpleNamespace(
            claw=SimpleNamespace(
                ioa=SimpleNamespace(base_url="http://config.example/"),
            ),
        ),
        workspace_name="project",
        workspace_manager=SimpleNamespace(
            get_runtime_state=lambda name: SimpleNamespace(
                mode="workspace-runtime",
                host="127.0.0.1",
                port=53582,
            )
        ),
    )

    assert _configured_ioa_url(ctx) == "http://config.example"


def test_task_run_sandbox_flag_is_rejected(monkeypatch, tmp_path, capfd) -> None:
    async def _fake_stop() -> None:
        return None

    fake_ctx = SimpleNamespace(
        workspace_manager=SimpleNamespace(stop=_fake_stop),
        config=SimpleNamespace(
            claw=SimpleNamespace(sandbox=SimpleNamespace(enabled=False))
        ),
        executor=None,
    )

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr(
        "aide.cli.cmd._bootstrap.bootstrap_workspace",
        lambda workspace: fake_ctx,
    )

    result = runner.invoke(
        task_app,
        ["run", "--workspace", str(tmp_path), "--sandbox", "hello"],
    )

    assert result.exit_code == 1
    assert "worker --sandbox" in capfd.readouterr().out


def test_task_run_rejects_config_enabled_sandbox(monkeypatch, tmp_path, capfd) -> None:
    async def _fake_stop() -> None:
        return None

    fake_ctx = SimpleNamespace(
        workspace_manager=SimpleNamespace(stop=_fake_stop),
        config=SimpleNamespace(
            claw=SimpleNamespace(sandbox=SimpleNamespace(enabled=True))
        ),
        executor=None,
    )

    monkeypatch.setattr(
        "aide.cli.cmd.utils.auto_detect_workspace", lambda workspace: workspace
    )
    monkeypatch.setattr(
        "aide.cli.cmd.task._load_task_definition", lambda workspace, name: None
    )
    monkeypatch.setattr(
        "aide.cli.cmd._bootstrap.bootstrap_workspace",
        lambda workspace: fake_ctx,
    )

    result = runner.invoke(
        task_app,
        ["run", "--workspace", str(tmp_path), "hello"],
    )

    assert result.exit_code == 1
    assert "claw.sandbox.enabled is worker-only" in capfd.readouterr().out
