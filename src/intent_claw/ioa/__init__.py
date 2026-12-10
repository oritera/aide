"""IoA (Internet of Agent) protocol client.

Provides ``IOAClient`` for HTTP communication and typed models
for the IoA protocol entities (Node, Message, Space, Ref).
"""

from intent_claw.ioa.client import IOAClient
from intent_claw.ioa.models import Message, Node, Ref, SpaceInfo, SpaceNode

__all__ = [
    "IOAClient",
    "Message",
    "Node",
    "Ref",
    "SpaceInfo",
    "SpaceNode",
]
