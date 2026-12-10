"""IOA protocol models — client-side subset matching the Go server API.

Only the models needed by the IOA client are defined here.
Server-side DTOs (NodeCreate, SpaceCreate, SendMessage, MessageRecord)
live in the Go server and are not replicated.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Ref(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[str] = Field(default_factory=list)
    nodes: list[str] = Field(default_factory=list)


class Node(BaseModel):
    id: str
    name: str
    meta: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    id: str
    sender: str
    created_at: str = ""
    content_type: str = ""
    content: dict[str, Any]
    refs: Ref = Field(default_factory=Ref)
    meta: dict[str, Any] = Field(default_factory=dict)
    content_schema: dict[str, Any] = Field(default_factory=dict)


class InboxMessage(Message):
    space_id: str


class SpaceNode(BaseModel):
    id: str
    name: str
    description: str


class SpaceInfo(BaseModel):
    id: str
    name: str
    tags: list[str] = Field(default_factory=list)
    nodes: list[SpaceNode]
    message_count: int
