# Channel / Connector Development Guide

## Overview

Use this guide when a user wants to build a digital assistant with `aide`, but the current repo does not yet contain the needed channel or connector.

Before implementing anything, clarify the user goal first. Different assistant scenarios can require completely different shapes:

- chat assistant
- scheduled assistant
- repository assistant
- alerting assistant
- research/reporting assistant
- approval or HITL assistant

The default policy is:

1. Clarify the target assistant shape and success criteria.
2. Check whether an existing channel or connector can be reused.
3. If not, implement the missing integration.
4. Validate it against a real workspace.
5. Add documentation so the next engineer or agent can configure and operate it.

`aide` is the tool used to build the assistant.  
The goal is not to keep the user in planning mode once the integration gap is clear.

## Decision: Channel vs Connector

| Need | Build |
| --- | --- |
| Poll or fetch external events in batches | Connector |
| Turn webhook payloads into task/event ingress without a long-lived chat surface | Connector |
| Run a bidirectional interactive surface | Channel |
| Send assistant replies back to chats, threads, or comments as a first-class endpoint | Channel |

Practical rule:

- Choose a **connector** when the integration is event discovery first.
- Choose a **channel** when the integration is conversation transport first.

## Reuse First

Before implementing anything, check:

```bash
aide workspace catalog
aide connector list -w <workspace>
aide workspace status <workspace>
```

And inspect existing code:

- Reusable connector code pattern: `resources/connectors/gitlab_connector.py`
- Channel base contract: `src/intent_claw/channels/base.py`
- Channel registration: `src/intent_claw/channels/config.py`
- Existing channel implementation example: `src/intent_claw/channels/github.py`

If an existing integration can be configured to satisfy the need, prefer configuration and validation over new code.

## Connector Implementation

## Runtime Location

The discoverable runtime connector file must live under:

```text
<workspace>/.aide/connectors/*.py
```

Reusable repo-level connector source can live in:

```text
resources/connectors/*.py
```

## Minimum Structure

A connector should provide:

- `BaseConnector` subclass
- `ConnectorConfig`
- `fetch()` implementation
- optional `on_complete()` callback

Typical responsibilities:

- fetch or parse upstream events
- normalize them into `ConnectorEvent`
- set stable `key`
- attach useful metadata for routing, HITL, and outbound reply targets

## Reference Pattern

Use this as default:

- Real repo-facing connector implementation: `resources/connectors/gitlab_connector.py`

## Validation

At minimum:

```bash
aide connector list -w <workspace>
aide connector run <connector-name> -w <workspace>
aide connector jobs -w <workspace>
aide session list -w <workspace>
```

If the connector is meant to stay active over time:

```bash
aide worker <workspace>
```

Then verify that the connector can still be triggered or scheduled while the worker is running.

## Channel Implementation

## Code Locations

New channel types are implemented in:

```text
src/intent_claw/channels/<name>.py
```

And registered in:

```text
src/intent_claw/channels/config.py
```

## Minimum Changes

For a new channel type, usually add:

- config model
- factory registry entry
- channel class that extends `BaseChannel`
- `start()`, `stop()`, and `send()`
- webhook verification and handling if the integration uses inbound webhooks

Typical responsibilities:

- accept inbound messages or webhook payloads
- map them to `sender_id`, `session_id`, and content
- deliver through `ExecutionGateway`
- send outbound assistant replies back to the platform

## Reference Pattern

Use these as defaults:

- base contract: `src/intent_claw/channels/base.py`
- registry and config shape: `src/intent_claw/channels/config.py`
- concrete example: `src/intent_claw/channels/github.py`

## Validation

Validate both directions:

1. inbound message or webhook reaches the workspace
2. outbound assistant reply is sent back through the channel

Also verify the workspace config can mount the channel, for example through:

```bash
aide workspace update <workspace> --channels '[{"type":"<channel-type>","name":"<channel-name>"}]'
aide workspace status <workspace>
aide worker <workspace>
```

## Documentation Requirements

Every new integration should add or update documentation under `docs/integrations/`.

Use this structure:

- Overview
- Decision: why this is a channel or connector
- Architecture / flow
- Prerequisites
- Configuration and environment variables
- Workspace layout or code locations
- Startup and verification commands
- Troubleshooting

## Acceptance Criteria

Do not consider the work done until all of these are true:

- The integration is discoverable.
- It can run against a real workspace.
- The intended ingress path reaches the unified execution pipeline.
- A result is observable through outbound behavior, session history, or connector job history.
- A targeted test or validation path exists.
- The docs explain how to configure, run, verify, and troubleshoot it.

