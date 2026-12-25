"""End-to-end tests for StudioFlow Stage 3: onboarding, branding, roll call, fees, portal, and isolation."""

from io import BytesIO
import re

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.branding import CURATED_PALETTES, process_logo_upload, studio_initials
from app.database import Base, get_db
from app.main import app, login_rate_limiter
from app.models import Attendance, Batch, Enrollment, ParentAccess, Payment, Student, Studio


def _make_test_png(color=(37, 99, 235), size=(320, 200)) -> bytes:
    """Generate an in-memory PNG image with a dominant non-neutral color."""
    img = Image.new("RGB", size, color)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, "CSRF token not found in HTML"
    return match.group(1)


@pytest.fixture()
def client_and_session():
    """Provide a TestClient backed by an isolated in-memory SQLite DB."""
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


def test_branding_logo_resize_and_palette_extraction():
    png_bytes = _make_test_png(color=(37, 99, 235), size=(400, 300))
    data_url, suggestions = process_logo_upload(png_bytes)

    assert data_url.startswith("data:image/png;base64,")
    assert len(suggestions) >= 1
    assert suggestions[0]["primary"].startswith("#")
    assert suggestions[0]["on_primary"] in {"#ffffff", "#111827"}
    assert len(CURATED_PALETTES) >= 8
    assert studio_initials("North Valley") == "NV"
    assert studio_initials("StudioFlow") == "ST"


