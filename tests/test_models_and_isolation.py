"""Tests for multi-tenant StudioFlow models, dynamic labels, and tenant isolation."""

from datetime import date

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.billing import calculate_enrollment_billing
from app.database import Base, normalize_database_url
from app.labels import get_labels
from app.models import (
    Attendance,
    Batch,
    Enrollment,
    Location,
    ParentAccess,
    Payment,
    Student,
    Studio,
    UpdatesContact,
)
from app.scheduling import validate_teacher_batch_no_overlap
from app.security import generate_magic_token, hash_pin, verify_pin


@pytest.fixture()
def db() -> Session:
    """Create an isolated in-memory SQLite database with foreign keys enabled."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_studio(db: Session, slug: str, **overrides) -> Studio:
    defaults = {
        "slug": slug,
        "studio_name": f"Studio {slug}",
        "business_category": "art_classes",
        "tagline": "Creative learning",
        "owner_phone": "9876543210",
        "pin_hash": hash_pin("1234"),
        "audience_mode": "kids_parents",
        "currency_symbol": "₹",
        "accent_color": "#b47b16",
        "default_billing_mode": "session_cycle",
        "default_sessions_per_cycle": 8,
        "default_cycle_fee": 2000,
    }
    defaults.update(overrides)
    studio = Studio(**defaults)
    db.add(studio)
    db.commit()
    db.refresh(studio)
    return studio


def test_normalize_database_url_defaults_to_studioflow_db():
    assert normalize_database_url("") == "sqlite:///./studioflow.db"
    assert (
        normalize_database_url("postgres://user:pass@host/db")
        == "postgresql+psycopg://user:pass@host/db"
    )
    assert (
        normalize_database_url("postgresql://user:pass@host/db")
        == "postgresql+psycopg://user:pass@host/db"
    )
    assert (
        normalize_database_url(
            "postgres://user:pass@ep-cool.us-east-2.aws.neon.tech/neondb?sslmode=require"
        )
        == "postgresql+psycopg://user:pass@ep-cool.us-east-2.aws.neon.tech/neondb?sslmode=require"
    )


def test_vercel_entrypoint_imports_app():
    from api.index import app as vercel_app
    from app.main import app as main_app

    assert vercel_app is main_app


def test_studio_creation_defaults_and_unique_slug(db: Session):
    studio = _create_studio(
        db,
        slug="studio-one",
        studio_name="Studio One",
        upi_id="studio@okaxis",
        upi_payee_name="Studio One",
        payment_note="Class Fees",
        enable_upi_qr=True,
    )

    assert studio.id is not None
    assert studio.slug == "studio-one"
    assert studio.audience_mode == "kids_parents"
    assert studio.currency_symbol == "₹"
    assert studio.enable_multi_location is True
    assert studio.enable_enquiries is True
    assert studio.enable_portal is True
    assert studio.enable_upi_qr is True
    assert studio.enable_updates_list is True
    assert verify_pin("1234", studio.pin_hash)

    with pytest.raises(IntegrityError):
        _create_studio(db, slug="studio-one")
    db.rollback()


def test_get_labels_for_audience_modes(db: Session):
    kids_studio = _create_studio(db, slug="kids-art", audience_mode="kids_parents")
    adult_studio = _create_studio(db, slug="adult-yoga", audience_mode="adult_members")

    kids_labels = get_labels(kids_studio)
    assert kids_labels["student"] == "Student"
    assert kids_labels["students"] == "Students"
    assert kids_labels["parent"] == "Parent"
    assert kids_labels["parents"] == "Parents"
    assert kids_labels["portal_title"] == "Parent Portal"

    adult_labels = get_labels(adult_studio)
    assert adult_labels["student"] == "Member"
    assert adult_labels["students"] == "Members"
    assert adult_labels["parent"] == "Client"
    assert adult_labels["parents"] == "Clients"
    assert adult_labels["portal_title"] == "Member Portal"

    default_labels = get_labels(None)
    assert default_labels["student"] == "Student"
    assert default_labels["parent"] == "Parent"


def test_per_studio_uniqueness_constraints(db: Session):
    studio_a = _create_studio(db, slug="studio-a")
    studio_b = _create_studio(db, slug="studio-b")

    # Same parent_phone allowed in different studios
    pa_a = ParentAccess(
        studio_id=studio_a.id,
        parent_phone="9999911111",
        parent_name="Asha",
        code_hash=hash_pin("1111"),
        magic_token=generate_magic_token(),
    )
    pa_b = ParentAccess(
        studio_id=studio_b.id,
        parent_phone="9999911111",
        parent_name="Asha",
        code_hash=hash_pin("2222"),
        magic_token=generate_magic_token(),
    )
    db.add_all([pa_a, pa_b])
    db.commit()

    # Duplicate parent_phone in the same studio must fail
    db.add(
        ParentAccess(
            studio_id=studio_a.id,
            parent_phone="9999911111",
            parent_name="Asha Duplicate",
            code_hash=hash_pin("3333"),
            magic_token=generate_magic_token(),
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    # Same UpdatesContact phone allowed across studios, blocked within same studio
    db.add_all(
        [
            UpdatesContact(studio_id=studio_a.id, name="Riya", phone="8888822222"),
            UpdatesContact(studio_id=studio_b.id, name="Riya", phone="8888822222"),
        ]
    )
    db.commit()

    db.add(UpdatesContact(studio_id=studio_a.id, name="Riya 2", phone="8888822222"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    # Same Location name allowed across studios, blocked within same studio
    db.add_all(
        [
            Location(studio_id=studio_a.id, name="Main Hall"),
            Location(studio_id=studio_b.id, name="Main Hall"),
        ]
    )
    db.commit()

    db.add(Location(studio_id=studio_a.id, name="Main Hall"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_strict_tenant_isolation_and_cascade_delete(db: Session):
    studio_a = _create_studio(db, slug="alpha-art")
    studio_b = _create_studio(db, slug="beta-yoga", audience_mode="adult_members")

    # Populate Studio A
    loc_a = Location(studio_id=studio_a.id, name="Indiranagar")
    db.add(loc_a)
    db.flush()

    batch_a = Batch(
        studio_id=studio_a.id,
        location_id=loc_a.id,
        name="Evening Sketching",
        days_of_week="Mon,Wed",
        start_time="17:00",
        end_time="18:00",
    )
    student_a = Student(
        studio_id=studio_a.id,
        name="Aarav",
        parent_name="Meera",
        parent_phone="9876500001",
    )
    db.add_all([batch_a, student_a])
    db.flush()

    enroll_a = Enrollment(
        studio_id=studio_a.id,
        student_id=student_a.id,
        batch_id=batch_a.id,
    )
    db.add(enroll_a)
    db.flush()

    att_a = Attendance(
        studio_id=studio_a.id,
        enrollment_id=enroll_a.id,
        student_id=student_a.id,
        batch_id=batch_a.id,
        session_date=date(2026, 12, 20),
        status="present",
    )
    pay_a = Payment(
        studio_id=studio_a.id,
        enrollment_id=enroll_a.id,
        student_id=student_a.id,
        amount=2000,
        sessions_covered=8,
        status="confirmed",
    )
    pa_a = ParentAccess(
        studio_id=studio_a.id,
        parent_phone="9876500001",
        parent_name="Meera",
        code_hash=hash_pin("4321"),
        magic_token=generate_magic_token(),
    )
    upd_a = UpdatesContact(
        studio_id=studio_a.id,
        name="Meera",
        phone="9876500001",
    )
    db.add_all([att_a, pay_a, pa_a, upd_a])

    # Populate Studio B
    loc_b = Location(studio_id=studio_b.id, name="Koramangala")
    db.add(loc_b)
    db.flush()

    batch_b = Batch(
        studio_id=studio_b.id,
        location_id=loc_b.id,
        name="Morning Flow",
        days_of_week="Mon,Wed",
        start_time="17:00",
        end_time="18:00",
    )
    student_b = Student(
        studio_id=studio_b.id,
        name="Vikram",
        parent_name="Vikram",
        parent_phone="9876500002",
    )
    db.add_all([batch_b, student_b])
    db.flush()

    enroll_b = Enrollment(
        studio_id=studio_b.id,
        student_id=student_b.id,
        batch_id=batch_b.id,
    )
    db.add(enroll_b)
    db.flush()

    att_b = Attendance(
        studio_id=studio_b.id,
        enrollment_id=enroll_b.id,
        student_id=student_b.id,
        batch_id=batch_b.id,
        session_date=date(2026, 12, 20),
        status="present",
    )
    pay_b = Payment(
        studio_id=studio_b.id,
        enrollment_id=enroll_b.id,
        student_id=student_b.id,
        amount=3000,
        sessions_covered=8,
        status="confirmed",
    )
    pa_b = ParentAccess(
        studio_id=studio_b.id,
        parent_phone="9876500002",
        parent_name="Vikram",
        code_hash=hash_pin("5678"),
        magic_token=generate_magic_token(),
    )
    upd_b = UpdatesContact(
        studio_id=studio_b.id,
        name="Vikram",
        phone="9876500002",
    )
    db.add_all([att_b, pay_b, pa_b, upd_b])
    db.commit()

    # Verify tenant-scoped queries never leak across studios
    for model in (
        Location,
        Batch,
        Student,
        Enrollment,
        Attendance,
        Payment,
        ParentAccess,
        UpdatesContact,
    ):
        a_rows = db.scalars(select(model).where(model.studio_id == studio_a.id)).all()
        b_rows = db.scalars(select(model).where(model.studio_id == studio_b.id)).all()
        assert len(a_rows) == 1
        assert len(b_rows) == 1
        assert a_rows[0].id != b_rows[0].id

    # Scheduling helper works per-studio without cross-tenant conflict
    validate_teacher_batch_no_overlap(
        candidate_days="Mon,Wed",
        candidate_start="17:00",
        candidate_end="18:00",
        existing_batches=[batch_b],
        exclude_batch_id=batch_b.id,
    )

    # Billing helper works with Studio as settings
    summary = calculate_enrollment_billing(
        enrollment=enroll_a,
        present_count=9,
        payments=[pay_a],
        settings=studio_a,
    )
    assert summary.total_attended == 9
    assert summary.settled_sessions == 8
    assert summary.unpaid_sessions == 1
    assert summary.cycles_due == 0

    # Deleting Studio A cascades its rows without affecting Studio B
    db.delete(studio_a)
    db.commit()

    for model in (
        Location,
        Batch,
        Student,
        Enrollment,
        Attendance,
        Payment,
        ParentAccess,
        UpdatesContact,
    ):
        assert db.scalars(select(model).where(model.studio_id == studio_a.id)).all() == []
        assert len(db.scalars(select(model).where(model.studio_id == studio_b.id)).all()) == 1
