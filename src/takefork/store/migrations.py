"""Versioned SQL migrations with verified SQLite backups.

Each pending ``store/migrations/NNN_name.sql`` file is applied inside a
transaction only after a backup of the current database has been created with
the SQLite backup API and verified (integrity check + table inventory) through
a real connection. Applied migrations are recorded in ``schema_migrations``
with their checksum, timestamp, backup path and verification result.

Re-running migrations is idempotent. A changed checksum for an already-applied
migration is an error. Backups live under ``<db dir>/backups`` by default and
can be restored with :func:`restore_backup`.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from takefork.store.util import utc_now

_MIGRATION_FILE_RE = re.compile(r"^(\d+)_([a-z0-9_]+)\.sql$")
DEFAULT_BACKUP_KEEP = 20


class MigrationError(RuntimeError):
    """A migration could not be discovered, backed up, applied or verified."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    filename: str
    sql: str
    checksum: str


@dataclass(frozen=True)
class MigrationRecord:
    version: int
    name: str
    checksum: str
    applied_at: str
    backup_path: str | None = None
    backup_verified: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "name": self.name,
            "checksum": self.checksum,
            "applied_at": self.applied_at,
            "backup_path": self.backup_path,
            "backup_verified": self.backup_verified,
        }


_SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    checksum TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    backup_path TEXT,
    backup_verified INTEGER NOT NULL DEFAULT 0
)
"""


def package_migrations_dir() -> Path:
    return Path(__file__).resolve().parent / "migrations"


def discover_migrations(migrations_dir: str | Path | None = None) -> list[Migration]:
    """Read ``NNN_name.sql`` migrations in ascending version order."""
    directory = Path(migrations_dir) if migrations_dir is not None else package_migrations_dir()
    if not directory.is_dir():
        raise MigrationError(f"migrations directory not found: {directory}")
    found: list[Migration] = []
    seen_versions: dict[int, str] = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        if not name.endswith(".sql") or name.endswith(".down.sql"):
            continue
        match = _MIGRATION_FILE_RE.match(name)
        if not match:
            raise MigrationError(f"invalid migration filename '{name}'; expected NNN_name.sql")
        version = int(match.group(1))
        if version in seen_versions:
            raise MigrationError(
                f"duplicate migration version {version}: {seen_versions[version]} and {name}"
            )
        seen_versions[version] = name
        raw = path.read_bytes()
        try:
            sql = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MigrationError(f"migration '{name}' is not valid UTF-8") from exc
        checksum = hashlib.sha256(raw).hexdigest()
        found.append(
            Migration(
                version=version,
                name=match.group(2),
                filename=name,
                sql=sql,
                checksum=checksum,
            )
        )
    found.sort(key=lambda item: item.version)
    return found


def _split_sql_statements(sql: str) -> list[str]:
    """Split a migration script into complete SQL statements."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("--")):
            continue
        buffer.append(line)
        candidate = "\n".join(buffer)
        if sqlite3.complete_statement(candidate):
            statement = candidate.strip()
            if statement:
                statements.append(statement)
            buffer = []
    remainder = "\n".join(buffer).strip()
    if remainder and not all(
        line.strip() == "" or line.strip().startswith("--") for line in remainder.splitlines()
    ):
        raise MigrationError("migration has an incomplete SQL statement")
    return statements


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(_SCHEMA_MIGRATIONS_SQL)
    conn.commit()


def _next_backup_path(backup_dir: Path, db_path: Path, migration: Migration) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    stem = f"{db_path.stem}-before-{migration.version:03d}-{migration.name}-{stamp}"
    candidate = backup_dir / f"{stem}.sqlite3"
    counter = 1
    while candidate.exists():
        candidate = backup_dir / f"{stem}-{counter}.sqlite3"
        counter += 1
    return candidate


def create_backup(conn: sqlite3.Connection, backup_path: str | Path) -> Path:
    """Copy the live database to ``backup_path`` with the SQLite backup API.

    The backup is switched to rollback-journal (DELETE) mode so it is a single
    self-contained file with no lingering ``-wal``/``-shm`` sidecars.
    """
    destination = Path(backup_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(destination) + suffix)
        if candidate.exists():
            candidate.unlink()
    dest_conn = sqlite3.connect(str(destination))
    try:
        conn.backup(dest_conn)
        dest_conn.commit()
        try:
            dest_conn.execute("PRAGMA journal_mode=DELETE")
            dest_conn.commit()
        except sqlite3.Error:  # pragma: no cover - defensive
            pass
    finally:
        dest_conn.close()
    return destination


def verify_backup(
    backup_path: str | Path,
    *,
    expected_tables: set[str] | None = None,
) -> bool:
    """Verify a backup is a readable SQLite DB with a clean integrity check.

    When ``expected_tables`` is given, the backup's user tables must match it
    exactly (used right after taking a backup).
    """
    path = Path(backup_path)
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            return False
        tables = _table_names(conn)
        if expected_tables is not None and tables != expected_tables:
            return False
        # Confirm schema_migrations is queryable in the backup.
        conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return True


