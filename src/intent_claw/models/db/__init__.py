"""Database models - unified exports."""

# Global tables (intent.db)
from intent_claw.models.db.global_.binding import BindingRecord
from intent_claw.models.db.global_.task import TaskRecord
from intent_claw.models.db.global_.task_ioa import TaskIOANodeRecord
from intent_claw.models.db.global_.workspace_ioa import WorkspaceIOANodeRecord
from intent_claw.models.db.global_.route import RouteRule
from intent_claw.models.db.global_.connector import ConnectorJobRecord, ConnectorCursorRecord
from intent_claw.models.db.global_.cron import CronJob
from intent_claw.models.db.global_.workspace import WorkspaceRecord, ResourceRecord

# Workspace tables (workspace.db)
from intent_claw.workspace.db import SessionRecord

__all__ = [
    # Global
    "BindingRecord",
    "TaskRecord",
    "TaskIOANodeRecord",
    "WorkspaceIOANodeRecord",
    "RouteRule",
    "ConnectorJobRecord",
    "ConnectorCursorRecord",
    "CronJob",
    "WorkspaceRecord",
    "ResourceRecord",
    # Workspace
    "SessionRecord",
]
