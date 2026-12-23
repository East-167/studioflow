"""Tests for Stage 4: feature toggle gating, /s/<slug> enquiries, billing modes, nudges, and addons."""

from datetime import date, timedelta
import re

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.billing import calculate_enrollment_billing
from app.database import Base, get_db
from app.main import app, login_rate_limiter
from app.models import AddonCharge, Batch, Enquiry, Enrollment, ParentAccess, Payment, Student, Studio


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, "CSRF token not found in HTML"
    return match.group(1)


@pytest.fixture()
def client_and_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def _override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    login_rate_limiter.clear_all()

    with TestClient(app) as client:
        yield client, TestingSession

    app.dependency_overrides.clear()
    engine.dispose()


def _signup_studio(client: TestClient, name: str = "Kala Studio", **extra) -> str:
    csrf = _extract_csrf(client.get("/signup").text)
    data = {
        "csrf_token": csrf,
        "studio_name": name,
        "owner_phone": "9876543210",
        "pin": "1234",
        "default_billing_mode": "session_cycle",
        "default_sessions_per_cycle": "8",
        "default_cycle_fee": "2000",
        "default_pack_expiry_days": "",
        "show_public_page": "on",
        "enable_enquiries": "on",
        "enable_trials": "on",
        "enable_portal": "on",
        "enable_whatsapp_nudges": "on",
        "enable_addon_charges": "on",
    }
    data.update(extra)
    res = client.post("/signup", data=data, follow_redirects=False)
    assert res.status_code == 303
    return csrf


def test_session_pack_and_monthly_billing_modes(client_and_session):
    _, TestingSession = client_and_session
    with TestingSession() as db:
        studio = Studio(
            slug="pack-studio",
            studio_name="Pack Studio",
            owner_phone="9876543210",
            pin_hash="scrypt$00$00",
            default_billing_mode="session_pack",
            default_sessions_per_cycle=10,
            default_cycle_fee=4000,
            default_pack_expiry_days=None,
        )
        db.add(studio)
        db.flush()

        batch = Batch(studio_id=studio.id, name="Pack Batch", days_of_week="Mon", start_time="10:00", end_time="11:00")
        student = Student(studio_id=studio.id, name="Ananya", parent_phone="9999988888")
        db.add_all([batch, student])
        db.flush()

        purchased = date(2026, 12, 1)
        enrollment = Enrollment(
            studio_id=studio.id,
            student_id=student.id,
            batch_id=batch.id,
            joined_on=purchased,
            pack_purchased_on=purchased,
        )
        db.add(enrollment)
        db.flush()

        # Paid 10-session pack
        pay = Payment(
            studio_id=studio.id,
            enrollment_id=enrollment.id,
            student_id=student.id,
            amount=4000,
            sessions_covered=10,
            status="confirmed",
        )
        addon = AddonCharge(
            studio_id=studio.id,
            enrollment_id=enrollment.id,
            student_id=student.id,
            title="Art Kit",
            amount=500,
            status="pending",
        )
        db.add_all([pay, addon])
        db.commit()

        # Without expiry: 3 sessions attended -> 7 sessions left, no expiry
        no_exp_summary = calculate_enrollment_billing(
            enrollment,
            present_count=3,
            payments=[pay],
            settings=studio,
            addon_charges=[addon],
            as_of_date=purchased + timedelta(days=120),
        )
        assert no_exp_summary.billing_mode == "session_pack"
        assert no_exp_summary.pack_sessions_remaining == 7
        assert no_exp_summary.pack_days_remaining is None
        assert no_exp_summary.pack_expired is False
        assert no_exp_summary.pending_amount == 0
        assert no_exp_summary.addon_pending_amount == 500
        assert no_exp_summary.total_due_with_addons == 500

        # With optional 30-day expiry: day 10 -> 20 days left; day 35 -> expired
        enrollment.pack_expiry_days = 30
        summary = calculate_enrollment_billing(
            enrollment,
            present_count=3,
            payments=[pay],
            settings=studio,
            addon_charges=[addon],
            as_of_date=purchased + timedelta(days=10),
        )
        assert summary.pack_sessions_remaining == 7
        assert summary.pack_days_remaining == 20
        assert summary.pack_expired is False

        # Expired pack (day 35)
        expired_summary = calculate_enrollment_billing(
            enrollment,
            present_count=3,
            payments=[pay],
            settings=studio,
            as_of_date=purchased + timedelta(days=35),
        )
        assert expired_summary.pack_expired is True
        assert expired_summary.pack_sessions_remaining == 0
        assert expired_summary.pending_amount == 4000

        # Monthly mode: 0 attended -> not due yet before first class
        enrollment.billing_mode = "monthly"
        monthly_zero = calculate_enrollment_billing(
            enrollment,
            present_count=0,
            payments=[],
            settings=studio,
            as_of_date=date(2027, 1, 15),
        )
        assert monthly_zero.billing_mode == "monthly"
        assert monthly_zero.cycles_due == 0
        assert monthly_zero.pending_amount == 0

        # Monthly mode: attended >= 1, 2 months elapsed, 1 confirmed payment -> 1 month due
        monthly_pay = Payment(
            studio_id=studio.id,
            enrollment_id=enrollment.id,
            student_id=student.id,
            amount=4000,
            sessions_covered=1,
            status="confirmed",
        )
        monthly_summary = calculate_enrollment_billing(
            enrollment,
            present_count=5,
            payments=[monthly_pay],
            settings=studio,
            as_of_date=date(2027, 1, 15),
        )
        assert monthly_summary.billing_mode == "monthly"
        assert monthly_summary.cycles_due == 1
        assert monthly_summary.pending_amount == 4000


