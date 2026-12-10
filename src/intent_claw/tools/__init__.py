"""Tool context protocol — consumed by tool implementations in resources/tools/.

Tool implementations are loaded dynamically via MTP infra.yaml.
This module only exports the context getters that tools use to
access workspace state, services, and injected variables.
"""

from __future__ import annotations

from intent_claw.tools.context import (
    ToolContext,
    WorkspaceContext,
    _current_cron_scheduler,
    _current_event_bus,
    _current_project_root,
    _current_task_scheduler,
    _current_workspace,
    _current_workspace_manager,
    _get_fs_root,
    _get_project_root,
    _get_request_metadata,
    _get_workspace,
    _on_report,
    _safe_resolve,
    get_allow_delegation,
    get_binding,
    get_channel,
    get_current_node_type,
    get_executor,
    get_metadata,
    get_session_id,
    get_var,
)

__all__ = [
    "ToolContext",
    "WorkspaceContext",
    "_current_cron_scheduler",
    "_current_event_bus",
    "_current_project_root",
    "_current_task_scheduler",
    "_current_workspace",
    "_current_workspace_manager",
    "_get_fs_root",
    "_get_project_root",
    "_get_request_metadata",
    "_get_workspace",
    "_on_report",
    "_safe_resolve",
    "get_allow_delegation",
    "get_binding",
    "get_channel",
    "get_current_node_type",
    "get_executor",
    "get_metadata",
    "get_session_id",
    "get_var",
]
