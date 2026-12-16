"""Migration runner: fresh/idempotent migrate, verified backups, rollback."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from takefork.store import Store
from takefork.store import migrations as mig

EXPECTED_TABLES = {
    "schema_migrations",
    "projects",
    "plans",
    "runs",
    "observations",
    "attempts",
    "pairs",
    "review_documents",
    "edits",
    "exports",
    "cache_entries",
    "jobs",
    "job_events",
}


def table_names(db: Path) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {row[0] for row in rows}
    finally:
        conn.close()


def test_fresh_migrate_creates_schema_backup_and_pragmas(tmp_path: Path) -> None:
    db = tmp_path / "takefork.sqlite3"
    store = Store(db)
    applied = store.applied_migrations()
    assert len(applied) == 1
    record = applied[0]
    assert (record.version, record.name) == (1, "initial")
    assert len(record.checksum) == 64
    assert record.backup_verified is True
    assert record.backup_path is not None
    backup = Path(record.backup_path)
    assert backup.is_file() and backup.parent == tmp_path / "backups"
    assert store.verify_backup(backup) is True
    assert table_names(db) == EXPECTED_TABLES

    with store.connection() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"
            ).fetchall()
        }
    assert "idx_observations_run_pts_question" in indexes
    assert "idx_runs_project_created" in indexes
    assert "idx_edits_project_revision" in indexes

    status = store.migration_status()
    assert status["pending"] == []
    assert len(status["applied"]) == 1


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "takefork.sqlite3"
    store = Store(db)
    backups_before = sorted((tmp_path / "backups").iterdir())
    applied_before = store.applied_migrations()
    assert store.migrate() == []
    assert store.applied_migrations() == applied_before
    assert sorted((tmp_path / "backups").iterdir()) == backups_before
    # Auto-migrating a reopened store also does nothing.
    Store(db)
    assert len(store.applied_migrations()) == 1
    assert sorted((tmp_path / "backups").iterdir()) == backups_before


def test_manual_backup_restore_roundtrip(tmp_path: Path) -> None:
    db = tmp_path / "takefork.sqlite3"
    store = Store(db)
    store.create_project(id="p1", title="One")
    store.create_project(id="p2", title="Two")
    backup = store.backup(tmp_path / "manual-backup.sqlite3")
    assert backup == tmp_path / "manual-backup.sqlite3"
    assert store.verify_backup(backup)
    assert store.delete_project("p1") is True
    assert store.get_project("p1", missing_ok=True) is None
    store.restore_backup(backup)
    assert store.get_project("p1").title == "One"
    assert store.get_project("p2").title == "Two"


def test_backup_with_auto_path_uses_backup_dir(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite3")
    path = store.backup()
    assert path.parent == tmp_path / "backups"
    assert store.verify_backup(path)


def test_corrupt_or_missing_backup_fails_verification(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite3")
    junk = tmp_path / "junk.sqlite3"
    junk.write_bytes(b"not a database")
    assert store.verify_backup(junk) is False
    assert store.verify_backup(tmp_path / "missing.sqlite3") is False
    with pytest.raises(mig.MigrationError):
        store.restore_backup(junk)


def test_rollback_restores_pre_migration_backup_and_can_reapply(tmp_path: Path) -> None:
    db = tmp_path / "takefork.sqlite3"
    first = mig.apply_migrations(db)
    assert len(first) == 1
    record = first[0]
    assert record.backup_verified and record.backup_path
    removed = mig.rollback_migration(db, 1)
    assert removed.version == 1
    # Restored database is the pre-migration backup (only schema_migrations exists).
    assert table_names(db) == {"schema_migrations"}
    assert mig.applied_migrations(db) == []
    again = mig.apply_migrations(db)
    assert len(again) == 1 and again[0].version == 1
    assert table_names(db) == EXPECTED_TABLES


def test_backup_path_recorded_in_schema_migrations(tmp_path: Path) -> None:
    db = tmp_path / "takefork.sqlite3"
    mig.apply_migrations(db)
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT version, name, backup_path, backup_verified FROM schema_migrations"
        ).fetchone()
    finally:
        conn.close()
    assert row[0] == 1 and row[1] == "initial"
    assert row[2] and Path(row[2]).is_file()
    assert row[3] == 1


def test_modified_applied_migration_is_rejected(tmp_path: Path) -> None:
    db = tmp_path / "takefork.sqlite3"
    original_dir = mig.package_migrations_dir()
    copied = tmp_path / "migrations"
    shutil.copytree(original_dir, copied)
    mig.apply_migrations(db, migrations_dir=copied)
    # Any byte change invalidates the recorded checksum.
    target = copied / "001_initial.sql"
    target.write_text(target.read_text(encoding="utf-8") + "\n-- edited\n", encoding="utf-8")
    with pytest.raises(mig.MigrationError) as info:
        mig.apply_migrations(db, migrations_dir=copied)
    assert "modified" in str(info.value)


def test_discover_migrations_validation(tmp_path: Path) -> None:
    bad = tmp_path / "bad-migrations"
    bad.mkdir()
    (bad / "abc_initial.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(mig.MigrationError):
        mig.discover_migrations(bad)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert mig.discover_migrations(empty) == []
    with pytest.raises(mig.MigrationError):
        mig.discover_migrations(tmp_path / "does-not-exist")


def test_failed_migration_rolls_back_and_records_nothing(tmp_path: Path) -> None:
    db = tmp_path / "takefork.sqlite3"
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    (migrations_dir / "001_bad.sql").write_text(
        "CREATE TABLE broken (id TEXT PRIMARY KEY);\nCREATE TABLE broken (id TEXT);\n",
        encoding="utf-8",
    )
    with pytest.raises(mig.MigrationError):
        mig.apply_migrations(db, migrations_dir=migrations_dir)
    assert mig.applied_migrations(db) == []
    # DDL in the failed transaction was rolled back too.
    assert table_names(db) == {"schema_migrations"}
    # Backup was still taken and is verified/recorded on disk.
    backups = list((tmp_path / "backups").iterdir())
    assert len(backups) == 1
    assert mig.verify_backup(backups[0])