def _read_applied(conn: sqlite3.Connection) -> dict[int, MigrationRecord]:
    rows = conn.execute(
        "SELECT version, name, checksum, applied_at, backup_path, backup_verified "
        "FROM schema_migrations ORDER BY version"
    ).fetchall()
    return {
        int(row[0]): MigrationRecord(
            version=int(row[0]),
            name=str(row[1]),
            checksum=str(row[2]),
            applied_at=str(row[3]),
            backup_path=row[4],
            backup_verified=bool(row[5]),
        )
        for row in rows
    }


def applied_migrations(db_path: str | Path) -> list[MigrationRecord]:
    path = Path(db_path)
    if not path.exists():
        return []
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = _table_names(conn)
        if "schema_migrations" not in tables:
            return []
        return list(_read_applied(conn).values())
    finally:
        conn.close()


def apply_pending_migrations(
    conn: sqlite3.Connection,
    db_path: str | Path,
    *,
    migrations_dir: str | Path | None = None,
    backup_dir: str | Path | None = None,
    now: str | None = None,
) -> list[MigrationRecord]:
    """Apply pending migrations on an open connection, backing up before each."""
    path = Path(db_path)
    _ensure_migrations_table(conn)
    conn.commit()
    migrations = discover_migrations(migrations_dir)
    already = _read_applied(conn)

    for migration in migrations:
        existing = already.get(migration.version)
        if existing is not None:
            if existing.checksum != migration.checksum:
                raise MigrationError(
                    f"migration {migration.filename} was modified after it was applied "
                    f"(recorded checksum {existing.checksum}, found {migration.checksum})"
                )
            continue
        target_dir = Path(backup_dir) if backup_dir is not None else path.parent / "backups"
        before_tables = _table_names(conn)
        backup_path = _next_backup_path(target_dir, path, migration)
        try:
            create_backup(conn, backup_path)
        except sqlite3.Error as exc:
            raise MigrationError(
                f"could not back up database before {migration.filename}: {exc}"
            ) from exc
        if not verify_backup(backup_path, expected_tables=before_tables):
            raise MigrationError(
                f"backup verification failed before applying {migration.filename}: {backup_path}"
            )
        statements = _split_sql_statements(migration.sql)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for statement in statements:
                conn.execute(statement)
            applied_at = now if now is not None else utc_now()
            conn.execute(
                "INSERT INTO schema_migrations "
                "(version, name, checksum, applied_at, backup_path, backup_verified) "
                "VALUES (?, ?, ?, ?, ?, 1)",
                (
                    migration.version,
                    migration.name,
                    migration.checksum,
                    applied_at,
                    str(backup_path),
                ),
            )
            conn.execute("COMMIT")
        except Exception as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(f"failed applying migration {migration.filename}: {exc}") from exc
        already[migration.version] = MigrationRecord(
            version=migration.version,
            name=migration.name,
            checksum=migration.checksum,
            applied_at=applied_at,
            backup_path=str(backup_path),
            backup_verified=True,
        )
    return [
        record
        for version, record in sorted(already.items())
        if version in {m.version for m in migrations}
    ]


def apply_migrations(
    db_path: str | Path,
    *,
    migrations_dir: str | Path | None = None,
    backup_dir: str | Path | None = None,
    now: str | None = None,
) -> list[MigrationRecord]:
    """Open ``db_path`` (creating it) and apply all pending migrations.

    Returns all applied migration records in version order. Newly applied
    migrations are exactly those whose backup was taken during this call.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=10.0)
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        before = {record.version for record in applied_migrations(path)} if path.exists() else set()
        records = apply_pending_migrations(
            conn, path, migrations_dir=migrations_dir, backup_dir=backup_dir, now=now
        )
        return [record for record in records if record.version not in before]
    finally:
        conn.close()


def restore_backup(db_path: str | Path, backup_path: str | Path) -> None:
    """Restore ``db_path`` from a verified backup using the SQLite backup API."""
    if not verify_backup(backup_path):
        raise MigrationError(f"backup failed verification: {backup_path}")
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(f"file:{Path(backup_path)}?mode=ro", uri=True)
    dest = sqlite3.connect(str(target))
    try:
        source.backup(dest)
        dest.commit()
        result = dest.execute("PRAGMA integrity_check").fetchone()
        if not result or str(result[0]).lower() != "ok":
            raise MigrationError("restored database failed integrity_check")
    finally:
        source.close()
        dest.close()


def rollback_migration(
    db_path: str | Path, version: int, *, backup_path: str | Path | None = None
) -> MigrationRecord:
    """Restore the verified backup recorded immediately before ``version``.

    Returns the removed migration record. Raises ``MigrationError`` when no
    verified backup exists for that migration.
    """
    records = {record.version: record for record in applied_migrations(db_path)}
    record = records.get(version)
    resolved = (
        Path(backup_path)
        if backup_path is not None
        else (Path(record.backup_path) if record and record.backup_path else None)
    )
    if record is None or resolved is None:
        raise MigrationError(f"no recorded migration {version} with a backup")
    if not record.backup_verified:
        raise MigrationError(f"backup for migration {version} was not verified")
    restore_backup(db_path, resolved)
    return record


__all__ = [
    "DEFAULT_BACKUP_KEEP",
    "Migration",
    "MigrationError",
    "MigrationRecord",
    "applied_migrations",
    "apply_migrations",
    "apply_pending_migrations",
    "create_backup",
    "discover_migrations",
    "package_migrations_dir",
    "restore_backup",
    "rollback_migration",
    "verify_backup",
]
