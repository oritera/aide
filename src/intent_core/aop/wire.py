"""Packing helpers for the single AOP Envelope transport."""

from __future__ import annotations

import json

from google.protobuf import any_pb2
from google.protobuf.descriptor import Descriptor, FieldDescriptor
from google.protobuf.descriptor_pool import DescriptorPool
from google.protobuf.json_format import Parse, ParseDict, ParseError
from google.protobuf.message import Message
from google.protobuf.symbol_database import Default

from . import envelope_pb2, protocol_pb2


def wrap(
    id: str, message: Message, *, reply_to: str = "", delivery_cursor: str = ""
) -> envelope_pb2.Envelope:
    payload = any_pb2.Any()
    payload.Pack(message)
    return envelope_pb2.Envelope(
        id=id,
        reply_to=reply_to,
        delivery_cursor=delivery_cursor,
        payload=payload,
    )


def unwrap_core(envelope: envelope_pb2.Envelope) -> protocol_pb2.ProtocolMessage:
    message = protocol_pb2.ProtocolMessage()
    if not envelope.HasField("payload") or not envelope.payload.Unpack(message):
        type_url = envelope.payload.type_url if envelope.HasField("payload") else ""
        raise ValueError(f"unsupported AOP payload: {type_url or 'empty'}")
    return message


def parse_json_envelope(raw: str | bytes) -> envelope_pb2.Envelope:
    """Parse ProtoJSON while discarding only unregistered nested Any values.

    ProtoJSON expands Any payloads using their concrete descriptors. A neutral
    AOP consumer cannot decode namespace-owned extensions it has not imported,
    but it must still be able to consume the surrounding core event.
    """
    text = raw.decode() if isinstance(raw, bytes) else raw
    try:
        return Parse(text, envelope_pb2.Envelope())
    except ParseError as original_error:
        try:
            value = json.loads(text)
        except (TypeError, UnicodeDecodeError, json.JSONDecodeError):
            raise original_error
        if not isinstance(value, dict):
            raise original_error

        removed_types: set[str] = set()
        _sanitize_message(
            value, envelope_pb2.Envelope.DESCRIPTOR, Default().pool, removed_types
        )
        if not removed_types:
            raise original_error
        return ParseDict(value, envelope_pb2.Envelope())


def _sanitize_message(
    value: dict[str, object],
    descriptor: Descriptor,
    pool: DescriptorPool,
    removed_types: set[str],
) -> None:
    for field in descriptor.fields:
        key = field.json_name if field.json_name in value else field.name
        if key not in value or field.message_type is None:
            continue
        field_value = value[key]

        if field.message_type.full_name == "google.protobuf.Any":
            if field.is_repeated and isinstance(field_value, list):
                value[key] = [
                    item
                    for item in field_value
                    if not isinstance(item, dict)
                    or _sanitize_any(item, pool, removed_types)
                ]
            elif isinstance(field_value, dict) and not _sanitize_any(
                field_value, pool, removed_types
            ):
                del value[key]
            continue

        if field.message_type.GetOptions().map_entry:
            _sanitize_map(field, field_value, pool, removed_types)
        elif field.is_repeated and isinstance(field_value, list):
            for item in field_value:
                if isinstance(item, dict):
                    _sanitize_message(item, field.message_type, pool, removed_types)
        elif isinstance(field_value, dict):
            _sanitize_message(field_value, field.message_type, pool, removed_types)


def _sanitize_map(
    field: FieldDescriptor,
    value: object,
    pool: DescriptorPool,
    removed_types: set[str],
) -> None:
    if not isinstance(value, dict) or field.message_type is None:
        return
    map_value = field.message_type.fields_by_name["value"]
    if map_value.message_type is None:
        return
    for item in value.values():
        if isinstance(item, dict):
            _sanitize_message(item, map_value.message_type, pool, removed_types)


def _sanitize_any(
    value: dict[str, object],
    pool: DescriptorPool,
    removed_types: set[str],
) -> bool:
    type_url = value.get("@type")
    if not isinstance(type_url, str) or not type_url:
        return True
    try:
        descriptor = pool.FindMessageTypeByName(type_url.rsplit("/", 1)[-1])
    except KeyError:
        removed_types.add(type_url)
        return False
    _sanitize_message(value, descriptor, pool, removed_types)
    return True
