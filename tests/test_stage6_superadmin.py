"""Tests for Stage 6: Stealth Privacy-First Super Admin & Free 15-student cap."""

import re

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app, login_rate_limiter
from app.models import Batch, Enquiry, ParentAccess, Student, Studio, UpdatesContact


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, "CSRF token not found in HTML"
    return match.group(1)


@pytest.fixture()
def client_and_session(monkeypatch):
    monkeypatch.setenv("SUPERADMIN_PHONE", "9000000001")
    monkeypatch.setenv("SUPERADMIN_PIN", "SuperSecretPassphrase99!")
    monkeypatch.setenv("SUPPORT_WHATSAPP", "919000000002")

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


def test_stealth_404_and_signup_blocks_superadmin_phone(client_and_session):
    client, _ = client_and_session

    # Unauthenticated -> 404
    assert client.get("/superadmin").status_code == 404
    assert client.post("/superadmin/studios/1/plan").status_code == 404

    # Regular templates have zero mentions of /superadmin
    for path in ("/", "/login", "/signup"):
        assert "/superadmin" not in client.get(path).text

    # Signup with SUPERADMIN_PHONE is blocked
    csrf = _extract_csrf(client.get("/signup").text)
    blocked = client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": "Sneaky Studio",
            "owner_phone": "9000000001",
            "pin": "1234",
        },
    )
    assert blocked.status_code == 400
    assert "cannot be used" in blocked.text

    # Valid owner signup still gets 404 on /superadmin
    client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": "Normal Studio",
            "owner_phone": "9876543210",
            "pin": "1234",
        },
    )
    assert client.get("/superadmin").status_code == 404
    assert "/superadmin" not in client.get("/teacher").text


def test_superadmin_privacy_guardrail_and_actions(client_and_session):
    client, TestingSession = client_and_session

    # Create studio + student + enquiry + updates contact
    csrf = _extract_csrf(client.get("/signup").text)
    client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": "Canvas Studio",
            "owner_phone": "9811111111",
            "pin": "1234",
            "show_public_page": "on",
            "enable_enquiries": "on",
            "enable_portal": "on",
        },
    )
    dir_csrf = _extract_csrf(client.get("/admin/directory").text)
    client.post(
        "/admin/batches",
        data={
            "csrf_token": dir_csrf,
            "name": "Batch 1",
            "days_of_week": "Mon",
            "start_time": "10:00",
            "end_time": "11:00",
        },
    )
    with TestingSession() as db:
        studio = db.scalars(select(Studio)).first()
        batch = db.scalars(select(Batch)).first()
        studio_id, batch_id = studio.id, batch.id

    client.post(
        "/admin/students",
        data={
            "csrf_token": dir_csrf,
            "name": "Secret Kid",
            "parent_name": "Secret Parent",
            "parent_phone": "9900112233",
            "batch_id": str(batch_id),
        },
    )
    with TestingSession() as db:
        db.add(
            Enquiry(
                studio_id=studio_id,
                name="Secret Lead",
                phone="9900112244",
                status="new",
            )
        )
        db.add(
            UpdatesContact(
                studio_id=studio_id,
                name="Secret Update",
                phone="9900112255",
            )
        )
        db.commit()
        portal_token = db.scalars(select(ParentAccess)).first().magic_token

    # Logout owner, login as Super Admin via /login
    client.post("/logout", data={"csrf_token": dir_csrf})
    login_csrf = _extract_csrf(client.get("/login").text)
    sa_login = client.post(
        "/login",
        data={
            "csrf_token": login_csrf,
            "owner_phone": "9000000001",
            "pin": "SuperSecretPassphrase99!",
        },
        follow_redirects=False,
    )
    assert sa_login.status_code == 303
    assert sa_login.headers["location"] == "/superadmin"

    # Privacy guardrail: studio & owner phone visible, human-readable category, ZERO student/parent/enquiry PII
    sa_page = client.get("/superadmin")
    assert sa_page.status_code == 200
    assert "Canvas Studio" in sa_page.text
    assert "Art &amp; Craft Classes" in sa_page.text
    assert "Manage ▾" in sa_page.text
    assert "Delete..." in sa_page.text
    assert "9811111111" in sa_page.text
    for pii in (
        "Secret Kid",
        "Secret Parent",
        "9900112233",
        "Secret Lead",
        "9900112244",
        "Secret Update",
        "9900112255",
    ):
        assert pii not in sa_page.text

    sa_csrf = _extract_csrf(sa_page.text)

    # Plan switch from free (15) to Pro even if "15" was left in input -> clears to Unlimited (None)
    client.post(
        f"/superadmin/studios/{studio_id}/plan",
        data={"csrf_token": sa_csrf, "plan_tier": "pro", "max_students": "15"},
    )
    with TestingSession() as db:
        s = db.get(Studio, studio_id)
        assert s.plan_tier == "pro"
        assert s.max_students is None

    # Quick filter pills
    assert "Canvas Studio" in client.get("/superadmin?filter=pro").text
    assert "Canvas Studio" not in client.get("/superadmin?filter=free").text

    # Save private admin_notes
    client.post(
        f"/superadmin/studios/{studio_id}/notes",
        data={"csrf_token": sa_csrf, "admin_notes": "VIP onboarding"},
    )
    with TestingSession() as db:
        assert db.get(Studio, studio_id).admin_notes == "VIP onboarding"

    # Pause studio -> owner login & portal show polite paused message, and ?filter=paused finds it
    client.post(f"/superadmin/studios/{studio_id}/toggle-active", data={"csrf_token": sa_csrf})
    assert "Canvas Studio" in client.get("/superadmin?filter=paused").text
    paused_portal = client.get(f"/p/{portal_token}")
    assert paused_portal.status_code == 403
    assert "temporarily paused" in paused_portal.text

    # Reactivate + Reset Owner PIN
    client.post(f"/superadmin/studios/{studio_id}/toggle-active", data={"csrf_token": sa_csrf})
    reset_res = client.post(
        f"/superadmin/studios/{studio_id}/reset-pin",
        data={"csrf_token": sa_csrf},
        follow_redirects=True,
    )
    match = re.search(r"Temporary PIN for Canvas Studio \(9811111111\): (\d{6})", reset_res.text)
    assert match, "Temporary PIN not shown once in flash"
    temp_pin = match.group(1)

    # Wrong delete confirmation does NOT delete
    client.post(
        f"/superadmin/studios/{studio_id}/delete",
        data={"csrf_token": sa_csrf, "confirm_text": "wrong-name"},
    )
    with TestingSession() as db:
        assert db.get(Studio, studio_id) is not None

    # Owner can log in with temp PIN
    client.post("/logout", data={"csrf_token": sa_csrf})
    owner_login = client.post(
        "/login",
        data={"csrf_token": login_csrf, "owner_phone": "9811111111", "pin": temp_pin},
        follow_redirects=False,
    )
    assert owner_login.status_code == 303
    assert owner_login.headers["location"] == "/teacher"

    # Super Admin deletes studio with exact name
    client.post("/logout", data={"csrf_token": login_csrf})
    client.post(
        "/login",
        data={"csrf_token": login_csrf, "owner_phone": "9000000001", "pin": "SuperSecretPassphrase99!"},
    )
    sa_csrf2 = _extract_csrf(client.get("/superadmin").text)
    client.post(
        f"/superadmin/studios/{studio_id}/delete",
        data={"csrf_token": sa_csrf2, "confirm_text": "Canvas Studio"},
    )
    with TestingSession() as db:
        assert db.get(Studio, studio_id) is None