def test_landing_signup_login_and_full_studio_workflow(client_and_session):
    client, TestingSession = client_and_session

    # 1. Landing page
    res = client.get("/")
    assert res.status_code == 200
    assert "Run your classes &amp; payments in 2 minutes" in res.text

    # 2. Brand palette suggestion API
    png_bytes = _make_test_png(color=(13, 115, 119), size=(300, 300))
    api_res = client.post(
        "/api/brand/suggest-palettes",
        files={"logo": ("logo.png", png_bytes, "image/png")},
    )
    assert api_res.status_code == 200
    payload = api_res.json()
    assert payload["logo_data_url"].startswith("data:image/png;base64,")
    assert len(payload["suggestions"]) >= 1

    # 3. Signup Studio A with logo + adult_members mode
    signup_page = client.get("/signup")
    assert signup_page.status_code == 200
    csrf = _extract_csrf(signup_page.text)

    signup_res = client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": "Prana Yoga",
            "business_category": "yoga_fitness",
            "tagline": "Mindful Movement",
            "audience_mode": "adult_members",
            "owner_phone": "9876543210",
            "pin": "1234",
            "currency_symbol": "$",
            "default_sessions_per_cycle": "2",
            "default_cycle_fee": "100",
            "upi_id": "prana@okaxis",
            "upi_payee_name": "Prana Yoga",
            "payment_note": "Yoga Membership",
            "accent_color": payload["suggestions"][0]["primary"],
            "logo_data_url_input": payload["logo_data_url"],
            "enable_multi_location": "on",
            "enable_enquiries": "on",
            "enable_portal": "on",
            "enable_upi_qr": "on",
            "enable_updates_list": "on",
        },
        follow_redirects=False,
    )
    assert signup_res.status_code == 303
    assert signup_res.headers["location"] == "/choose-plan"

    # 4. Directory: Add location, batch, and member
    dir_page = client.get("/admin/directory")
    assert dir_page.status_code == 200
    assert "Add Member" in dir_page.text  # dynamic adult_members label
    csrf = _extract_csrf(dir_page.text)

    client.post(
        "/admin/locations",
        data={"csrf_token": csrf, "name": "Studio One", "address": "Main St"},
        follow_redirects=True,
    )
    with TestingSession() as db:
        loc = db.scalars(select(Studio)).first().locations[0]
        loc_id = loc.id

    client.post(
        "/admin/batches",
        data={
            "csrf_token": csrf,
            "name": "Morning Flow",
            "location_id": str(loc_id),
            "days_of_week": "Mon,Wed",
            "start_time": "08:00",
            "end_time": "09:00",
        },
        follow_redirects=True,
    )
    with TestingSession() as db:
        batch = db.scalars(select(Batch)).first()
        batch_id = batch.id

    client.post(
        "/admin/students",
        data={
            "csrf_token": csrf,
            "name": "Priya Menon",
            "parent_name": "Priya Menon",
            "parent_phone": "9988776655",
            "batch_id": str(batch_id),
        },
        follow_redirects=True,
    )

    with TestingSession() as db:
        enrollment = db.scalars(select(Enrollment)).first()
        access = db.scalars(select(ParentAccess)).first()
        enrollment_id = enrollment.id
        magic_token = access.magic_token

    # 5. Teacher Roll Call: mark 2 present sessions -> triggers 1 cycle due ($100)
    teacher_page = client.get("/teacher")
    assert teacher_page.status_code == 200
    csrf = _extract_csrf(teacher_page.text)

    for d in ("2026-12-19", "2026-12-20"):
        att_res = client.post(
            "/teacher/attendance",
            data={
                "csrf_token": csrf,
                "enrollment_id": str(enrollment_id),
                "session_date": d,
                "attendance_status": "present",
            },
            follow_redirects=False,
        )
        assert att_res.status_code == 303

    # 6. Customer Portal (/p/<token>) shows $100 due, Days Attended chips, Pay button, hidden QR modal, and Back to Teacher bar when logged in as owner
    portal_res = client.get(f"/p/{magic_token}")
    assert portal_res.status_code == 200
    assert "← Back to Teacher" in portal_res.text
    assert "Member Portal" in portal_res.text
    assert "$100" in portal_res.text
    assert "Days Attended" in portal_res.text
    assert "Dec 20" in portal_res.text
    assert "Pay $100" in portal_res.text
    assert "modal-backdrop hidden" in portal_res.text
    assert "Pay via UPI" in portal_res.text
    assert "I&#39;ve Paid" in portal_res.text or "I've Paid" in portal_res.text
    assert "data:image/png;base64," in portal_res.text  # UPI QR inside modal & Logo
    portal_csrf = _extract_csrf(portal_res.text)

    claim_res = client.post(
        f"/p/{magic_token}/claim",
        data={
            "csrf_token": portal_csrf,
            "enrollment_id": str(enrollment_id),
            "reference_note": "UTR123456",
        },
        follow_redirects=True,
    )
    assert claim_res.status_code == 200
    assert "Claimed: $100" in claim_res.text

    # 7. Admin Fees: confirm claimed payment (and verify no UPI QR rendered on Owner Fees Ledger)
    fees_page = client.get("/admin/fees")
    assert fees_page.status_code == 200
    assert "UTR123456" in fees_page.text
    assert "UPI QR" not in fees_page.text
    assert "qr-box" not in fees_page.text
    fees_csrf = _extract_csrf(fees_page.text)

    with TestingSession() as db:
        payment = db.scalars(select(Payment)).first()
        payment_id = payment.id

    confirm_res = client.post(
        f"/admin/payments/{payment_id}/confirm",
        data={"csrf_token": fees_csrf},
        follow_redirects=True,
    )
    assert confirm_res.status_code == 200
    assert "Up to date" in confirm_res.text

    # 8. Admin Settings: update tagline, remove logo (fallback initials), sample data clear/load
    settings_page = client.get("/admin/settings")
    assert settings_page.status_code == 200
    settings_csrf = _extract_csrf(settings_page.text)

    save_res = client.post(
        "/admin/settings",
        data={
            "csrf_token": settings_csrf,
            "studio_name": "Prana Yoga",
            "business_category": "yoga_fitness",
            "tagline": "Updated Tagline",
            "audience_mode": "kids_parents",
            "currency_symbol": "₹",
            "default_billing_mode": "session_cycle",
            "default_sessions_per_cycle": "8",
            "default_cycle_fee": "2000",
            "upi_id": "",
            "upi_payee_name": "Prana Yoga",
            "payment_note": "Fees",
            "accent_color": "#2563eb",
            "remove_logo": "on",
            "enable_multi_location": "on",
            "enable_portal": "on",
        },
        follow_redirects=True,
    )
    assert save_res.status_code == 200
    assert "Updated Tagline" in save_res.text
    assert "brand-initials" in save_res.text  # Fallback initials badge

    # 9. Logout & Login verification (and Back to Teacher bar hidden when logged out)
    client.post("/logout", data={"csrf_token": settings_csrf})
    anon_portal = client.get(f"/p/{magic_token}")
    assert anon_portal.status_code == 200
    assert "← Back to Teacher" not in anon_portal.text
    login_page = client.get("/login")
    login_csrf = _extract_csrf(login_page.text)

    bad_login = client.post(
        "/login",
        data={"csrf_token": login_csrf, "owner_phone": "9876543210", "pin": "9999"},
    )
    assert bad_login.status_code == 401

    good_login = client.post(
        "/login",
        data={"csrf_token": login_csrf, "owner_phone": "9876543210", "pin": "1234"},
        follow_redirects=False,
    )
    assert good_login.status_code == 303
    assert good_login.headers["location"] == "/teacher"