def test_monthly_ui_no_red_dots_and_first_month_paid_toggle(client_and_session):
    client, TestingSession = client_and_session
    _signup_studio(
        client,
        name="Monthly Studio",
        default_billing_mode="monthly",
        default_cycle_fee="1500",
    )

    dir_csrf = _extract_csrf(client.get("/admin/directory").text)
    client.post(
        "/admin/batches",
        data={
            "csrf_token": dir_csrf,
            "name": "Monthly Yoga",
            "days_of_week": "Mon,Wed",
            "start_time": "07:00",
            "end_time": "08:00",
        },
    )
    with TestingSession() as db:
        batch_id = db.scalars(select(Batch)).first().id

    # Add Student 1 (not pre-paid) and Student 2 (first_month_paid=on)
    client.post(
        "/admin/students",
        data={
            "csrf_token": dir_csrf,
            "name": "Sana",
            "parent_phone": "9844455566",
            "batch_id": str(batch_id),
        },
    )
    client.post(
        "/admin/students",
        data={
            "csrf_token": dir_csrf,
            "name": "Arjun",
            "parent_phone": "9844455577",
            "batch_id": str(batch_id),
            "first_month_paid": "on",
        },
    )

    # Before first class: neither shows red cycle dots, both show Monthly: Paid
    teacher_res = client.get("/teacher")
    assert "session-dot" not in teacher_res.text
    assert "Monthly: Paid" in teacher_res.text
    assert "0 attended" in teacher_res.text

    dir_res = client.get("/admin/directory")
    assert "session-dot" not in dir_res.text
    assert "Monthly: Paid" in dir_res.text

    with TestingSession() as db:
        sana_enroll = db.scalars(
            select(Enrollment).join(Student).where(Student.name == "Sana")
        ).first()
        arjun_enroll = db.scalars(
            select(Enrollment).join(Student).where(Student.name == "Arjun")
        ).first()
        sana_token = db.scalars(
            select(ParentAccess).where(ParentAccess.parent_phone == "9844455566")
        ).first().magic_token
        sana_id, arjun_id = sana_enroll.id, arjun_enroll.id

    # Mark 1 present class for both: Sana becomes Monthly: Current Period Due, Arjun stays Monthly: Paid
    t_csrf = _extract_csrf(teacher_res.text)
    for eid in (sana_id, arjun_id):
        client.post(
            "/teacher/attendance",
            data={
                "csrf_token": t_csrf,
                "enrollment_id": str(eid),
                "session_date": "2026-12-23",
                "attendance_status": "present",
            },
        )

    teacher_after = client.get("/teacher")
    assert "Monthly: Current Period Due" in teacher_after.text
    assert "Monthly: Paid" in teacher_after.text
    assert "session-dot" not in teacher_after.text

    portal_sana = client.get(f"/p/{sana_token}")
    assert "session-dot" not in portal_sana.text
    assert "Monthly: Current Period Due" in portal_sana.text
    assert "1 attended" in portal_sana.text


