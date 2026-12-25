"""Tests for idempotent startup migrations on legacy SQLite databases."""

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from app.migrations import run_startup_migrations
from app.models import AddonCharge, Batch, Enquiry, Enrollment, Studio


def test_startup_migrations_upgrade_legacy_stage3_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})

    # Simulate an existing Stage 3 database missing Stage 4 columns & tables
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE studios (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug VARCHAR(80) NOT NULL UNIQUE,
                    studio_name VARCHAR(120) NOT NULL,
                    business_category VARCHAR(80) NOT NULL DEFAULT 'art_classes',
                    tagline VARCHAR(200) NOT NULL DEFAULT '',
                    owner_phone VARCHAR(20) NOT NULL,
                    pin_hash VARCHAR(255) NOT NULL,
                    audience_mode VARCHAR(30) NOT NULL DEFAULT 'kids_parents',
                    currency_symbol VARCHAR(10) NOT NULL DEFAULT '₹',
                    accent_color VARCHAR(20) NOT NULL DEFAULT '#b47b16',
                    default_billing_mode VARCHAR(30) NOT NULL DEFAULT 'session_cycle',
                    default_sessions_per_cycle INTEGER NOT NULL DEFAULT 8,
                    default_cycle_fee INTEGER NOT NULL DEFAULT 2000,
                    upi_id VARCHAR(120),
                    upi_payee_name VARCHAR(120),
                    payment_note VARCHAR(120) NOT NULL DEFAULT 'Class Fees',
                    enable_multi_location BOOLEAN NOT NULL DEFAULT 1,
                    enable_enquiries BOOLEAN NOT NULL DEFAULT 1,
                    enable_portal BOOLEAN NOT NULL DEFAULT 1,
                    enable_upi_qr BOOLEAN NOT NULL DEFAULT 0,
                    enable_updates_list BOOLEAN NOT NULL DEFAULT 1,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO studios (slug, studio_name, owner_phone, pin_hash)
                VALUES ('legacy-studio', 'Legacy Studio', '9876543210', 'scrypt$00$00')
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE batches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    studio_id INTEGER NOT NULL,
                    location_id INTEGER,
                    name VARCHAR(120) NOT NULL,
                    days_of_week VARCHAR(40) NOT NULL DEFAULT '',
                    start_time VARCHAR(10) NOT NULL DEFAULT '',
                    end_time VARCHAR(10) NOT NULL DEFAULT '',
                    sessions_per_cycle INTEGER,
                    cycle_fee INTEGER,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE enrollments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    studio_id INTEGER NOT NULL,
                    student_id INTEGER NOT NULL,
                    batch_id INTEGER NOT NULL,
                    sessions_per_cycle INTEGER,
                    cycle_fee INTEGER,
                    initial_sessions INTEGER NOT NULL DEFAULT 0,
                    status VARCHAR(20) NOT NULL DEFAULT 'active',
                    joined_on DATE,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )

    applied = run_startup_migrations(engine)
    assert "studios.logo_data_url" in applied
    assert "studios.show_public_page" in applied
    assert "studios.enable_trials" in applied
    assert "studios.enable_whatsapp_nudges" in applied
    assert "studios.enable_addon_charges" in applied
    assert "studios.plan_tier" in applied
    assert "studios.max_students" in applied
    assert "studios.last_active_at" in applied
    assert "studios.admin_notes" in applied
    assert "studios.pro_claim_status" in applied
    assert "studios.pro_claim_utr" in applied
    assert "studios.pro_claimed_at" in applied
    assert "batches.billing_mode" in applied
    assert "enrollments.pack_purchased_on" in applied

    # Second run must be a no-op
    assert run_startup_migrations(engine) == []

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "enquiries" in tables
    assert "addon_charges" in tables

    # ORM queries on migrated rows succeed with expected defaults
    with Session(engine) as db:
        studio = db.scalars(select(Studio).where(Studio.slug == "legacy-studio")).first()
        assert studio is not None
        assert studio.show_public_page is True
        assert studio.enable_trials is True
        assert studio.enable_whatsapp_nudges is True
        assert studio.enable_addon_charges is True
        assert studio.default_pack_expiry_days is None
        assert db.scalars(select(Batch)).all() == []
        assert db.scalars(select(Enrollment)).all() == []
        assert db.scalars(select(Enquiry)).all() == []
        assert db.scalars(select(AddonCharge)).all() == []

    engine.dispose()
