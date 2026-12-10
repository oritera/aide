"""Database query tools — @toolset("db").

Read-only SQL access to workspace.db and intent.db.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from mtp.core.docgen import namespace, tool, toolset
from intent_config.paths import AIDE_WORKSPACE_DIRNAME

from intent_claw.tools import _get_workspace

namespace("aide")
toolset("db")

_MAX_RESULT_ROWS = 100


def _run_readonly_sql(db_path: Path, sql: str) -> str:
    """Execute a read-only SQL query and return formatted results."""
    normalized = sql.strip()
    if not normalized.upper().startswith("SELECT"):
        return "Error: Only SELECT statements are allowed."
    if not db_path.exists():
        return f"Database not found: {db_path}"
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cursor = conn.execute(normalized)
        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        rows = cursor.fetchmany(_MAX_RESULT_ROWS + 1)
        truncated = len(rows) > _MAX_RESULT_ROWS
        rows = rows[:_MAX_RESULT_ROWS]
        if not columns:
            return "(no results)"
        lines: list[str] = []
        col_widths = [len(c) for c in columns]
        for row in rows:
            for i, val in enumerate(row):
                col_widths[i] = max(col_widths[i], len(str(val)))
        header = " | ".join(c.ljust(col_widths[i]) for i, c in enumerate(columns))
        separator = "-+-".join("-" * w for w in col_widths)
        lines.append(header)
        lines.append(separator)
        for row in rows:
            lines.append(" | ".join(str(v).ljust(col_widths[i]) for i, v in enumerate(row)))
        if truncated:
            lines.append(f"... (truncated at {_MAX_RESULT_ROWS} rows)")
        return "\n".join(lines)
    except sqlite3.Error as e:
        return f"SQL error: {e}"
    finally:
        conn.close()


@tool()
def session_query(sql: str) -> str:
    """Execute read-only SQL on workspace.db (sessions, agent_events).

    Only SELECT statements allowed. Returns formatted table.

    Args:
        sql: A SELECT query against workspace.db tables.

    Example:
        session_query("SELECT chat_id, status, duration_ms FROM sessions ORDER BY created_at DESC LIMIT 10")
    """
    ws = _get_workspace()
    db_path = ws / AIDE_WORKSPACE_DIRNAME / "workspace.db"
    return _run_readonly_sql(db_path, sql)


@tool()
def job_query(sql: str) -> str:
    """Execute read-only SQL on intent.db (connector_jobs, workspaces, cronjob).

    Only SELECT statements allowed. Returns formatted table.

    Args:
        sql: A SELECT query against intent.db tables.

    Example:
        job_query("SELECT connector_name, status, total_events FROM connector_jobs ORDER BY created_at DESC")
    """
    global_db = Path("~/.aide/intent.db").expanduser()
    return _run_readonly_sql(global_db, sql)
