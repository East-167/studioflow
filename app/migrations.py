"""Idempotent startup schema migrations for SQLite and PostgreSQL."""

from sqlalchemy import Engine, inspect, text

from app.database import Base

# (table_name, column_name, sql_column_definition)
_COLUMN_MIGRATIONS: list[tuple[str, str, str]] = [
    ("studios", "logo_data_url", "TEXT"),
    ("studios", "default_pack_expiry_days", "INTEGER"),
    ("studios", "show_public_page", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "enable_multi_location", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "enable_enquiries", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "enable_trials", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "enable_portal", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "enable_upi_qr", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("studios", "enable_updates_list", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "enable_whatsapp_nudges", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "enable_addon_charges", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("studios", "plan_tier", "VARCHAR(20) NOT NULL DEFAULT 'free'"),
    ("studios", "max_students", "INTEGER DEFAULT 15"),
    ("studios", "last_active_at", "TIMESTAMP"),
    ("studios", "admin_notes", "TEXT NOT NULL DEFAULT ''"),
    ("studios", "pro_claim_status", "VARCHAR(20) NOT NULL DEFAULT ''"),
    ("studios", "pro_claim_utr", "VARCHAR(120) NOT NULL DEFAULT ''"),
    ("studios", "pro_claimed_at", "TIMESTAMP"),
    ("batches", "billing_mode", "VARCHAR(30)"),
    ("batches", "pack_expiry_days", "INTEGER"),
    ("enrollments", "billing_mode", "VARCHAR(30)"),
    ("enrollments", "pack_expiry_days", "INTEGER"),
    ("enrollments", "pack_purchased_on", "DATE"),
]


def run_startup_migrations(target_engine: Engine) -> list[str]:
    """Create missing tables and safely ADD COLUMN for any new fields on existing tables."""
    Base.metadata.create_all(bind=target_engine)

    inspector = inspect(target_engine)
    existing_tables = set(inspector.get_table_names())
    applied: list[str] = []

    with target_engine.begin() as conn:
        columns_by_table: dict[str, set[str]] = {}
        for table_name, col_name, col_ddl in _COLUMN_MIGRATIONS:
            if table_name not in existing_tables:
                continue
            if table_name not in columns_by_table:
                columns_by_table[table_name] = {
                    col["name"] for col in inspector.get_columns(table_name)
                }
            if col_name not in columns_by_table[table_name]:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"))
                columns_by_table[table_name].add(col_name)
                applied.append(f"{table_name}.{col_name}")

    return applied
