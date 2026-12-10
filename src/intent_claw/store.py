"""Two-tier SQLite engine factory: global intent.db + per-workspace workspace.db.

Layout:
    ~/.aide/
    └── intent.db                       # global (cron_jobs, connector_jobs)

    {workspace}/
    ├── .aide/
    │   ├── workspace.db                # per-workspace session index
    │   └── sessions/                   # JSONL session files
    ├── skills/
    ├── patterns/
    └── connectors/
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Generic, TypeVar

from sqlalchemy import Engine, inspect, text
from sqlmodel import Session, SQLModel, create_engine, select
from intent_config.paths import AIDE_WORKSPACE_DIRNAME

log = logging.getLogger(__name__)

_WORKSPACE_SESSION_SCHEMA: tuple[tuple[str, str], ...] = (
    ("session_id", "VARCHAR NOT NULL PRIMARY KEY"),
    ("channel", "VARCHAR NOT NULL"),
    ("task_id", "VARCHAR"),
    ("source", "VARCHAR NOT NULL"),
    ("status", "VARCHAR NOT NULL"),
    ("result", "VARCHAR NOT NULL DEFAULT ''"),
    ("error", "VARCHAR"),
    ("created_at", "VARCHAR NOT NULL"),
    ("updated_at", "VARCHAR NOT NULL"),
    ("checkpoints_json", "VARCHAR NOT NULL DEFAULT '[]'"),
)

_WORKSPACE_SESSION_INDEXES: tuple[tuple[str, str], ...] = (
    ("ix_sessions_task_id", "task_id"),
    ("ix_sessions_updated_at", "updated_at"),
    ("ix_sessions_task_id_updated_at", "task_id, updated_at"),
)


class EngineManager:
    """Manages SQLite engine lifecycle: global intent.db + per-workspace workspace.db."""

    def __init__(self, root: Path | None = None) -> None:
        self._default_root = Path("~/.aide").expanduser()
        self._root_override: Path | None = root
        self._engines: dict[str, Engine] = {}
        self._global_tables: list[type] = []
        self._workspace_tables: list[type] = []
        self._workspace_dynamic_tables: dict[str, list[type]] = {}

    @property
    def root(self) -> Path:
        return self._root_override or self._default_root

    @root.setter
    def root(self, value: Path | None) -> None:
        self._root_override = value

    def register_global_table(self, cls: type) -> type:
        if cls not in self._global_tables:
            self._global_tables.append(cls)
        return cls

    def register_workspace_table(self, cls: type) -> type:
        if cls not in self._workspace_tables:
            self._workspace_tables.append(cls)
        return cls

    def register_workspace_table_dynamic(
        self,
        workspace: Path,
        table_class: type,
    ) -> None:
        """Dynamically register workspace-specific table (for connector extensions)."""
        workspace_key = str(workspace.resolve())
        if workspace_key not in self._workspace_dynamic_tables:
            self._workspace_dynamic_tables[workspace_key] = []
        if table_class not in self._workspace_dynamic_tables[workspace_key]:
            self._workspace_dynamic_tables[workspace_key].append(table_class)

    def get_global_engine(self) -> Engine:
        return self._get_or_create(self.root / "intent.db")

    def get_workspace_engine(self, workspace: Path) -> Engine:
        return self._get_or_create(workspace / "workspace.db")

    def init_global_db(self) -> None:
        self._ensure_table_registrations()
        engine = self.get_global_engine()
        tables = [cls.__table__ for cls in self._global_tables]  # type: ignore[attr-defined]
        SQLModel.metadata.create_all(engine, tables=tables)
        self._migrate_global_db(engine)

    def init_workspace_db(self, workspace: Path) -> None:
        self._ensure_table_registrations()
        workspace.mkdir(parents=True, exist_ok=True)
        engine = self.get_workspace_engine(workspace)
        # Pre-creation cleanup (drop superseded tables)
        self._cleanup_obsolete_workspace_tables(engine)
        self._migrate_workspace_sessions_table(engine)

        # Create standard tables
        tables = [cls.__table__ for cls in self._workspace_tables]  # type: ignore[attr-defined]
        SQLModel.metadata.create_all(engine, tables=tables)

        # Create dynamic tables
        workspace_key = str(workspace.resolve())
        if workspace_key in self._workspace_dynamic_tables:
            dynamic_tables = [
                cls.__table__ for cls in self._workspace_dynamic_tables[workspace_key]  # type: ignore[attr-defined]
            ]
            SQLModel.metadata.create_all(engine, tables=dynamic_tables)

        # Post-creation: ensure indexes
        self._ensure_workspace_session_indexes(engine)

    def reset(self) -> None:
        """Dispose all engines and clear overrides (for testing)."""
        for engine in self._engines.values():
            engine.dispose()
        self._engines.clear()
        self._root_override = None

    def _get_or_create(self, db_path: Path) -> Engine:
        key = str(db_path)
        if key not in self._engines:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            from sqlalchemy import event as sa_event

            engine = create_engine(f"sqlite:///{db_path}")

            @sa_event.listens_for(engine, "connect")
            def _set_sqlite_pragma(dbapi_conn, connection_record):
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.close()

            self._engines[key] = engine
        return self._engines[key]

    def _migrate_global_db(self, engine: Engine) -> None:
        """Apply idempotent global DB migrations.

        Migrations:
        - Wave 1: drop heartbeat_enabled, heartbeat_cron_expr (old heartbeat system)
        - Wave 2: drop event_filter, event_triggers (replaced by RouteRule table)
        - Wave 3: add resources_json column, populate from per-kind columns + .resource-selection.json
        - Wave 4: add executor column for per-workspace executor selection
        - Wave 5: drop legacy per-kind resource columns (patterns/skills/tools/connectors)
        - Wave 6: add per-workspace sandbox runtime columns
        """
        self._migrate_global_tasks_table(engine)

        inspector = inspect(engine)
        if "workspaces" not in inspector.get_table_names():
            return

        columns = {
            str(column.get("name"))
            for column in inspector.get_columns("workspaces")
        }
        obsolete_columns = {
            "heartbeat_enabled", "heartbeat_cron_expr",  # wave 1
            "event_filter", "event_triggers",            # wave 2
        }
        to_drop = columns & obsolete_columns
        if to_drop:
            # Target schema for legacy rebuild: original columns minus superseded ones.
            # Per-kind columns (patterns/skills/tools/connectors) are preserved here so that
            # wave 3 can still read them; wave 5 drops them after resources_json is populated.
            keep_candidates = [
                "name", "description", "patterns", "skills", "tools",
                "connectors", "channels", "bindings", "project_root",
                "template", "executor", "resources_json",
                "sandbox_enabled", "sandbox_image",
                "enabled", "created_at", "updated_at",
            ]
            keep = [column for column in keep_candidates if column in columns]

            log.info("Migrating workspaces table: dropping %s", ", ".join(sorted(to_drop)))

            col_defs = {
                "name": "VARCHAR NOT NULL PRIMARY KEY",
                "description": "VARCHAR NOT NULL",
                "patterns": "VARCHAR NOT NULL",
                "skills": "VARCHAR NOT NULL",
                "tools": "VARCHAR NOT NULL",
                "connectors": "VARCHAR NOT NULL",
                "channels": "VARCHAR NOT NULL",
                "bindings": "VARCHAR NOT NULL",
                "project_root": "VARCHAR NOT NULL",
                "template": "VARCHAR NOT NULL",
                "executor": "VARCHAR NOT NULL DEFAULT ''",
                "resources_json": "VARCHAR NOT NULL DEFAULT '{}'",
                "sandbox_enabled": "BOOLEAN NOT NULL DEFAULT 0",
                "sandbox_image": "VARCHAR NOT NULL DEFAULT ''",
                "enabled": "BOOLEAN NOT NULL",
                "created_at": "VARCHAR NOT NULL",
                "updated_at": "VARCHAR NOT NULL",
            }
            create_cols = ", ".join(f"{c} {col_defs[c]}" for c in keep)
            col_list = ", ".join(keep)

            with engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS workspaces__migrated"))
                conn.execute(text(f"CREATE TABLE workspaces__migrated ({create_cols})"))
                conn.execute(text(
                    f"INSERT INTO workspaces__migrated ({col_list}) SELECT {col_list} FROM workspaces"
                ))
                conn.execute(text("DROP TABLE workspaces"))
                conn.execute(text("ALTER TABLE workspaces__migrated RENAME TO workspaces"))

            # Refresh columns after drop
            columns = {
                str(column.get("name"))
                for column in inspect(engine).get_columns("workspaces")
            }

        # Wave 4: add executor column for per-workspace executor selection
        # Must run before any SELECT(WorkspaceRecord) since the model includes this column
        if "executor" not in columns:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE workspaces ADD COLUMN executor VARCHAR NOT NULL DEFAULT ''"
                ))
            columns.add("executor")

        # Wave 6: add per-workspace sandbox columns.
        if "sandbox_enabled" not in columns:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE workspaces ADD COLUMN sandbox_enabled BOOLEAN NOT NULL DEFAULT 0"
                ))
            columns.add("sandbox_enabled")
        if "sandbox_image" not in columns:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE workspaces ADD COLUMN sandbox_image VARCHAR NOT NULL DEFAULT ''"
                ))
            columns.add("sandbox_image")

        # Wave 3: add resources_json and populate from old per-kind columns
        if "resources_json" not in columns:
            self._migrate_workspaces_resources_json(engine)
            columns.add("resources_json")

        # Wave 5: drop legacy per-kind columns now that resources_json is authoritative
        self._drop_workspace_per_kind_columns(engine)

        # Migrate bindings from workspace.bindings (JSON) to dedicated bindings table
        self._migrate_bindings_table(engine)

    def _migrate_workspaces_resources_json(self, engine: Engine) -> None:
        """Add resources_json column and populate from existing per-kind columns."""
        log.info("Migrating workspaces table: adding resources_json column")

        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE workspaces ADD COLUMN resources_json VARCHAR NOT NULL DEFAULT '{}'"
            ))

        # Populate resources_json from existing per-kind columns + .resource-selection.json.
        # Uses raw SQL so this migration keeps working after the per-kind columns are
        # removed from the ORM model.
        from intent_claw.models.workspace import ResourceBindingSet

        inspector = inspect(engine)
        existing_cols = {
            str(column.get("name"))
            for column in inspector.get_columns("workspaces")
        }
        per_kind_cols = [c for c in ("patterns", "skills", "tools", "connectors") if c in existing_cols]

        with engine.begin() as conn:
            select_cols = ", ".join(["name", "project_root", *per_kind_cols])
            rows = conn.execute(text(f"SELECT {select_cols} FROM workspaces")).fetchall()

            count = 0
            for row in rows:
                row_map = dict(row._mapping)
                resources_dict: dict[str, list[str]] = {}
                for col in per_kind_cols:
                    raw = row_map.get(col, "[]") or "[]"
                    try:
                        values = json.loads(raw)
                    except Exception:
                        values = []
                    resources_dict[col] = [v for v in values if isinstance(v, str)] if isinstance(values, list) else []

                project_root = row_map.get("project_root") or ""
                if project_root:
                    selection_path = Path(project_root).expanduser() / AIDE_WORKSPACE_DIRNAME / ".resource-selection.json"
                    if selection_path.exists():
                        try:
                            payload = json.loads(selection_path.read_text(encoding="utf-8"))
                            if isinstance(payload, dict):
                                for key in ("tasks", "prompts"):
                                    val = payload.get(key)
                                    if isinstance(val, list):
                                        resources_dict[key] = [v for v in val if isinstance(v, str)]
                        except Exception:
                            log.warning("Failed to read resource selection for %s", row_map.get("name"))

                binding_set = ResourceBindingSet.from_dict(resources_dict)
                conn.execute(
                    text("UPDATE workspaces SET resources_json = :payload WHERE name = :name"),
                    {"payload": binding_set.model_dump_json(), "name": row_map["name"]},
                )
                count += 1

            if count:
                log.info("Populated resources_json for %d workspace(s)", count)

    def _drop_workspace_per_kind_columns(self, engine: Engine) -> None:
        """Drop the legacy per-kind resource columns now that resources_json is authoritative."""
        inspector = inspect(engine)
        columns = {
            str(column.get("name"))
            for column in inspector.get_columns("workspaces")
        }
        legacy = {"patterns", "skills", "tools", "connectors"}
        to_drop = columns & legacy
        if not to_drop:
            return

        log.info("Dropping legacy workspace resource columns: %s", ", ".join(sorted(to_drop)))

        keep_cols = [c for c in columns if c not in legacy]
        col_defs = {
            "name": "VARCHAR NOT NULL PRIMARY KEY",
            "description": "VARCHAR NOT NULL",
            "channels": "VARCHAR NOT NULL",
            "bindings": "VARCHAR NOT NULL",
            "project_root": "VARCHAR NOT NULL",
            "template": "VARCHAR NOT NULL",
            "sandbox_enabled": "BOOLEAN NOT NULL DEFAULT 0",
            "sandbox_image": "VARCHAR NOT NULL DEFAULT ''",
            "enabled": "BOOLEAN NOT NULL",
            "created_at": "VARCHAR NOT NULL",
            "updated_at": "VARCHAR NOT NULL",
            "executor": "VARCHAR NOT NULL DEFAULT ''",
            "resources_json": "VARCHAR NOT NULL DEFAULT '{}'",
        }
        ordered_keep = [c for c in col_defs if c in keep_cols]
        create_cols = ", ".join(f"{c} {col_defs[c]}" for c in ordered_keep)
        col_list = ", ".join(ordered_keep)

        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS workspaces__migrated"))
            conn.execute(text(f"CREATE TABLE workspaces__migrated ({create_cols})"))
            conn.execute(text(
                f"INSERT INTO workspaces__migrated ({col_list}) SELECT {col_list} FROM workspaces"
            ))
            conn.execute(text("DROP TABLE workspaces"))
            conn.execute(text("ALTER TABLE workspaces__migrated RENAME TO workspaces"))

    def _migrate_bindings_table(self, engine: Engine) -> None:
        """Migrate bindings from workspace.bindings (JSON) to dedicated bindings table.

        Idempotent: can be safely run multiple times.
        """
        import json
        from sqlmodel import Session, select
        from intent_claw.models.db import BindingRecord, WorkspaceRecord

        inspector = inspect(engine)

        # Check if bindings table exists
        if "bindings" not in inspector.get_table_names():
            log.info("Bindings table not yet created, skipping migration")
            return

        # Check if workspaces table exists
        if "workspaces" not in inspector.get_table_names():
            return

        with Session(engine) as session:
            # Count existing bindings
            existing_count = len(list(session.exec(select(BindingRecord)).all()))

            # Load all workspaces
            workspaces = list(session.exec(select(WorkspaceRecord)).all())

            if not workspaces:
                return

            migrated = 0
            skipped = 0

            for workspace in workspaces:
                try:
                    if not workspace.bindings or workspace.bindings == "[]":
                        continue

                    bindings_data = json.loads(workspace.bindings)
                    if not bindings_data:
                        continue

                    for binding in bindings_data:
                        channel = binding.get("channel", "")
                        session_id = binding.get("session_id", "")

                        if not channel:
                            continue

                        binding_id = BindingRecord.make_id(channel, session_id)

                        # Check if already exists
                        existing = session.get(BindingRecord, binding_id)
                        if existing:
                            skipped += 1
                            continue

                        # Create new binding
                        record = BindingRecord(
                            id=binding_id,
                            workspace=workspace.name,
                            channel=channel,
                            session_id=session_id,
                            created_at="",
                        )
                        session.add(record)
                        migrated += 1

                except Exception as e:
                    log.warning(f"Failed to migrate bindings for workspace {workspace.name}: {e}")
                    continue

            session.commit()

            if migrated > 0 or existing_count > 0:
                log.info(f"Bindings migration: {migrated} migrated, {skipped} skipped, {existing_count} existing")

    def _migrate_global_tasks_table(self, engine: Engine) -> None:
        columns = self._workspace_table_columns(engine, "tasks")
        if not columns:
            return

        needs_migration = (
            "task_md" not in columns
            or "max_steps" not in columns
            or "context_mode" not in columns
            or "node_context" not in columns
            or "acceptance_prompts" in columns
            or "autoapprove" in columns
            or "prompt_template" in columns
            or "mainline" in columns
            or "pattern_depth" in columns
            or "pattern_node_prompts" in columns
            or "target_kind" in columns
            or "target_name" in columns
        )
        if needs_migration:
            log.info("Migrating tasks table to unified execution schema")
            select_exprs = {
                "description": self._coalesce_existing_columns(columns, "description", fallback="''"),
                "task_dir": self._coalesce_existing_columns(columns, "task_dir", fallback="''"),
                "task_md": self._coalesce_existing_columns(
                    columns,
                    "task_md",
                    "mainline",
                    "prompt_template",
                    fallback="''",
                ),
                "session_mode": self._coalesce_existing_columns(columns, "session_mode", fallback="'new'"),
                "session_id_override": self._coalesce_existing_columns(
                    columns,
                    "session_id_override",
                    fallback="''",
                ),
                "executor": self._coalesce_existing_columns(columns, "executor", fallback="''"),
                "pattern": self._coalesce_existing_columns(columns, "pattern", fallback="'ralphloop'"),
                "max_steps": self._coalesce_existing_columns(
                    columns,
                    "max_steps",
                    "pattern_depth",
                    fallback="0",
                ),
                "context_mode": self._coalesce_existing_columns(
                    columns,
                    "context_mode",
                    fallback="'continuous'",
                ),
                "node_context": self._coalesce_existing_columns(
                    columns,
                    "node_context",
                    "pattern_node_prompts",
                    fallback="'{}'",
                ),
                "tools": self._coalesce_existing_columns(columns, "tools", fallback="'[]'"),
                "default_evaluate_mode": self._coalesce_existing_columns(
                    columns,
                    "default_evaluate_mode",
                    fallback="'hitl'",
                ),
                "default_evaluate_resources": self._coalesce_existing_columns(
                    columns,
                    "default_evaluate_resources",
                    fallback="'[]'",
                ),
                "node_evaluate_modes": self._coalesce_existing_columns(
                    columns,
                    "node_evaluate_modes",
                    fallback="'{}'",
                ),
                "node_evaluate_resources": self._coalesce_existing_columns(
                    columns,
                    "node_evaluate_resources",
                    fallback="'{}'",
                ),
                "publish_outbound": self._coalesce_existing_columns(
                    columns,
                    "publish_outbound",
                    fallback="1",
                ),
                "cron_expr": self._coalesce_existing_columns(columns, "cron_expr", fallback="''"),
                "enabled": self._coalesce_existing_columns(columns, "enabled", fallback="1"),
                "last_run_at": self._column_or_fallback(columns, "last_run_at", fallback="NULL"),
                "run_count": self._coalesce_existing_columns(columns, "run_count", fallback="0"),
                "error_count": self._coalesce_existing_columns(columns, "error_count", fallback="0"),
                "last_error": self._column_or_fallback(columns, "last_error", fallback="NULL"),
                "created_at": self._coalesce_existing_columns(columns, "created_at", fallback="''"),
                "updated_at": self._coalesce_existing_columns(columns, "updated_at", fallback="''"),
            }
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS tasks__migrated"))
                conn.execute(text("""
                    CREATE TABLE tasks__migrated (
                        id VARCHAR NOT NULL PRIMARY KEY,
                        name VARCHAR NOT NULL,
                        workspace VARCHAR NOT NULL,
                        description VARCHAR NOT NULL,
                        task_dir VARCHAR NOT NULL,
                        task_md VARCHAR NOT NULL,
                        session_mode VARCHAR NOT NULL,
                        session_id_override VARCHAR NOT NULL,
                        executor VARCHAR NOT NULL,
                        pattern VARCHAR NOT NULL,
                        max_steps INTEGER NOT NULL,
                        context_mode VARCHAR NOT NULL,
                        node_context JSON NOT NULL,
                        tools JSON NOT NULL DEFAULT '[]',
                        default_evaluate_mode VARCHAR NOT NULL DEFAULT 'hitl',
                        default_evaluate_resources JSON NOT NULL DEFAULT '[]',
                        node_evaluate_modes JSON NOT NULL DEFAULT '{}',
                        node_evaluate_resources JSON NOT NULL DEFAULT '{}',
                        publish_outbound BOOLEAN NOT NULL,
                        cron_expr VARCHAR NOT NULL,
                        enabled BOOLEAN NOT NULL,
                        last_run_at VARCHAR,
                        run_count INTEGER NOT NULL,
                        error_count INTEGER NOT NULL,
                        last_error VARCHAR,
                        created_at VARCHAR NOT NULL,
                        updated_at VARCHAR NOT NULL
                    )
                """))
                conn.execute(text("""
                    INSERT INTO tasks__migrated (
                        id,
                        name,
                        workspace,
                        description,
                        task_dir,
                        task_md,
                        session_mode,
                        session_id_override,
                        executor,
                        pattern,
                        max_steps,
                        context_mode,
                        node_context,
                        tools,
                        default_evaluate_mode,
                        default_evaluate_resources,
                        node_evaluate_modes,
                        node_evaluate_resources,
                        publish_outbound,
                        cron_expr,
                        enabled,
                        last_run_at,
                        run_count,
                        error_count,
                        last_error,
                        created_at,
                        updated_at
                    )
                    SELECT
                        id,
                        name,
                        workspace,
                        {description},
                        {task_dir},
                        {task_md},
                        {session_mode},
                        {session_id_override},
                        {executor},
                        {pattern},
                        {max_steps},
                        {context_mode},
                        {node_context},
                        {tools},
                        {default_evaluate_mode},
                        {default_evaluate_resources},
                        {node_evaluate_modes},
                        {node_evaluate_resources},
                        {publish_outbound},
                        {cron_expr},
                        {enabled},
                        {last_run_at},
                        {run_count},
                        {error_count},
                        {last_error},
                        {created_at},
                        {updated_at}
                    FROM tasks
                """.format(**select_exprs)))
                conn.execute(text("DROP TABLE tasks"))
                conn.execute(text("ALTER TABLE tasks__migrated RENAME TO tasks"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_name ON tasks (name)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_workspace ON tasks (workspace)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_workspace_name ON tasks (workspace, name)"))

        # Additive migrations for columns introduced after the unified task schema.
        columns = self._workspace_table_columns(engine, "tasks")
        if not columns:
            return

        alter_statements: list[str] = []
        if "session_id_override" not in columns:
            alter_statements.append(
                "ALTER TABLE tasks ADD COLUMN session_id_override VARCHAR NOT NULL DEFAULT ''"
            )
        if "default_evaluate_mode" not in columns:
            alter_statements.append(
                "ALTER TABLE tasks ADD COLUMN default_evaluate_mode VARCHAR NOT NULL DEFAULT 'hitl'"
            )
        if "default_evaluate_resources" not in columns:
            alter_statements.append(
                "ALTER TABLE tasks ADD COLUMN default_evaluate_resources JSON NOT NULL DEFAULT '[]'"
            )
        if "node_evaluate_modes" not in columns:
            alter_statements.append(
                "ALTER TABLE tasks ADD COLUMN node_evaluate_modes JSON NOT NULL DEFAULT '{}'"
            )
        if "node_evaluate_resources" not in columns:
            alter_statements.append(
                "ALTER TABLE tasks ADD COLUMN node_evaluate_resources JSON NOT NULL DEFAULT '{}'"
            )
        if "tools" not in columns:
            alter_statements.append(
                "ALTER TABLE tasks ADD COLUMN tools JSON NOT NULL DEFAULT '[]'"
            )

        if alter_statements:
            with engine.begin() as conn:
                for statement in alter_statements:
                    conn.execute(text(statement))

        with engine.begin() as conn:
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_name ON tasks (name)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_workspace ON tasks (workspace)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_workspace_name ON tasks (workspace, name)"))

    @staticmethod
    def _workspace_table_columns(engine: Engine, table_name: str) -> set[str]:
        inspector = inspect(engine)
        if table_name not in inspector.get_table_names():
            return set()
        return {
            str(column.get("name"))
            for column in inspector.get_columns(table_name)
        }

    @staticmethod
    def _column_or_fallback(
        columns: set[str],
        *candidates: str,
        fallback: str,
    ) -> str:
        """Return the first available column reference, else the fallback SQL."""
        for candidate in candidates:
            if candidate in columns:
                return candidate
        return fallback

    @classmethod
    def _coalesce_existing_columns(
        cls,
        columns: set[str],
        *candidates: str,
        fallback: str,
    ) -> str:
        """COALESCE available columns, else return fallback SQL."""
        existing = [
            cls._column_or_fallback(columns, candidate, fallback="")
            for candidate in candidates
            if candidate in columns
        ]
        if not existing:
            return fallback
        if len(existing) == 1:
            return f"COALESCE({existing[0]}, {fallback})"
        return f"COALESCE({', '.join(existing)}, {fallback})"

    def _cleanup_obsolete_workspace_tables(self, engine: Engine) -> None:
        """Drop superseded tables. No data migration is needed."""
        with engine.begin() as conn:
            for obsolete_table in ("agent_events", "sessions__legacy_migration", "sessions__migrated"):
                conn.execute(text(f"DROP TABLE IF EXISTS {obsolete_table}"))

    def _migrate_workspace_sessions_table(self, engine: Engine) -> None:
        """Reset derived sessions index table when an old schema is detected.

        The canonical conversation data lives in JSONL session files, so the
        SQLite `sessions` table can be safely rebuilt when its schema drifts.
        """
        inspector = inspect(engine)
        if "sessions" not in inspector.get_table_names():
            return

        current_columns = {
            str(column.get("name"))
            for column in inspector.get_columns("sessions")
        }
        expected_columns = {name for name, _ in _WORKSPACE_SESSION_SCHEMA}
        if current_columns == expected_columns:
            return

        log.info(
            "Resetting derived workspace sessions table due to schema drift: have=%s expected=%s",
            sorted(current_columns),
            sorted(expected_columns),
        )
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS sessions"))

    def _ensure_workspace_session_indexes(self, engine: Engine) -> None:
        with engine.begin() as conn:
            for name, columns in _WORKSPACE_SESSION_INDEXES:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {name} ON sessions ({columns})"
                ))

    @staticmethod
    def _ensure_table_registrations() -> None:
        """Import DB models so SQLModel tables register before create_all()."""
        import intent_claw.models.db  # noqa: F401


# Module-level singleton
engine_manager = EngineManager()

# ── Module-level engine aliases ──────────────────────────────────────

register_global_table = engine_manager.register_global_table
register_workspace_table = engine_manager.register_workspace_table
get_global_engine = engine_manager.get_global_engine
get_workspace_engine = engine_manager.get_workspace_engine
init_global_db = engine_manager.init_global_db
init_workspace_db = engine_manager.init_workspace_db


# ── Generic base store ───────────────────────────────────────────────

T = TypeVar("T", bound=SQLModel)


class BaseStore(Generic[T]):
    """Reusable CRUD mixin for SQLModel tables with ``str`` primary keys."""

    _model: type[T]  # set by each subclass as class variable

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def _save(self, record: T) -> None:
        with Session(self._engine) as s:
            s.merge(record)
            s.commit()

    def _get(self, pk: str) -> T | None:
        with Session(self._engine) as s:
            return s.get(self._model, pk)

    def _delete(self, pk: str) -> bool:
        with Session(self._engine) as s:
            row = s.get(self._model, pk)
            if row is None:
                return False
            s.delete(row)
            s.commit()
            return True

    def _list_all(self) -> list[T]:
        with Session(self._engine) as s:
            return list(s.exec(select(self._model)).all())

    def _set_field(self, pk: str, field: str, value: object) -> bool:
        """Update a single field on a record by primary key."""
        with Session(self._engine) as s:
            row = s.get(self._model, pk)
            if row is None:
                return False
            setattr(row, field, value)
            if hasattr(row, "updated_at"):
                from datetime import datetime, timezone
                setattr(row, "updated_at", datetime.now(timezone.utc).isoformat())
            s.add(row)
            s.commit()
            return True


# ── Test helpers ──────────────────────────────────────────────────────


def set_global_root(path: Path) -> None:
    """Override the global DB root directory (for testing)."""
    engine_manager.root = path


def reset_engines() -> None:
    """Dispose all cached engines and clear the cache (for testing)."""
    engine_manager.reset()