def test_public_page_enquiries_trials_and_one_tap_conversion(client_and_session):
    client, TestingSession = client_and_session
    _signup_studio(client, name="Rhythm Dance")

    # Add a batch first
    dir_csrf = _extract_csrf(client.get("/admin/directory").text)
    client.post(
        "/admin/batches",
        data={
            "csrf_token": dir_csrf,
            "name": "Hip Hop Kids",
            "days_of_week": "Sat,Sun",
            "start_time": "10:00",
            "end_time": "11:00",
        },
    )

    # Public link-in-bio /s/rhythm-dance shows batch & trial enquiry form
    pub_res = client.get("/s/rhythm-dance")
    assert pub_res.status_code == 200
    assert "Hip Hop Kids" in pub_res.text
    assert "Book a Trial / Enquire" in pub_res.text
    pub_csrf = _extract_csrf(pub_res.text)

    enq_res = client.post(
        "/s/rhythm-dance/enquire",
        data={
            "csrf_token": pub_csrf,
            "name": "Kabir",
            "phone": "9811122233",
            "notes": "Age 8",
        },
        follow_redirects=True,
    )
    assert enq_res.status_code == 200
    assert "enquiry has been sent" in enq_res.text

    # Admin Enquiries tab shows Kabir + Trial Follow-up nudge + 1-tap Convert
    enq_page = client.get("/admin/enquiries")
    assert enq_page.status_code == 200
    assert "Kabir" in enq_page.text
    assert "Trial Follow-up" in enq_page.text
    enq_csrf = _extract_csrf(enq_page.text)

    with TestingSession() as db:
        enq = db.scalars(select(Enquiry)).first()
        batch = db.scalars(select(Batch)).first()
        enq_id, batch_id = enq.id, batch.id

    client.post(
        f"/admin/enquiries/{enq_id}/status",
        data={"csrf_token": enq_csrf, "new_status": "trial_scheduled"},
    )
    with TestingSession() as db:
        assert db.get(Enquiry, enq_id).status == "trial_scheduled"

    convert_res = client.post(
        f"/admin/enquiries/{enq_id}/convert",
        data={"csrf_token": enq_csrf, "batch_id": str(batch_id)},
        follow_redirects=True,
    )
    assert convert_res.status_code == 200
    assert "Converted Kabir" in convert_res.text

    with TestingSession() as db:
        assert db.get(Enquiry, enq_id).status == "enrolled"
        assert db.scalars(select(Student).where(Student.name == "Kabir")).first() is not None
        assert db.scalars(select(ParentAccess).where(ParentAccess.parent_phone == "9811122233")).first() is not None


def test_addon_charges_and_whatsapp_nudges_and_toggle_gating(client_and_session):
    client, TestingSession = client_and_session
    _signup_studio(client, name="Toggle Studio")

    # Add batch + student
    dir_csrf = _extract_csrf(client.get("/admin/directory").text)
    client.post(
        "/admin/batches",
        data={
            "csrf_token": dir_csrf,
            "name": "Morning Art",
            "days_of_week": "Mon",
            "start_time": "09:00",
            "end_time": "10:00",
        },
    )
    with TestingSession() as db:
        batch_id = db.scalars(select(Batch)).first().id

    client.post(
        "/admin/students",
        data={
            "csrf_token": dir_csrf,
            "name": "Meera",
            "parent_phone": "9822233344",
            "batch_id": str(batch_id),
        },
    )
    with TestingSession() as db:
        enrollment_id = db.scalars(select(Enrollment)).first().id
        magic_token = db.scalars(select(ParentAccess)).first().magic_token

    # Addon charge (Art Kit = 350) when enable_addon_charges is ON
    fees_page = client.get("/admin/fees")
    assert "+ Add Charge" in fees_page.text
    fees_csrf = _extract_csrf(fees_page.text)

    add_res = client.post(
        "/admin/addons/add",
        data={
            "csrf_token": fees_csrf,
            "enrollment_id": str(enrollment_id),
            "title": "Art Kit",
            "amount": "350",
        },
        follow_redirects=True,
    )
    assert add_res.status_code == 200
    assert "Art Kit" in add_res.text
    assert "Fee Due" in add_res.text  # WhatsApp nudge shown

    # Portal shows Art Kit extra charge
    portal_res = client.get(f"/p/{magic_token}")
    assert "Art Kit" in portal_res.text
    assert "₹350" in portal_res.text

    # Mark absent in Teacher Roll Call -> Missed Class nudge appears
    teacher_csrf = _extract_csrf(client.get("/teacher").text)
    att_res = client.post(
        "/teacher/attendance",
        data={
            "csrf_token": teacher_csrf,
            "enrollment_id": str(enrollment_id),
            "session_date": "2026-12-20",
            "attendance_status": "absent",
        },
        follow_redirects=True,
    )
    assert "Missed Class" in att_res.text

    # Turn OFF all Stage 4 toggles in Settings
    settings_csrf = _extract_csrf(client.get("/admin/settings").text)
    client.post(
        "/admin/settings",
        data={
            "csrf_token": settings_csrf,
            "studio_name": "Toggle Studio",
            "accent_color": "#b47b16",
            # All Stage 4 toggles omitted -> False
        },
    )

    # Verify strict toggle gating
    assert client.get("/s/toggle-studio").status_code == 404
    assert client.get("/admin/enquiries").status_code == 404
    teacher_off = client.get("/teacher")
    assert "/admin/enquiries" not in teacher_off.text
    assert "Missed Class" not in teacher_off.text
    assert "Fee Due" not in teacher_off.text

    fees_off = client.get("/admin/fees")
    assert "+ Add Charge" not in fees_off.text
    assert client.post(
        "/admin/addons/add",
        data={
            "csrf_token": settings_csrf,
            "enrollment_id": str(enrollment_id),
            "title": "Costume",
            "amount": "500",
        },
    ).status_code == 404
