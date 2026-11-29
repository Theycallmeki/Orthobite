from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, Integer, inspect
from sqlalchemy.engine import Connection, Engine


RECORD_TABLES = {"treatment_records": "date", "payments": "payment_date"}


def _legacy_tables(connection: Connection) -> list[str]:
    inspector = inspect(connection)
    return [
        table for table in RECORD_TABLES
        if any(column["name"] == "patient_id" for column in inspector.get_columns(table))
    ]


def migrate_record_profiles(engine: Engine) -> None:
    """Move ledger ownership from portal users to clinical profiles."""
    with engine.connect() as connection:
        if not _legacy_tables(connection):
            return
        sqlite = connection.dialect.name == "sqlite"
        foreign_keys = sqlite and connection.exec_driver_sql("PRAGMA foreign_keys").scalar()
        if foreign_keys:
            connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
        try:
            if sqlite:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                connection.exec_driver_sql("LOCK TABLE treatment_records, payments IN ACCESS EXCLUSIVE MODE")
            legacy_tables = _legacy_tables(connection)
            if legacy_tables:
                _migrate_tables(connection, legacy_tables)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            if foreign_keys:
                connection.exec_driver_sql("PRAGMA foreign_keys = ON")


def _migrate_tables(connection: Connection, tables: list[str]) -> None:
    # These table names come from RECORD_TABLES. The SELECT also covers payments without a treatment.
    owners = " UNION ".join(f"SELECT patient_id FROM {table}" for table in tables)
    connection.exec_driver_sql(f"""
        INSERT INTO patients (user_id, full_name, phone, treatment_stage, bite_type)
        SELECT id, NULLIF(TRIM(full_name), ''), phone, 'CONSULTATION', 'NORMAL'
        FROM users WHERE id IN ({owners})
        ON CONFLICT (user_id) DO NOTHING
    """)
    operations = Operations(MigrationContext.configure(connection))
    for table in tables:
        operations.add_column(table, Column("patient_profile_id", Integer))
        connection.exec_driver_sql(f"""
            UPDATE {table} SET patient_profile_id = (
                SELECT id FROM patients WHERE user_id = {table}.patient_id
            )
        """)
        old_indexes = [index["name"] for index in inspect(connection).get_indexes(table)
                       if "patient_id" in index["column_names"]]
        with operations.batch_alter_table(table) as batch:
            for index in old_indexes:
                batch.drop_index(index)
            batch.alter_column("patient_profile_id", existing_type=Integer(), nullable=False)
            batch.create_foreign_key(f"fk_{table}_patient_profile", "patients", ["patient_profile_id"], ["id"], ondelete="RESTRICT")
            batch.drop_column("patient_id")
            batch.create_index(f"ix_{table}_profile_date", ["patient_profile_id", RECORD_TABLES[table]])
