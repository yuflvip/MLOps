import unittest
from pathlib import Path

from sqlalchemy import create_engine, inspect

from app.infrastructure.db import Base
from app.infrastructure.db.migrations import initialize_database

CONFIG = Path(__file__).resolve().parents[1] / "config" / "app.yaml"


class DatabaseMigrationTests(unittest.TestCase):
    def test_fresh_database_and_repeated_startup(self):
        engine = create_engine("sqlite:///:memory:")
        initialize_database(engine, CONFIG)
        initialize_database(engine, CONFIG)
        with engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("select version_num from alembic_version").scalar(), "f24d6980ab17")
        self.assertIn("packaging_json", {c["name"] for c in inspect(engine).get_columns("projects")})

    def test_upgrade_preserves_existing_records(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE projects DROP COLUMN packaging_json")
            connection.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
            connection.exec_driver_sql("INSERT INTO alembic_version VALUES ('f4d2c8a17b63')")
            connection.exec_driver_sql("INSERT INTO projects (project, name, dataset_ids_json, created_at, updated_at) VALUES ('existing', 'existing', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)")
        initialize_database(engine, CONFIG)
        initialize_database(engine, CONFIG)
        with engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("SELECT project FROM projects").scalar(), "existing")
            self.assertEqual(connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar(), "f24d6980ab17")


if __name__ == "__main__":
    unittest.main()


def test_migrate_legacy_calibration_paths():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO alembic_version VALUES ('f02b4367cd85')")
        connection.exec_driver_sql("INSERT INTO quantization_datasets (name, storage_path, image_count, size_bytes, created_at, updated_at) VALUES ('sample', '/old/project/backend/data/quantization-datasets/sample', 1, 10, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)")
    initialize_database(engine, CONFIG)
    initialize_database(engine, CONFIG)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT storage_path FROM quantization_datasets").scalar() == "sample"


def test_upgrade_previous_head_creates_corenoc_tables_and_preserves_existing_rows():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        for table in ("corenoc_attempts", "corenoc_releases", "corenoc_previews"):
            connection.exec_driver_sql("DROP TABLE " + table)
        connection.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO alembic_version VALUES ('f13c5478de96')")
        connection.exec_driver_sql("INSERT INTO projects (project, name, dataset_ids_json, created_at, updated_at) VALUES ('existing', 'existing', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)")
    initialize_database(engine, CONFIG)
    initialize_database(engine, CONFIG)
    inspector = inspect(engine)
    for name in ("corenoc_previews", "corenoc_releases", "corenoc_attempts"):
        assert set(Base.metadata.tables[name].columns.keys()) == {c["name"] for c in inspector.get_columns(name)}
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT project FROM projects").scalar() == "existing"
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == "f24d6980ab17"
