import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


class InventoryLimit(ValueError):
    """A complete bounded observation cannot be returned."""


class RowBudget:
    """Shared row and raw field-byte accounting across one or more queries."""
    def __init__(self, rows, bytes_, label):
        self.max_rows = rows
        self.max_bytes = bytes_
        self.label = label
        self.count = self.used = 0

    def charge(self, count, size):
        if self.count + count > self.max_rows:
            raise InventoryLimit(f'{self.label} inventory exceeds limit')
        if self.used + size > self.max_bytes:
            raise InventoryLimit(f'{self.label} inventory byte budget exceeded')
        self.count += count
        self.used += size

    @staticmethod
    def size(fields):
        return sum(len(v.encode('utf-8')) if type(v) is str else
                   len(v) if type(v) is bytes else 8 for v in fields)

    def rows(self, cursor):
        for row in cursor:
            self.charge(1, self.size(row))
            yield row


@contextmanager
def sqlite_row_limit(conn, maximum, label):
    """Never widen a stricter caller limit, and restore it on every exit."""
    if not hasattr(conn, 'setlimit'):
        raise ValueError(f'bounded {label} requires SQLite connection limits')
    previous = conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, min(previous, maximum))
    try:
        yield
    except sqlite3.DataError as exc:
        raise ValueError(f'{label} row exceeds limit or is invalid') from exc
    finally:
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, previous)

def _fixed_identifiers(fields):
    if (not isinstance(fields, (list, tuple)) or not fields
            or any(type(field) is not str or not field.isascii()
                   or not field.isidentifier() for field in fields)
            or len({field.lower() for field in fields}) != len(fields)):
        raise ValueError('invalid guarded field identifiers')
    return tuple(fields)


def require_stored_columns(conn, table, fields, *, message, primary_key=None, key_message=None):
    """Require ordinary exact columns in the main database, even when empty."""
    _fixed_identifiers((table,))
    expected = _fixed_identifiers(fields)
    schema = conn.execute('SELECT type,sql FROM main.sqlite_master WHERE name=?',
                          (table,)).fetchone()
    if (schema is None or schema[0] != 'table' or type(schema[1]) is not str
            or not schema[1].upper().startswith('CREATE TABLE ')):
        raise ValueError(message)
    columns = list(conn.execute(f'PRAGMA main.table_xinfo([{table}])'))
    if (len(columns) != len(expected)
            or {column[1] for column in columns} != set(expected)
            or any(column[6] != 0 for column in columns)):
        raise ValueError(message)
    if primary_key is not None:
        key = _fixed_identifiers(primary_key)
        actual = sorted((column[5], column[1]) for column in columns if column[5])
        if actual != list(enumerate(key, 1)):
            raise ValueError(key_message or message)
    return columns


def guarded_field_projection(fields, maximum):
    """SQL projection of required fields, redacting NULL or oversized rows.

    Only fixed internal column identifiers are accepted. Square brackets
    prevent SQLite's double-quoted unknown-identifier string fallback.
    """
    fields = _fixed_identifiers(fields)
    if type(maximum) is not int or maximum < 1:
        raise ValueError('invalid guarded field byte cap')
    quoted = tuple(f'[{field}]' for field in fields)
    lengths = '+'.join(f'length(CAST({field} AS BLOB))' for field in quoted)
    columns = ','.join(
        f'CASE WHEN {lengths} <= ? THEN {field} END AS {field}' for field in quoted)
    return columns, (maximum,) * len(quoted)


def guarded_local_mutation(conn, table, operation, sql, args, *, message, allow_noop=False):
    """Run one fixed internal insert/delete in a caller-owned transaction.

    Use a dedicated connection with no preexisting authorizer. The caller must
    roll back on failure; this helper never commits, starts, or ends a transaction.
    """
    if not conn.in_transaction:
        raise ValueError('guarded local mutation requires an active transaction')
    if operation not in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE):
        raise ValueError('invalid guarded mutation operation')
    if type(allow_noop) is not bool or (allow_noop and operation != sqlite3.SQLITE_INSERT):
        raise ValueError('invalid guarded mutation no-op policy')

    def authorize(action, name, column, database, origin):
        if (action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)
                and not (action == operation and name == table
                         and database == 'main' and origin is None)):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(authorize)
    try:
        before = conn.total_changes
        cur = conn.execute(sql, args)
        allowed = (0, 1) if allow_noop else (1,)
        if cur.rowcount not in allowed or conn.total_changes - before != cur.rowcount:
            raise ValueError(message)
        return cur
    finally:
        conn.set_authorizer(None)


def data_dir():
    base=Path(os.environ.get("XDG_DATA_HOME", Path.home()/".local"/"share")) / "cybermind"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    try: base.chmod(0o700)
    except OSError: pass
    return base

def _install_audit_guards(conn):
    """Block ordinary row mutation, deletion and replacement in local SQL.
    Not WORM storage: a privileged database/file owner can remove triggers.
    """
    conn.executescript("""
    CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS audit_no_replace BEFORE INSERT ON audit
    WHEN EXISTS (SELECT 1 FROM audit WHERE id=NEW.id)
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
    """)

def connect(path=None):
    db=Path(path) if path else data_dir()/"cybermind.db"
    db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    c=sqlite3.connect(db, factory=ClosingConnection)
    c.row_factory=sqlite3.Row
    c.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS missions(id INTEGER PRIMARY KEY, title TEXT NOT NULL, objective TEXT NOT NULL, scope_json TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, mission_id INTEGER NOT NULL REFERENCES missions(id), action_hash TEXT NOT NULL, reason TEXT NOT NULL, approved_at TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS findings(id INTEGER PRIMARY KEY, mission_id INTEGER NOT NULL REFERENCES missions(id), fingerprint TEXT NOT NULL, severity TEXT NOT NULL, confidence REAL NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL, source TEXT NOT NULL, UNIQUE(mission_id,fingerprint));
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, event TEXT NOT NULL, details TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS evidence(id INTEGER PRIMARY KEY, mission_id INTEGER NOT NULL REFERENCES missions(id), label TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL, added_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS mission_cycle_runs(
        run_id TEXT PRIMARY KEY, mission_id INTEGER NOT NULL REFERENCES missions(id),
        request TEXT NOT NULL, target TEXT NOT NULL, workflow_id TEXT NOT NULL,
        status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS mission_cycle_steps(
        run_id TEXT NOT NULL REFERENCES mission_cycle_runs(run_id),
        tool_id TEXT NOT NULL, ordinal INTEGER NOT NULL, status TEXT NOT NULL,
        approval_id INTEGER, output_json TEXT, output_sha256 TEXT,
        started_at TEXT, completed_at TEXT, last_error TEXT,
        PRIMARY KEY(run_id, tool_id)
    );
    CREATE TABLE IF NOT EXISTS mission_relationships(
        parent_mission_id INTEGER NOT NULL REFERENCES missions(id),
        child_mission_id INTEGER NOT NULL UNIQUE REFERENCES missions(id),
        relationship TEXT NOT NULL CHECK(relationship='follow_up'),
        proposal_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(parent_mission_id, child_mission_id)
    );
    """)
    _install_audit_guards(c)
    c.commit()
    try: db.chmod(0o600)
    except OSError: pass
    return c
