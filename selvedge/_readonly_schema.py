"""Shared read-only shape validation; never opens or changes a database."""

import sqlite3

# Candidate exact table shape pinned to released 0.3.18; not upstream contract.
REQUIRED_COLUMNS: dict[str, list[tuple[int, str, str, int, str | None, int]]] = {'events': [(0, 'id', 'TEXT', 0, None, 1), (1, 'timestamp', 'TEXT', 1, None, 0), (2, 'entity_type', 'TEXT', 1, "'other'", 0), (3, 'entity_path', 'TEXT', 1, None, 0), (4, 'change_type', 'TEXT', 1, None, 0), (5, 'diff', 'TEXT', 1, "''", 0), (6, 'reasoning', 'TEXT', 1, "''", 0), (7, 'agent', 'TEXT', 1, "''", 0), (8, 'session_id', 'TEXT', 1, "''", 0), (9, 'git_commit', 'TEXT', 1, "''", 0), (10, 'project', 'TEXT', 1, "''", 0), (11, 'changeset_id', 'TEXT', 1, "''", 0), (12, 'metadata', 'TEXT', 1, "'{}'", 0), (13, 'revisit_after', 'TEXT', 0, None, 0), (14, 'expires_when', 'TEXT', 0, None, 0), (15, 'supersedes', 'TEXT', 0, None, 0), (16, 'constraint', 'TEXT', 0, None, 0), (17, 'stale_when', 'TEXT', 0, None, 0)], 'tool_calls': [(0, 'id', 'TEXT', 0, None, 1), (1, 'timestamp', 'TEXT', 1, None, 0), (2, 'tool_name', 'TEXT', 1, None, 0), (3, 'entity_path', 'TEXT', 1, "''", 0), (4, 'success', 'INTEGER', 1, '1', 0), (5, 'error_msg', 'TEXT', 1, "''", 0), (6, 'agent', 'TEXT', 1, "''", 0)], 'path_migrations': [(0, 'id', 'TEXT', 0, None, 1), (1, 'timestamp', 'TEXT', 1, None, 0), (2, 'rows_scanned', 'INTEGER', 1, '0', 0), (3, 'rows_rewritten', 'INTEGER', 1, '0', 0), (4, 'collisions', 'INTEGER', 1, '0', 0), (5, 'agent', 'TEXT', 1, "''", 0), (6, 'detail', 'TEXT', 1, "'{}'", 0)], 'event_chain': [(0, 'seq', 'INTEGER', 0, None, 1), (1, 'kind', 'TEXT', 1, None, 0), (2, 'event_id', 'TEXT', 1, "''", 0), (3, 'core_hash', 'TEXT', 1, None, 0), (4, 'prev_hash', 'TEXT', 1, "''", 0), (5, 'chain_hash', 'TEXT', 1, None, 0), (6, 'canon', 'TEXT', 1, "'selvedge-chain/1'", 0), (7, 'detail', 'TEXT', 1, "'{}'", 0)], 'schema_migrations': [(0, 'version', 'INTEGER', 0, None, 1), (1, 'name', 'TEXT', 1, None, 0), (2, 'applied_at', 'TEXT', 1, None, 0)]}



def validate_read_only_schema(conn: sqlite3.Connection) -> None:
    """Validate the existing migration ledger and required table shapes in a read transaction."""
    from .migrations import MIGRATIONS

    try:
        ledger = [(row[0], row[1]) for row in
                  conn.execute("SELECT version, name FROM schema_migrations")]
        actual = set(ledger)
        expected = {(migration.version, migration.name) for migration in MIGRATIONS}
        if actual != expected or len(ledger) != len(expected):
            raise ValueError("Unsupported read-only schema migration ledger")
        for table, columns in REQUIRED_COLUMNS.items():
            kind = conn.execute(
                "SELECT type, sql FROM sqlite_master WHERE name=?", (table,)
            ).fetchone()
            if kind is None or kind[0] != "table" or "VIRTUAL TABLE" in (kind[1] or "").upper():
                raise ValueError("Unsupported read-only schema table")
            # Historical ALTER TABLE migrations append different column
            # ordinals; reads address fields by name, not physical order.
            present = {tuple(row)[1:] for row in conn.execute(f'PRAGMA table_info("{table}")')}
            if {column[1:] for column in columns} != present:
                raise ValueError("Unsupported read-only schema columns")
    except sqlite3.DatabaseError as exc:
        raise ValueError("Unsupported or invalid read-only database schema") from exc
