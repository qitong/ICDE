from typing import Generator, Optional

from sqlalchemy import create_engine, Engine, text
from sqlalchemy.orm import sessionmaker, Session

from .config import DATABASE_URL

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30},  # SQLite specific
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    """Dependency to get database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _scripts_table_needs_s1_migration(raw_conn) -> bool:
    """
    Detect whether an existing SQLite `scripts` table predates S1:
    1. Missing `project_id` column, OR
    2. Retains a legacy global unconditional `UNIQUE(name)` constraint / index.
    """
    cur = raw_conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scripts'")
    if cur.fetchone() is None:
        return False

    cur.execute("PRAGMA table_info('scripts')")
    columns = [row[1] for row in cur.fetchall()]
    if "project_id" not in columns:
        return True

    cur.execute("PRAGMA index_list('scripts')")
    index_rows = cur.fetchall()
    for idx_row in index_rows:
        idx_name = idx_row[1]
        is_unique = bool(idx_row[2])
        if not is_unique:
            continue
        cur.execute(f'PRAGMA index_info("{idx_name}")')
        idx_cols = [r[2] for r in cur.fetchall()]
        if idx_cols == ["name"]:
            cur.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                (idx_name,),
            )
            sql_row = cur.fetchone()
            idx_sql = sql_row[0] if sql_row else None
            # sqlite_autoindex_* has sql=None (table-wide inline UNIQUE(name));
            # legacy explicit unique index without WHERE is also global.
            if idx_sql is None or "WHERE" not in idx_sql.upper():
                return True

    return False


def migrate_sqlite_schema(target_engine: Optional[Engine] = None) -> bool:
    """
    Idempotently migrate pre-S1 SQLite `scripts` schema to per-project uniqueness:
    - Adds nullable `project_id` (`REFERENCES projects(id) ON DELETE CASCADE`)
    - Preserves all legacy rows with `project_id = NULL` (unassigned pool)
    - Drops legacy global `UNIQUE(name)` and creates partial unique indexes:
      * `uq_scripts_project_name ON scripts(project_id, name) WHERE project_id IS NOT NULL`
      * `uq_scripts_unassigned_name ON scripts(name) WHERE project_id IS NULL`

    Returns True if a table rebuild migration was executed, False if already up to date.
    """
    active_engine = target_engine or engine
    if active_engine.dialect.name != "sqlite":
        return False

    raw_conn = active_engine.raw_connection()
    migrated = False
    try:
        if _scripts_table_needs_s1_migration(raw_conn):
            cur = raw_conn.cursor()
            cur.execute("PRAGMA foreign_keys")
            fk_row = cur.fetchone()
            prev_fk = int(fk_row[0]) if fk_row else 0

            cur.execute("PRAGMA table_info('scripts')")
            existing_cols = [row[1] for row in cur.fetchall()]

            target_columns_ddl = [
                ("id", "VARCHAR(36) NOT NULL PRIMARY KEY"),
                ("project_id", "VARCHAR(36) REFERENCES projects(id) ON DELETE CASCADE"),
                ("name", "VARCHAR(100) NOT NULL"),
                ("display_name", "VARCHAR(255) NOT NULL"),
                ("description", "TEXT NOT NULL"),
                ("keywords", "TEXT"),
                ("language", "VARCHAR(20)"),
                ("code", "TEXT NOT NULL"),
                ("input_requirements", "TEXT"),
                ("output_description", "TEXT"),
                ("parameters_schema", "TEXT"),
                ("returns_schema", "TEXT"),
                ("functions", "TEXT"),
                ("use_cases", "TEXT"),
                ("example_calls", "TEXT"),
                ("created_by", "VARCHAR(50)"),
                ("created_from_prompt", "TEXT"),
                ("usage_count", "INTEGER DEFAULT 0"),
                ("last_used_at", "DATETIME"),
                ("version", "INTEGER DEFAULT 1"),
                ("parent_script_id", "VARCHAR(36) REFERENCES scripts(id) ON DELETE SET NULL"),
                ("created_at", "DATETIME"),
                ("updated_at", "DATETIME"),
            ]
            target_col_names = [c[0] for c in target_columns_ddl]
            shared_cols = [c for c in target_col_names if c in existing_cols]
            quoted_cols = ", ".join(f'"{c}"' for c in shared_cols)
            ddl_body = ",\n                    ".join(
                f'"{col_name}" {col_type}' for col_name, col_type in target_columns_ddl
            )

            cur.execute("PRAGMA foreign_keys = OFF")
            try:
                cur.execute("BEGIN IMMEDIATE")
                cur.execute("DROP TABLE IF EXISTS scripts__s1_new")
                cur.execute(f"CREATE TABLE scripts__s1_new (\n                    {ddl_body}\n                )")
                if shared_cols:
                    cur.execute(
                        f"INSERT INTO scripts__s1_new ({quoted_cols}) SELECT {quoted_cols} FROM scripts"
                    )
                cur.execute("DROP TABLE scripts")
                cur.execute("ALTER TABLE scripts__s1_new RENAME TO scripts")
                raw_conn.commit()
                migrated = True
            except Exception:
                raw_conn.rollback()
                raise
            finally:
                if prev_fk:
                    cur.execute("PRAGMA foreign_keys = ON")
    finally:
        raw_conn.close()

    # Ensure partial unique indexes and project_id index exist whenever `scripts` exists,
    # and upgrade any legacy `dataset_variables` draft table lacking S2 overlay columns.
    with active_engine.begin() as conn:
        dv_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dataset_variables'")
        ).fetchone()
        if dv_exists is not None:
            dv_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info('dataset_variables')")).fetchall()
            }
            required_s2_cols = {"file_id", "column_name", "inferred_data_type", "effective_data_type"}
            if not required_s2_cols.issubset(dv_cols):
                conn.execute(text("DROP TABLE dataset_variables"))
                migrated = True
            else:
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_dataset_variables_dataset_id "
                        "ON dataset_variables (dataset_id)"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_dataset_variables_file_id "
                        "ON dataset_variables (file_id)"
                    )
                )
                conn.execute(
                    text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_dataset_file_column "
                        "ON dataset_variables (dataset_id, file_id, column_name)"
                    )
                )

        tbl_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scripts'")
        ).fetchone()
        if tbl_exists is not None:
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_scripts_project_id ON scripts (project_id)")
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_scripts_project_name "
                    "ON scripts (project_id, name) WHERE project_id IS NOT NULL"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_scripts_unassigned_name "
                    "ON scripts (name) WHERE project_id IS NULL"
                )
            )

        proj_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'")
        ).fetchone()
        if proj_exists is not None:
            proj_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info('projects')")).fetchall()
            }
            if "synthetic_seed_key" not in proj_cols:
                conn.execute(
                    text("ALTER TABLE projects ADD COLUMN synthetic_seed_key VARCHAR(64)")
                )
                migrated = True
            if "synthetic_seed_manifest" not in proj_cols:
                conn.execute(
                    text("ALTER TABLE projects ADD COLUMN synthetic_seed_manifest TEXT")
                )
                migrated = True
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_projects_synthetic_seed_key "
                    "ON projects (synthetic_seed_key) WHERE synthetic_seed_key IS NOT NULL"
                )
            )

        cm_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_messages'")
        ).fetchone()
        if cm_exists is not None:
            cm_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info('chat_messages')")).fetchall()
            }
            for col_name, col_ddl in (
                ("error_code", "VARCHAR(64)"),
                ("execution_mode", "VARCHAR(64)"),
                ("degraded_reason", "TEXT"),
            ):
                if col_name not in cm_cols:
                    conn.execute(
                        text(f"ALTER TABLE chat_messages ADD COLUMN {col_name} {col_ddl}")
                    )
                    migrated = True

        cd_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cohort_drafts'")
        ).fetchone()
        if cd_exists is not None:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_cohort_drafts_project_id "
                    "ON cohort_drafts (project_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_cohort_drafts_dataset_id "
                    "ON cohort_drafts (dataset_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_cohort_drafts_file_id "
                    "ON cohort_drafts (file_id)"
                )
            )

        cda_exists = conn.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='cohort_date_adjudications'"
            )
        ).fetchone()
        if cda_exists is not None:
            cda_cols = {
                row[1]
                for row in conn.execute(
                    text("PRAGMA table_info('cohort_date_adjudications')")
                ).fetchall()
            }
            if "adjudicated_at" not in cda_cols:
                conn.execute(
                    text(
                        "ALTER TABLE cohort_date_adjudications "
                        "ADD COLUMN adjudicated_at DATETIME"
                    )
                )
                conn.execute(
                    text(
                        "UPDATE cohort_date_adjudications "
                        "SET adjudicated_at = COALESCE(updated_at, CURRENT_TIMESTAMP) "
                        "WHERE adjudicated_at IS NULL"
                    )
                )
                migrated = True
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_cohort_date_adjudications_draft_id "
                    "ON cohort_date_adjudications (draft_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_cohort_date_adjudications_project_id "
                    "ON cohort_date_adjudications (project_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_cohort_draft_step_subject "
                    "ON cohort_date_adjudications (draft_id, step_id, subject_id)"
                )
            )

        cta_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_turn_audits'")
        ).fetchone()
        if cta_exists is not None:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_chat_turn_audits_project_id "
                    "ON chat_turn_audits (project_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_chat_turn_audits_conv_turn "
                    "ON chat_turn_audits (conversation_id, turn_index)"
                )
            )

        cte_exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_turn_events'")
        ).fetchone()
        if cte_exists is not None:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_chat_turn_events_project_id "
                    "ON chat_turn_events (project_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_chat_turn_events_conv_seq "
                    "ON chat_turn_events (conversation_id, sequence_no)"
                )
            )

    return migrated


def init_db(target_engine: Optional[Engine] = None) -> None:
    """Initialize database tables and apply idempotent SQLite schema migrations."""
    active_engine = target_engine or engine
    from .models.base import Base
    from .models import cohort, project, dataset, dataset_variable, script, chat  # noqa: F401

    # Migrate legacy pre-S1 `scripts` table BEFORE `create_all` attempts partial index creation
    migrate_sqlite_schema(active_engine)
    Base.metadata.create_all(bind=active_engine)
    migrate_sqlite_schema(active_engine)
