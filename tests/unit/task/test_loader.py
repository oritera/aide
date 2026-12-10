"""Tests for TaskLoader — TASK.md parsing."""

from __future__ import annotations

from pathlib import Path

from intent_claw.models.execution import ExecutorSpec
from intent_claw.models.task import TaskCreate
from intent_claw.task.loader import TaskLoader, parse_task_file


SAMPLE_TASK_MD = """\
---
name: daily-report
description: Generate daily security report
session_mode: rolling
executor: analyst
pattern: explore_plan_execute
max_steps: 8
context_mode: isolated
node_context:
  explore:
    - project_context
  plan:
    - workspace_identity
session_id_override: analyst-room
default_evaluate_mode: autoapprove
default_evaluate_resources:
  - prompt:default-review
node_evaluate_modes:
  plan: autoapprove
  execute: autoapprove
node_evaluate_resources:
  plan:
    - Steps are clear and actionable
  execute:
    - Complete all required actions
publish_outbound: false
cron_expr: "0 9 * * 1-5"
enabled: false
---

你是一个安全分析师，负责分析近期的 CVE 数据。

报告格式：
1. 概要
2. 关键发现
3. 建议
"""


class TestParseTaskFile:
    def test_parse_frontmatter_and_body(self, tmp_path: Path) -> None:
        task_file = tmp_path / "TASK.md"
        task_file.write_text(SAMPLE_TASK_MD, encoding="utf-8")

        result = parse_task_file(task_file)
        assert isinstance(result, TaskCreate)
        assert result.name == "daily-report"
        assert result.description == "Generate daily security report"
        assert result.session_mode == "rolling"
        assert result.executor == ExecutorSpec.named("analyst")
        assert result.pattern == "explore_plan_execute"
        assert result.max_steps == 8
        assert result.context_mode == "isolated"
        assert result.node_context == {
            "explore": ["project_context"],
            "plan": ["workspace_identity"],
        }
        assert result.default_evaluate_mode == "autoapprove"
        assert result.default_evaluate_resources == ["prompt:default-review"]
        assert result.node_evaluate_modes == {
            "plan": "autoapprove",
            "execute": "autoapprove",
        }
        assert result.node_evaluate_resources == {
            "plan": ["Steps are clear and actionable"],
            "execute": ["Complete all required actions"],
        }
        assert result.session_id_override == "analyst-room"
        assert result.publish_outbound is False
        assert result.cron_expr == "0 9 * * 1-5"
        assert result.enabled is False
        assert "安全分析师" in result.task_md
        assert "概要" in result.task_md

    def test_parse_minimal_frontmatter(self, tmp_path: Path) -> None:
        task_file = tmp_path / "TASK.md"
        task_file.write_text("---\nname: simple\n---\nHello world\n", encoding="utf-8")

        result = parse_task_file(task_file)
        assert result.name == "simple"
        assert result.task_md == "Hello world"

    def test_parse_no_frontmatter(self, tmp_path: Path) -> None:
        task_file = tmp_path / "TASK.md"
        task_file.write_text("Just a prompt\n", encoding="utf-8")

        result = parse_task_file(task_file)
        assert result.name == tmp_path.name
        assert result.task_md == "Just a prompt"


class TestTaskLoader:
    def test_discover(self, tmp_path: Path) -> None:
        tasks_dir = tmp_path / "tasks"
        task1_dir = tasks_dir / "task-one"
        task1_dir.mkdir(parents=True)
        (task1_dir / "TASK.md").write_text(
            "---\nname: task-one\ndescription: First task\n---\nPrompt one\n",
            encoding="utf-8",
        )

        loader = TaskLoader(tmp_path)
        loader.discover()

        assert len(loader.items()) == 1
        entry = loader.get("task-one")
        assert entry is not None
        data, task_dir = entry
        assert isinstance(data, TaskCreate)
        assert data.description == "First task"
        assert task_dir == str(task1_dir)

    def test_missing_dir(self, tmp_path: Path) -> None:
        loader = TaskLoader(tmp_path)
        loader.discover()
        assert loader.items() == {}

    def test_skips_files_without_task_md(self, tmp_path: Path) -> None:
        tasks_dir = tmp_path / "tasks"
        (tasks_dir / "empty-task").mkdir(parents=True)

        loader = TaskLoader(tmp_path)
        loader.discover()
        assert loader.items() == {}

