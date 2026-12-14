"""App-owned database wiring: one SQLite file under /data and its local migration list."""

from __future__ import annotations

from pathlib import Path

from anotherme_app_sdk import AppDatabase, Migration

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def load_migrations(directory: Path | None = None) -> list[Migration]:
    """Read ``NNNN_name.sql`` files in version order; the file stem is the version."""
    source = directory if directory is not None else MIGRATIONS_DIR
    return [
        Migration(version=path.stem, sql=path.read_text(encoding="utf-8"))
        for path in sorted(source.glob("*.sql"))
    ]


def open_database(data_dir: Path) -> AppDatabase:
    return AppDatabase(Path(data_dir) / "calendar.db")
