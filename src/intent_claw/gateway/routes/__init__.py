"""Gateway route modules."""

from .platform import platform_router
from .workspace import workspace_router
from .workspace_channels import workspace_channel_router
from .skills import skill_router
from .patterns import pattern_router
from .cron import cron_router
from .resources import resource_router
from .webhooks import webhook_router
from .registry import registry_router
from .tasks import task_router
from .memory import memory_router
from .config import config_router
from .ioa import ioa_router

__all__ = [
    "platform_router",
    "workspace_router",
    "workspace_channel_router",
    "skill_router",
    "pattern_router",
    "cron_router",
    "resource_router",
    "webhook_router",
    "registry_router",
    "task_router",
    "memory_router",
    "config_router",
    "ioa_router",
]
