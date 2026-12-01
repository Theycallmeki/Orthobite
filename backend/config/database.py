from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from config.settings import settings


db_url = settings.DATABASE_URL
if db_url.startswith(("postgres://", "postgresql://")):
    db_url = "postgresql+psycopg://" + db_url.split("://", 1)[1]


connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}

engine = create_engine(
    db_url,
    connect_args=connect_args,
    echo=False,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def _has_patient_name_column(connection: Connection) -> bool:
    return any(column["name"] == "full_name" for column in inspect(connection).get_columns("patients"))


def migrate_patient_profile_names(database_engine: Engine) -> None:
    """Upgrade patient profiles created before names were stored on the profile."""
    with database_engine.begin() as connection:
        if _has_patient_name_column(connection):
            return

        if connection.dialect.name == "sqlite":
            # Recheck under SQLite's write lock in case another worker migrated first.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            if _has_patient_name_column(connection):
                return
            connection.exec_driver_sql("ALTER TABLE patients ADD COLUMN full_name VARCHAR(255)")
        else:
            connection.exec_driver_sql("ALTER TABLE patients ADD COLUMN IF NOT EXISTS full_name VARCHAR(255)")

        connection.exec_driver_sql("""
            UPDATE patients
            SET full_name = (
                SELECT NULLIF(TRIM(users.full_name), '') FROM users WHERE users.id = patients.user_id
            )
            WHERE full_name IS NULL AND user_id IS NOT NULL
        """)


def migrate_reschedule_notice_type(database_engine: Engine) -> None:
    if database_engine.dialect.name == "postgresql":
        with database_engine.begin() as connection:
            has_value = connection.exec_driver_sql("""
                SELECT 1 FROM pg_catalog.pg_enum
                WHERE enumtypid = 'notificationtype'::regtype AND enumlabel = 'RESCHEDULE_NOTICE'
            """).scalar()
            if not has_value:
                connection.exec_driver_sql("ALTER TYPE notificationtype ADD VALUE IF NOT EXISTS 'RESCHEDULE_NOTICE'")


def get_db():
    """FastAPI dependency — yields a DB session and closes it after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
