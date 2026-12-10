"""ApiChannel — HTTP-API-based channel for frontend/API consumers.

No persistent transport loop. This channel exists primarily as a
routing target: when the workspace trigger endpoint receives a message
with ``channel="api"``, the ChannelManager can route outbound events
to this channel. For async HITL, the actual notification is handled
by the HITL MTP tools directly (non-blocking HTTP calls).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from intent_claw.channels.base import BaseChannel
from intent_claw.models.ingress import SourceConfig

if TYPE_CHECKING:
    from intent_core.models.event import ClawOutboundEvent
    from intent_claw.ingress.gateway import ExecutionGateway

log = logging.getLogger(__name__)


class ApiChannel(BaseChannel):
    """Global singleton channel for API/frontend interaction.

    Outbound events are logged but not forwarded — async HITL
    notifications are handled by submit_checkpoint() which publishes
    events via the EventBus.
    """

    def __init__(self) -> None:
        super().__init__(SourceConfig(name="api"))

    async def start(self, gateway: ExecutionGateway) -> None:
        self._gateway = gateway
        self._running = True

    async def stop(self) -> None:
        self._running = False

    async def send(self, msg: ClawOutboundEvent) -> None:
        from intent_core.models.event import OutboundKind

        if msg.kind == OutboundKind.HUMAN_INPUT_REQUEST:
            log.info(
                "HITL request via ApiChannel: channel=%s session_id=%s",
                msg.channel, msg.session_id,
            )
