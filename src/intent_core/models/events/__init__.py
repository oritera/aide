"""Event Types — domain-split subpackage.

Re-exports every public name from the submodules so that
``from intent_core.models.events import X`` works for any event type.
"""
from __future__ import annotations

from intent_core.models.events._base import *  # noqa: F401,F403
from intent_core.models.events.execution import *  # noqa: F401,F403
from intent_core.models.events.node import *  # noqa: F401,F403
from intent_core.models.events.agent import *  # noqa: F401,F403
from intent_core.models.events.error import *  # noqa: F401,F403
from intent_core.models.events.control import *  # noqa: F401,F403
from intent_core.models.events.observability import *  # noqa: F401,F403
from intent_core.models.events.input import *  # noqa: F401,F403
from intent_core.models.events.channel import *  # noqa: F401,F403
from intent_core.models.events.session import *  # noqa: F401,F403
from intent_core.models.events.task import *  # noqa: F401,F403
from intent_core.models.events.subagent import *  # noqa: F401,F403

# Build unified __all__ from all submodules
from intent_core.models.events import (
    _base,
    execution,
    node,
    agent,
    error,
    control,
    observability,
    input,
    channel,
    session,
    task,
    subagent,
)

__all__: list[str] = []
for _mod in (
    _base,
    execution,
    node,
    agent,
    error,
    control,
    observability,
    input,
    channel,
    session,
    task,
    subagent,
):
    __all__.extend(getattr(_mod, "__all__", []))
