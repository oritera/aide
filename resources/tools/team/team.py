"""Team tools — MTP plugin registration.

Team is a semantic label inside the workspace IOA message space.
"""

from __future__ import annotations

from mtp.core.docgen import namespace, tool, toolset

from intent_claw.tools.team import (
    do_team_create,
    do_team_send,
    do_team_read,
    do_team_members,
    do_team_discover,
)

namespace("aide")
toolset("team")


@tool()
async def team_create(name: str, description: str = "") -> str:
    """Create or join a team for collaboration.

    Args:
        name: Team name.
        description: What this team does.
    """
    return await do_team_create(name, description)


@tool()
async def team_send(team: str, message: str) -> str:
    """Broadcast a message to all team members.

    Args:
        team: Team name.
        message: Message text.
    """
    return await do_team_send(team, message)


@tool()
async def team_read(team: str, limit: int = 20) -> str:
    """Read recent messages from a team.

    Args:
        team: Team name.
        limit: Max messages to return.
    """
    import json
    messages = await do_team_read(team, limit)
    return json.dumps(messages, ensure_ascii=False, indent=2) if messages else "No messages."


@tool()
async def team_members(team: str) -> str:
    """List current members of a team.

    Args:
        team: Team name.
    """
    import json
    members = await do_team_members(team)
    return json.dumps(members, ensure_ascii=False, indent=2) if members else "No members."


@tool()
async def team_discover(role: str = "", service: str = "") -> str:
    """Discover team members by role or service.

    Args:
        role: Filter by role (e.g. "coder", "reviewer").
        service: Filter by service (e.g. "coding", "testing").
    """
    import json
    results = await do_team_discover(role, service)
    return json.dumps(results, ensure_ascii=False, indent=2) if results else "No matches."
