"""Agent Orchestration Protocol types and construction helpers."""

from . import chat_pb2, content_pb2, envelope_pb2, event_pb2, protocol_pb2, value_pb2
from .emitter import AOPEmitter, json_value, text_content

# Register official extension descriptors so protobuf JSON can resolve Any.
from .exec import protocol_pb2 as exec_protocol_pb2
from .file import protocol_pb2 as file_protocol_pb2
from .pty import protocol_pb2 as pty_protocol_pb2
from .sco import protocol_pb2 as sco_protocol_pb2
from .tool import protocol_pb2 as tool_protocol_pb2
from .wire import parse_json_envelope, unwrap_core, wrap

__all__ = [
    "AOPEmitter",
    "chat_pb2",
    "content_pb2",
    "envelope_pb2",
    "event_pb2",
    "exec_protocol_pb2",
    "file_protocol_pb2",
    "json_value",
    "parse_json_envelope",
    "protocol_pb2",
    "pty_protocol_pb2",
    "sco_protocol_pb2",
    "text_content",
    "tool_protocol_pb2",
    "unwrap_core",
    "value_pb2",
    "wrap",
]
