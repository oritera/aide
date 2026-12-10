"""BindingRecord - Dedicated table for (channel, session_id) → workspace mappings."""

from sqlmodel import Field, SQLModel

from intent_claw.store import register_global_table


@register_global_table
class BindingRecord(SQLModel, table=True):
    """Binding of (channel, session_id) to workspace.

    Replaces the JSON-based workspace.bindings field with a dedicated indexed table
    for O(1) lookup performance.
    """

    __tablename__ = "bindings"

    id: str = Field(primary_key=True)  # "{channel}:{session_id}"
    workspace: str = Field(index=True)
    channel: str = Field(index=True)
    session_id: str = Field(index=True)
    created_at: str = Field(default="")

    @staticmethod
    def make_id(channel: str, session_id: str) -> str:
        """Generate primary key from channel and session_id."""
        return f"{channel}:{session_id}"
