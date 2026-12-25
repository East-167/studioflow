"""Tests for Stage 7: Step 4 Free vs Pro plan selection, UPI QR, and Super Admin approval."""

import re

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app, login_rate_limiter
from app.models import Studio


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


def _signup(client: TestClient, name: str, phone: str) -> None:
    csrf = _extract_csrf(client.get("/signup").text)
    res = client.post(
        "/signup",
        data={
            "csrf_token": csrf,
            "studio_name": name,
            "owner_phone": phone,
            "pin": "1234",
        },
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert res.headers["location"] == "/choose-plan"


def test_step4_choose_free_plan_flow(client_and_session):
    client, TestingSession = client_and_session
    _signup(client, "Free Flow Studio", "9810000001")

    plan_page = client.get("/choose-plan")
    assert plan_page.status_code == 200
    assert "Free Plan" in plan_page.text
    assert "Pro Plan" in plan_page.text
    assert "Beta" not in plan_page.text  # Beta is Super Admin-only
    assert "Are you sure you want the Free plan? Free allows up to 15 active students, while Pro includes unlimited students." in plan_page.text
    assert "Yes, Continue with Free" in plan_page.text
    assert "No, Choose Pro Plan" in plan_page.text
    assert "diipitnayyan%40okicici" in plan_page.text
    assert "am=199.00" in plan_page.text

    csrf = _extract_csrf(plan_page.text)
    free_res = client.post("/choose-plan/free", data={"csrf_token": csrf}, follow_redirects=False)
    assert free_res.status_code == 303
    assert free_res.headers["location"] == "/teacher"

    with TestingSession() as db:
        s = db.scalars(select(Studio).where(Studio.owner_phone == "9810000001")).first()
        assert s.plan_tier == "free"
        assert s.max_students == 15


def test_step4_pro_claim_and_superadmin_approve_reject(client_and_session):
    client, TestingSession = client_and_session

    # Studio 1 submits Pro claim -> Super Admin approves
    _signup(client, "Pro Claim Studio", "9810000002")
    csrf1 = _extract_csrf(client.get("/choose-plan").text)
    claim_res = client.post(
        "/choose-plan/pro-claim",
        data={"csrf_token": csrf1, "pro_claim_utr": "UTR99887766"},
        follow_redirects=True,
    )
    assert claim_res.status_code == 200
    assert "Pro verification pending" in claim_res.text
    assert "Message on WhatsApp" in claim_res.text

    with TestingSession() as db:
        s1 = db.scalars(select(Studio).where(Studio.owner_phone == "9810000002")).first()
        assert s1.pro_claim_status == "pending"
        assert s1.pro_claim_utr == "UTR99887766"
        assert s1.pro_claimed_at is not None
        s1_id = s1.id

    client.post("/logout", data={"csrf_token": csrf1})

    # Studio 2 submits Pro claim -> Super Admin rejects
    _signup(client, "Reject Claim Studio", "9810000003")
    csrf2 = _extract_csrf(client.get("/choose-plan").text)
    client.post(
        "/choose-plan/pro-claim",
        data={"csrf_token": csrf2, "pro_claim_utr": "BADUTR00"},
        follow_redirects=True,
    )
    with TestingSession() as db:
        s2_id = db.scalars(select(Studio).where(Studio.owner_phone == "9810000003")).first().id
    client.post("/logout", data={"csrf_token": csrf2})

    # Super Admin logs in and sees Pending Pro Claims at top of /superadmin
    login_csrf = _extract_csrf(client.get("/login").text)
    client.post(
        "/login",
        data={
            "csrf_token": login_csrf,
            "owner_phone": "9000000001",
            "pin": "SuperSecretPassphrase99!",
        },
    )
    sa_page = client.get("/superadmin")
    assert "Pending Pro Claims" in sa_page.text
    assert "UTR99887766" in sa_page.text
    assert "BADUTR00" in sa_page.text
    sa_csrf = _extract_csrf(sa_page.text)

    # Approve Studio 1
    client.post(f"/superadmin/studios/{s1_id}/approve-pro", data={"csrf_token": sa_csrf})
    with TestingSession() as db:
        s1 = db.get(Studio, s1_id)
        assert s1.plan_tier == "pro"
        assert s1.max_students is None
        assert s1.pro_claim_status == "approved"

    # Reject Studio 2 -> keeps Free (15)
    client.post(f"/superadmin/studios/{s2_id}/reject-pro", data={"csrf_token": sa_csrf})
    with TestingSession() as db:
        s2 = db.get(Studio, s2_id)
        assert s2.plan_tier == "free"
        assert s2.max_students == 15
        assert s2.pro_claim_status == ""
        assert s2.pro_claim_utr == ""