def test_cross_studio_route_isolation(client_and_session):
    client, TestingSession = client_and_session

    # Create Studio A via signup
    csrf = _extract_csrf(client.get("/signup").text)
    client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": "Studio Alpha",
            "owner_phone": "9111111111",
            "pin": "1111",
        },
    )
    # Add a batch + student in Studio A
    dir_csrf = _extract_csrf(client.get("/admin/directory").text)
    client.post(
        "/admin/batches",
        data={
            "csrf_token": dir_csrf,
            "name": "Alpha Batch",
            "days_of_week": "Mon",
            "start_time": "10:00",
            "end_time": "11:00",
        },
    )
    with TestingSession() as db:
        alpha_batch = db.scalars(select(Batch)).first()
        alpha_batch_id = alpha_batch.id

    client.post(
        "/admin/students",
        data={
            "csrf_token": dir_csrf,
            "name": "Alpha Kid",
            "parent_phone": "9222222222",
            "batch_id": str(alpha_batch_id),
        },
    )
    with TestingSession() as db:
        alpha_enrollment = db.scalars(select(Enrollment)).first()
        alpha_enrollment_id = alpha_enrollment.id

    # Logout and signup Studio B
    client.post("/logout", data={"csrf_token": dir_csrf})
    csrf_b = _extract_csrf(client.get("/signup").text)
    client.post(
        "/signup",
        data={
            "csrf_token": csrf_b,
            "studio_name": "Studio Beta",
            "owner_phone": "9333333333",
            "pin": "2222",
        },
    )

    # Studio B must NOT see Studio A's student or mark Studio A's attendance
    beta_teacher = client.get("/teacher")
    assert "Alpha Kid" not in beta_teacher.text
    beta_csrf = _extract_csrf(beta_teacher.text)

    cross_att = client.post(
        "/teacher/attendance",
        data={
            "csrf_token": beta_csrf,
            "enrollment_id": str(alpha_enrollment_id),
            "session_date": "2026-12-20",
            "attendance_status": "present",
        },
    )
    assert cross_att.status_code == 404

    with TestingSession() as db:
        assert db.scalars(select(Attendance)).all() == []


def test_signup_multipart_form_with_logo_file_and_wizard_attributes(client_and_session):
    client, TestingSession = client_and_session

    signup_page = client.get("/signup")
    assert signup_page.status_code == 200
    assert 'enctype="multipart/form-data"' in signup_page.text
    assert 'id="signup-form" novalidate' in signup_page.text
    assert "validatePanel" in signup_page.text
    csrf = _extract_csrf(signup_page.text)

    png_bytes = _make_test_png(color=(194, 84, 56), size=(400, 400))
    res = client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": "Terracotta Studio",
            "business_category": "art_classes",
            "tagline": "Clay & Pottery",
            "audience_mode": "adult_members",
            "owner_phone": "9811122233",
            "pin": "5678",
            "currency_symbol": "₹",
            "default_sessions_per_cycle": "8",
            "default_cycle_fee": "2500",
            "upi_id": "",
            "upi_payee_name": "",
            "payment_note": "Pottery Fees",
            "accent_color": "#c25438",
            "enable_portal": "on",
        },
        files={"logo": ("studio-logo.png", png_bytes, "image/png")},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert res.headers["location"] == "/choose-plan"
    assert "studioflow_session" in res.cookies

    with TestingSession() as db:
        studio = db.scalars(select(Studio).where(Studio.slug == "terracotta-studio")).first()
        assert studio is not None
        assert studio.logo_data_url is not None
        assert studio.logo_data_url.startswith("data:image/png;base64,")
        assert studio.enable_upi_qr is False  # no upi_id provided

