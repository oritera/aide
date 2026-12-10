# IOA L2 Application Protocols

Each L2 protocol is identified by the `content_type` envelope field on the
message, NOT by a `type` field inside the content body. Protocol-specific
schemas and skill documents live in `internet-of-agent/skills/`.

```text
L0 infrastructure:  Space
L1 primitive:       Node, Message (content_type, content, refs, meta)
L2 protocol:        checkpoint · handoff · team · swarm
```

## Protocol Selection

| I need to… | Protocol |
| --- | --- |
| Pause execution and wait for human review | **checkpoint** |
| Delegate work to another agent, fire-and-forget | **handoff** |
| Broadcast to a named group of agents | **team** |
| Coordinate with peers through natural language | **swarm** |

## Identification

`content_type` is an **envelope-level** field on the IOA Message.
Detection prefers the envelope; falls back to `content["type"]` for
backward compatibility with old messages.

| Protocol | Detection rule |
| --- | --- |
| checkpoint | `message.content_type == "checkpoint"` |
| checkpoint response | No content_type; `refs.messages` points to a checkpoint |
| handoff | `message.content_type == "handoff"` |
| team | `message.content_type == "team"` |
| swarm | `message.content_type == "swarm"` |

## Ref Semantics

| Protocol | `refs.messages` | `refs.nodes` |
| --- | --- | --- |
| checkpoint | — | — |
| checkpoint response | → checkpoint message | — |
| handoff | optional parent context | → target + receiver nodes |
| team | — | — (broadcast) |
| swarm | optional threading | optional addressing |

## `checkpoint`

Reviewable artifact at an approval boundary. `content_type: "checkpoint"`.

| Field | Type | Req | Note |
| --- | --- | --- | --- |
| `id` | string | yes | unique entity ID |
| `kind` | string | | checkpoint kind (verify, sniper, deep) |
| `title` | string | | |
| `content` | string | | markdown body |
| `options` | string[] | | reviewer choices |

**Response** — identified by `refs.messages → checkpoint`, no content_type:

| Field | Type | Note |
| --- | --- | --- |
| `option` | string | selected choice |
| `feedback` | string | free-form comment |
| `actor` | `{type, id, name}` | who reviewed |

`"Reject"` triggers mechanism-level rollback. All others are semantic.

## `handoff`

Fire-and-forget work delegation. `content_type: "handoff"`.

| Field | Type | Req | Note |
| --- | --- | --- | --- |
| `title` | string | | |
| `message` | string | | context for receiver |

`refs.nodes` carries the target task node and receiver coordinator.

## `team`

Named-group broadcast within a workspace space. `content_type: "team"`.

| Field | Type | Req | Note |
| --- | --- | --- | --- |
| `team` | string | yes | group name |
| `text` | string | yes | message body |

All team messages live in the shared workspace space — `team` is a
filter label, not a separate space.

## `swarm`

Natural-language multi-agent coordination. `content_type: "swarm"`.

| Field | Type | Req | Note |
| --- | --- | --- | --- |
| `content` | string | yes | natural language |
| `targets` | string[] | | operational targets |
| `task` | bool | | `true` → dispatch task |
