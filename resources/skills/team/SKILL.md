---
name: team
description: "Semantic team communication over the workspace IOA message space."
always: false
requires:
  tools: [aide/team]
---
# Team Protocol

Use the team tools as semantic application-layer communication. Do not create
IOA nodes, spaces, refs, or transport identifiers manually.

## Tools

```python
team_create(name: str, description: str = "") -> str
team_send(team: str, message: str) -> str
team_read(team: str, limit: int = 20) -> str
team_members(team: str) -> str
team_discover(role: str = "", service: str = "") -> str
```

`team_create` creates or joins a named team. `team_send` broadcasts plain
message text to that team. Message content should carry only the semantic
payload the task wants to communicate.

## Boundary

IOA node identity, sender binding, receiver refs, and message routing are
mechanism owned by Aide runtime and IOA transport. They are not part of the
team protocol message content.