def test_free_plan_15_student_cap_and_whatsapp_upgrade(client_and_session):
    client, TestingSession = client_and_session

    csrf = _extract_csrf(client.get("/signup").text)
    client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": "Free Cap Studio",
            "owner_phone": "9822222222",
            "pin": "1234",
            "enable_enquiries": "on",
        },
    )
    dir_csrf = _extract_csrf(client.get("/admin/directory").text)
    client.post(
        "/admin/batches",
        data={
            "csrf_token": dir_csrf,
            "name": "Batch A",
            "days_of_week": "Tue",
            "start_time": "16:00",
            "end_time": "17:00",
        },
    )
    with TestingSession() as db:
        studio = db.scalars(select(Studio)).first()
        batch = db.scalars(select(Batch)).first()
        studio_id, batch_id = studio.id, batch.id
        assert studio.plan_tier == "free"
        assert studio.max_students == 15

        # Add 15 active students
        for i in range(15):
            db.add(
                Student(
                    studio_id=studio_id,
                    name=f"Student {i+1}",
                    parent_phone=f"98000000{i:02d}",
                )
            )
        db.add(Enquiry(studio_id=studio_id, name="Enq 16", phone="9899999999", status="new"))
        db.commit()
        enq_id = db.scalars(select(Enquiry)).first().id

    # Directory shows 15 / 15 cap + Upgrade to Pro via WhatsApp
    dir_res = client.get("/admin/directory")
    assert "15 / 15" in dir_res.text
    assert "Upgrade to Pro via WhatsApp" in dir_res.text
    assert "919000000002" in dir_res.text

    # 16th student via /admin/students is blocked
    add_16 = client.post(
        "/admin/students",
        data={
            "csrf_token": dir_csrf,
            "name": "Student 16",
            "parent_phone": "9812345678",
            "batch_id": str(batch_id),
        },
        follow_redirects=True,
    )
    assert "limit of 15" in add_16.text

    # Enquiry conversion is also blocked at cap
    enq_csrf = _extract_csrf(client.get("/admin/enquiries").text)
    conv_16 = client.post(
        f"/admin/enquiries/{enq_id}/convert",
        data={"csrf_token": enq_csrf, "batch_id": str(batch_id)},
        follow_redirects=True,
    )
    assert "limit of 15" in conv_16.text

    with TestingSession() as db:
        assert db.scalar(select(func.count(Student.id)).where(Student.studio_id == studio_id)) == 15
