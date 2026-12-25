"""StudioFlow FastAPI application: onboarding, smart branding, teacher/admin modes, and portal."""

from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import re
import secrets
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.billing import (
    VALID_BILLING_MODES,
    calculate_enrollment_billing,
    get_effective_billing_mode,
    get_effective_plan,
    validate_phone,
)
from app.branding import (
    CURATED_PALETTES,
    extract_logo_palettes,
    process_logo_upload,
    resolve_palette,
    studio_initials,
)
from app.database import engine, get_db
from app.labels import get_labels
from app.migrations import run_startup_migrations
from app.models import (
    AddonCharge,
    Attendance,
    Batch,
    Enquiry,
    Enrollment,
    Location,
    ParentAccess,
    Payment,
    Student,
    Studio,
    UpdatesContact,
)
from app.qr import build_upi_uri, generate_upi_qr_data_uri
from app.scheduling import (
    format_batch_schedule,
    normalize_days,
    validate_teacher_batch_no_overlap,
    validate_time_range,
)
from app.security import (
    LoginRateLimiter,
    generate_family_code,
    generate_magic_token,
    get_superadmin_phone,
    get_support_whatsapp,
    hash_pin,
    validate_pin_format,
    verify_pin,
    verify_superadmin_credentials,
)

BASE_DIR = Path(__file__).resolve().parent
SECRET_KEY = os.getenv("SECRET_KEY", "dev-studioflow-secret-change-in-prod")
SESSION_COOKIE = "studioflow_session"
CSRF_COOKIE = "studioflow_csrf"
FLASH_COOKIE = "studioflow_flash"

_session_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="studioflow-session")
_csrf_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="studioflow-csrf")
_flash_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="studioflow-flash")
login_rate_limiter = LoginRateLimiter()

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals["studio_initials"] = studio_initials
templates.env.globals["format_batch_schedule"] = format_batch_schedule


@asynccontextmanager
async def lifespan(_app: FastAPI):
    run_startup_migrations(engine)
    yield


app = FastAPI(title="StudioFlow", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return cleaned[:60] or "studio"


def _unique_slug(db: Session, base_name: str) -> str:
    base = _slugify(base_name)
    candidate = base
    suffix = 2
    while db.scalars(select(Studio.id).where(Studio.slug == candidate)).first() is not None:
        candidate = f"{base[:52]}-{suffix}"
        suffix += 1
    return candidate


def _issue_csrf(request: Request) -> tuple[str, bool]:
    """Return (csrf_token, needs_cookie_set)."""
    existing = request.cookies.get(CSRF_COOKIE)
    if existing:
        try:
            _csrf_serializer.loads(existing, max_age=86400 * 7)
            return existing, False
        except (BadSignature, SignatureExpired):
            pass
    token = _csrf_serializer.dumps({"nonce": generate_magic_token()[:12]})
    return token, True


def _verify_csrf(request: Request, submitted_token: str) -> None:
    cookie_token = request.cookies.get(CSRF_COOKIE)
    if not cookie_token or not submitted_token or cookie_token != submitted_token:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token.")
    try:
        _csrf_serializer.loads(cookie_token, max_age=86400 * 7)
    except (BadSignature, SignatureExpired) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Expired CSRF token.") from exc


def _set_session_cookie(
    response: RedirectResponse,
    studio_id: int | None,
    role: str = "admin",
) -> None:
    payload = {"role": role}
    if studio_id is not None:
        payload["studio_id"] = studio_id
    token = _session_serializer.dumps(payload)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 14,
    )


def _set_flash(response: RedirectResponse, message: str, kind: str = "success") -> None:
    token = _flash_serializer.dumps({"message": message, "kind": kind})
    response.set_cookie(FLASH_COOKIE, token, httponly=True, samesite="lax", max_age=60)


def _pop_flash(request: Request) -> dict[str, str] | None:
    raw = request.cookies.get(FLASH_COOKIE)
    if not raw:
        return None
    try:
        return _flash_serializer.loads(raw, max_age=60)
    except (BadSignature, SignatureExpired):
        return None


def _render(
    request: Request,
    template_name: str,
    context: dict,
    status_code: int = 200,
) -> HTMLResponse:
    csrf_token, needs_csrf_cookie = _issue_csrf(request)
    flash = _pop_flash(request)
    studio = context.get("studio")
    palette = resolve_palette(studio.accent_color) if studio else None
    labels = get_labels(studio)
    full_ctx = {
        "request": request,
        "csrf_token": csrf_token,
        "flash": flash,
        "palette": palette,
        "labels": labels,
        "pro_pending_wa_url": _build_upgrade_wa_url(studio) if studio else "",
        **context,
    }
    response = templates.TemplateResponse(request, template_name, full_ctx, status_code=status_code)
    if needs_csrf_cookie:
        response.set_cookie(CSRF_COOKIE, csrf_token, httponly=True, samesite="lax", max_age=86400 * 7)
    if flash is not None:
        response.delete_cookie(FLASH_COOKIE)
    return response


def _get_session_data(request: Request) -> dict | None:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        return None
    try:
        return _session_serializer.loads(raw, max_age=86400 * 14)
    except (BadSignature, SignatureExpired):
        return None


def get_current_studio(request: Request, db: Session = Depends(get_db)) -> Studio:
    session_data = _get_session_data(request)
    if not session_data or "studio_id" not in session_data:
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/login"},
        )
    studio = db.get(Studio, session_data["studio_id"])
    if not studio or not studio.is_active:
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/login"},
        )
    return studio


def require_superadmin(request: Request) -> dict:
    """Stealth guard: return 404 for any request without a valid role='superadmin' cookie."""
    session_data = _get_session_data(request)
    if not session_data or session_data.get("role") != "superadmin":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return session_data


def _check_student_cap(db: Session, studio: Studio) -> tuple[bool, int, int | None]:
    """Return (is_capped, active_student_count, max_students)."""
    active_count = db.scalar(
        select(func.count(Student.id)).where(
            Student.studio_id == studio.id,
            Student.is_active.is_(True),
        )
    ) or 0
    cap = studio.max_students
    if cap is not None and active_count >= cap:
        return True, active_count, cap
    return False, active_count, cap


def _build_upgrade_wa_url(studio: Studio) -> str:
    support_phone = get_support_whatsapp()
    if not support_phone:
        return ""
    msg = quote(f"Hi, I'd like to upgrade {studio.studio_name} to Pro")
    return f"https://wa.me/{support_phone}?text={msg}"


def _get_platform_upi_config() -> tuple[str, str, int]:
    upi_id = (os.getenv("PLATFORM_UPI_ID") or "diipitnayyan@okicici").strip()
    payee = (os.getenv("PLATFORM_UPI_PAYEE") or "StudioFlow Pro").strip()
    raw_price = (os.getenv("PRO_PLAN_PRICE") or "199").strip()
    try:
        price = max(1, int(raw_price))
    except ValueError:
        price = 199
    return upi_id, payee, price


def _logo_suggestions_for_studio(studio: Studio) -> list[dict[str, str]]:
    if not studio.logo_data_url or "," not in studio.logo_data_url:
        return []
    try:
        import base64
        from io import BytesIO
        from PIL import Image

        _, b64 = studio.logo_data_url.split(",", 1)
        img = Image.open(BytesIO(base64.b64decode(b64)))
        return extract_logo_palettes(img, max_palettes=3)
    except Exception:
        return []


def _parse_checkbox(value: str | None) -> bool:
    return (value or "").lower() in {"1", "true", "on", "yes"}


def _build_wa_url(phone: str, message: str) -> str:
    return f"https://wa.me/91{phone}?text={quote(message)}"


def _compute_enrollment_billing(db: Session, studio: Studio, enrollment: Enrollment):
    att_rows = db.scalars(
        select(Attendance).where(
            Attendance.studio_id == studio.id,
            Attendance.enrollment_id == enrollment.id,
        )
    ).all()
    present_count = sum(1 for a in att_rows if a.status == "present")
    history_count = sum(1 for a in att_rows if a.status == "history_present")
    payments = db.scalars(
        select(Payment).where(
            Payment.studio_id == studio.id,
            Payment.enrollment_id == enrollment.id,
        )
    ).all()
    addons = (
        db.scalars(
            select(AddonCharge).where(
                AddonCharge.studio_id == studio.id,
                AddonCharge.enrollment_id == enrollment.id,
            )
        ).all()
        if studio.enable_addon_charges
        else []
    )
    billing = calculate_enrollment_billing(
        enrollment,
        present_count,
        payments,
        studio,
        history_present_count=history_count,
        addon_charges=addons,
    )
    return att_rows, billing


def _build_student_nudges(
    studio: Studio,
    enrollment: Enrollment,
    billing,
    today_status: str = "",
) -> list[dict[str, str]]:
    if not studio.enable_whatsapp_nudges:
        return []
    nudges: list[dict[str, str]] = []
    phone = enrollment.student.parent_phone
    student_name = enrollment.student.name
    if billing.total_due_with_addons > 0:
        nudges.append(
            {
                "label": "Fee Due",
                "url": _build_wa_url(
                    phone,
                    f"Hi! Friendly reminder from {studio.studio_name}: {studio.currency_symbol}{billing.total_due_with_addons} is due for {student_name}.",
                ),
            }
        )
    if billing.billing_mode == "session_pack" and (
        billing.pack_sessions_remaining <= 2
        or (billing.pack_days_remaining is not None and billing.pack_days_remaining <= 7)
    ):
        expiry_part = (
            f" / {billing.pack_days_remaining} days left"
            if billing.pack_days_remaining is not None
            else ""
        )
        nudges.append(
            {
                "label": "Low Sessions" if billing.pack_days_remaining is None else "Pack Expiring",
                "url": _build_wa_url(
                    phone,
                    f"Hi! {student_name}'s session pack at {studio.studio_name} has {billing.pack_sessions_remaining} sessions{expiry_part}.",
                ),
            }
        )
    if today_status == "absent":
        nudges.append(
            {
                "label": "Missed Class",
                "url": _build_wa_url(
                    phone,
                    f"Hi! We missed {student_name} in {enrollment.batch.name} today at {studio.studio_name}. Hope everything is well!",
                ),
            }
        )
    return nudges


# ---------------------------------------------------------------------------
# Landing & 3-Step Setup Wizard
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def landing_page(request: Request, db: Session = Depends(get_db)):
    session_data = _get_session_data(request)
    studio_id = session_data.get("studio_id") if session_data else None
    current_studio = db.get(Studio, studio_id) if studio_id else None
    return _render(request, "landing.html", {"studio": current_studio})


@app.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request):
    return _render(
        request,
        "signup.html",
        {
            "studio": None,
            "curated_palettes": CURATED_PALETTES,
            "suggested_palettes": [],
        },
    )


@app.post("/api/brand/suggest-palettes")
async def suggest_palettes_api(logo: UploadFile = File(...)):
    raw = await logo.read()
    try:
        logo_data_url, suggestions = process_logo_upload(raw)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"logo_data_url": logo_data_url, "suggestions": suggestions})


@app.post("/signup")
async def signup_submit(
    request: Request,
    db: Session = Depends(get_db),
    csrf_token: str = Form(""),
    studio_name: str = Form(...),
    business_category: str = Form("art_classes"),
    tagline: str = Form(""),
    audience_mode: str = Form("kids_parents"),
    owner_phone: str = Form(...),
    pin: str = Form(...),
    currency_symbol: str = Form("₹"),
    default_billing_mode: str = Form("session_cycle"),
    default_sessions_per_cycle: int = Form(8),
    default_cycle_fee: int = Form(2000),
    default_pack_expiry_days: str = Form(""),
    upi_id: str = Form(""),
    upi_payee_name: str = Form(""),
    payment_note: str = Form(""),
    accent_color: str = Form("#b47b16"),
    logo_data_url_input: str = Form(""),
    show_public_page: str | None = Form(None),
    enable_multi_location: str | None = Form(None),
    enable_enquiries: str | None = Form(None),
    enable_trials: str | None = Form(None),
    enable_portal: str | None = Form(None),
    enable_upi_qr: str | None = Form(None),
    enable_updates_list: str | None = Form(None),
    enable_whatsapp_nudges: str | None = Form(None),
    enable_addon_charges: str | None = Form(None),
    logo: UploadFile | None = File(None),
):
    _verify_csrf(request, csrf_token)

    try:
        cleaned_name = studio_name.strip()
        if not cleaned_name:
            raise ValueError("Please enter your studio name.")
        phone = validate_phone(owner_phone)
        superadmin_phone = get_superadmin_phone()
        if superadmin_phone and phone == superadmin_phone:
            raise ValueError("This mobile number cannot be used to register a studio.")
        cleaned_pin = validate_pin_format(pin, min_len=4, max_len=6)
        mode = audience_mode if audience_mode in {"kids_parents", "adult_members"} else "kids_parents"

        logo_data_url: str | None = None
        if logo is not None and logo.filename:
            raw_bytes = await logo.read()
            if raw_bytes:
                logo_data_url, _ = process_logo_upload(raw_bytes)
        elif logo_data_url_input.startswith("data:image/"):
            logo_data_url = logo_data_url_input

        palette = resolve_palette(accent_color)
        upi_clean = upi_id.strip() or None

        billing_mode_clean = (
            default_billing_mode.strip()
            if default_billing_mode.strip() in VALID_BILLING_MODES
            else "session_cycle"
        )
        expiry_clean = (
            int(default_pack_expiry_days)
            if default_pack_expiry_days.strip().isdigit() and int(default_pack_expiry_days) > 0
            else None
        )
        studio = Studio(
            slug=_unique_slug(db, cleaned_name),
            studio_name=cleaned_name,
            business_category=business_category.strip() or "art_classes",
            tagline=tagline.strip(),
            owner_phone=phone,
            pin_hash=hash_pin(cleaned_pin),
            audience_mode=mode,
            currency_symbol=(currency_symbol.strip() or "₹")[:10],
            accent_color=palette["primary"],
            logo_data_url=logo_data_url,
            default_billing_mode=billing_mode_clean,
            default_sessions_per_cycle=max(1, default_sessions_per_cycle),
            default_cycle_fee=max(0, default_cycle_fee),
            default_pack_expiry_days=expiry_clean,
            upi_id=upi_clean,
            upi_payee_name=upi_payee_name.strip() or cleaned_name,
            payment_note=payment_note.strip() or f"{cleaned_name} Fees",
            show_public_page=_parse_checkbox(show_public_page),
            enable_multi_location=_parse_checkbox(enable_multi_location),
            enable_enquiries=_parse_checkbox(enable_enquiries),
            enable_trials=_parse_checkbox(enable_trials),
            enable_portal=_parse_checkbox(enable_portal),
            enable_upi_qr=_parse_checkbox(enable_upi_qr) and bool(upi_clean),
            enable_updates_list=_parse_checkbox(enable_updates_list),
            enable_whatsapp_nudges=_parse_checkbox(enable_whatsapp_nudges),
            enable_addon_charges=_parse_checkbox(enable_addon_charges),
            plan_tier="free",
            max_students=15,
            last_active_at=datetime.now(timezone.utc),
        )
        db.add(studio)
        db.commit()
        db.refresh(studio)
    except ValueError as exc:
        return _render(
            request,
            "signup.html",
            {
                "studio": None,
                "curated_palettes": CURATED_PALETTES,
                "suggested_palettes": [],
                "error": str(exc),
            },
            status_code=400,
        )

    response = RedirectResponse(url="/choose-plan", status_code=status.HTTP_303_SEE_OTHER)
    _set_session_cookie(response, studio.id, role="admin")
    _set_flash(response, f"Welcome to {studio.studio_name}! Choose your plan to finish setup.")
    return response


@app.get("/choose-plan", response_class=HTMLResponse)
def choose_plan_page(
    request: Request,
    studio: Studio = Depends(get_current_studio),
):
    upi_id, payee, pro_price = _get_platform_upi_config()
    upi_uri = build_upi_uri(
        upi_id,
        payee,
        pro_price,
        f"StudioFlow Pro - {studio.studio_name}",
    )
    qr_uri = generate_upi_qr_data_uri(upi_uri)
    return _render(
        request,
        "choose_plan.html",
        {
            "studio": studio,
            "pro_price": pro_price,
            "platform_upi_id": upi_id,
            "upi_uri": upi_uri,
            "qr_uri": qr_uri,
        },
    )


@app.post("/choose-plan/free")
def choose_plan_free(
    request: Request,
    csrf_token: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    studio.plan_tier = "free"
    studio.max_students = 15
    db.commit()
    response = RedirectResponse(url="/teacher", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"{studio.studio_name} is ready on the Free plan (up to 15 students).")
    return response


@app.post("/choose-plan/pro-claim")
def choose_plan_pro_claim(
    request: Request,
    csrf_token: str = Form(""),
    pro_claim_utr: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    studio.pro_claim_status = "pending"
    studio.pro_claim_utr = pro_claim_utr.strip()
    studio.pro_claimed_at = datetime.now(timezone.utc)
    db.commit()
    response = RedirectResponse(url="/teacher", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, "Pro payment submitted! Your studio is ready while we verify your payment.")
    return response


# ---------------------------------------------------------------------------
# Studio Login & Logout
# ---------------------------------------------------------------------------


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return _render(request, "login.html", {"studio": None})


@app.post("/login")
def login_submit(
    request: Request,
    db: Session = Depends(get_db),
    csrf_token: str = Form(""),
    owner_phone: str = Form(...),
    pin: str = Form(...),
    studio_slug: str = Form(""),
):
    _verify_csrf(request, csrf_token)
    client_ip = request.client.host if request.client else "unknown"

    try:
        phone = validate_phone(owner_phone)
    except ValueError as exc:
        return _render(request, "login.html", {"studio": None, "error": str(exc)}, status_code=400)

    allowed, retry_after = login_rate_limiter.check_allowed(client_ip, phone)
    if not allowed:
        return _render(
            request,
            "login.html",
            {"studio": None, "error": f"Too many attempts. Try again in {retry_after}s."},
            status_code=429,
        )

    if verify_superadmin_credentials(phone, pin):
        login_rate_limiter.reset(client_ip, phone)
        response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
        _set_session_cookie(response, None, role="superadmin")
        return response

    query = select(Studio).where(Studio.owner_phone == phone)
    if studio_slug.strip():
        query = query.where(Studio.slug == studio_slug.strip().lower())
    candidates = db.scalars(query).all()

    matched_studio: Studio | None = None
    for candidate in candidates:
        if verify_pin(pin.strip(), candidate.pin_hash):
            matched_studio = candidate
            break

    if matched_studio is None:
        login_rate_limiter.record_failure(client_ip, phone)
        return _render(
            request,
            "login.html",
            {"studio": None, "error": "Invalid phone number or PIN."},
            status_code=401,
        )

    if not matched_studio.is_active:
        return _render(
            request,
            "login.html",
            {
                "studio": None,
                "error": "This studio is currently paused. Please contact support to reactivate.",
            },
            status_code=403,
        )

    login_rate_limiter.reset(client_ip, phone)
    matched_studio.last_active_at = datetime.now(timezone.utc)
    db.commit()
    response = RedirectResponse(url="/teacher", status_code=status.HTTP_303_SEE_OTHER)
    _set_session_cookie(response, matched_studio.id, role="admin")
    return response


@app.post("/logout")
def logout_submit(request: Request, csrf_token: str = Form("")):
    _verify_csrf(request, csrf_token)
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(SESSION_COOKIE)
    return response


# ---------------------------------------------------------------------------
# Teacher Mode: Roll Call & Invites
# ---------------------------------------------------------------------------


@app.get("/teacher", response_class=HTMLResponse)
def teacher_dashboard(
    request: Request,
    batch_id: int | None = None,
    session_date: str | None = None,
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    batches = db.scalars(
        select(Batch)
        .options(joinedload(Batch.location))
        .where(Batch.studio_id == studio.id, Batch.is_active.is_(True))
        .order_by(Batch.name)
    ).all()

    selected_batch = next((b for b in batches if b.id == batch_id), batches[0] if batches else None)
    try:
        active_date = date.fromisoformat(session_date) if session_date else date.today()
    except ValueError:
        active_date = date.today()

    roster: list[dict] = []
    if selected_batch is not None:
        enrollments = db.scalars(
            select(Enrollment)
            .options(joinedload(Enrollment.student), joinedload(Enrollment.batch))
            .where(
                Enrollment.studio_id == studio.id,
                Enrollment.batch_id == selected_batch.id,
                Enrollment.status == "active",
            )
        ).all()

        access_rows = db.scalars(
            select(ParentAccess).where(ParentAccess.studio_id == studio.id)
        ).all()
        token_by_phone = {pa.parent_phone: pa.magic_token for pa in access_rows}

        for enrollment in enrollments:
            att_rows, billing = _compute_enrollment_billing(db, studio, enrollment)
            today_att = next((a for a in att_rows if a.session_date == active_date), None)
            today_status = today_att.status if today_att else ""
            token = token_by_phone.get(enrollment.student.parent_phone)
            portal_url = str(request.base_url).rstrip("/") + f"/p/{token}" if token else ""
            wa_text = quote(f"Hi! View {enrollment.student.name}'s attendance & fees at {studio.studio_name}: {portal_url}")
            roster.append(
                {
                    "enrollment": enrollment,
                    "student": enrollment.student,
                    "today_status": today_status,
                    "billing": billing,
                    "portal_url": portal_url,
                    "whatsapp_url": f"https://wa.me/91{enrollment.student.parent_phone}?text={wa_text}" if portal_url else "",
                    "nudges": _build_student_nudges(studio, enrollment, billing, today_status=today_status),
                }
            )

    updates_contacts = []
    if studio.enable_updates_list:
        updates_contacts = db.scalars(
            select(UpdatesContact)
            .where(UpdatesContact.studio_id == studio.id, UpdatesContact.is_active.is_(True))
            .order_by(UpdatesContact.name)
        ).all()

    return _render(
        request,
        "teacher.html",
        {
            "studio": studio,
            "active_nav": "teacher",
            "batches": batches,
            "selected_batch": selected_batch,
            "active_date": active_date.isoformat(),
            "roster": roster,
            "updates_contacts": updates_contacts,
        },
    )


@app.post("/teacher/attendance")
def mark_attendance(
    request: Request,
    csrf_token: str = Form(""),
    enrollment_id: int = Form(...),
    session_date: str = Form(...),
    attendance_status: str = Form(...),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    enrollment = db.scalars(
        select(Enrollment).where(
            Enrollment.id == enrollment_id,
            Enrollment.studio_id == studio.id,
        )
    ).first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found.")

    parsed_date = date.fromisoformat(session_date)
    cleaned_status = attendance_status if attendance_status in {"present", "absent", "history_present"} else "present"

    existing = db.scalars(
        select(Attendance).where(
            Attendance.studio_id == studio.id,
            Attendance.enrollment_id == enrollment.id,
            Attendance.session_date == parsed_date,
        )
    ).first()

    if existing:
        existing.status = cleaned_status
    else:
        db.add(
            Attendance(
                studio_id=studio.id,
                enrollment_id=enrollment.id,
                student_id=enrollment.student_id,
                batch_id=enrollment.batch_id,
                session_date=parsed_date,
                status=cleaned_status,
            )
        )
    studio.last_active_at = datetime.now(timezone.utc)
    db.commit()

    return RedirectResponse(
        url=f"/teacher?batch_id={enrollment.batch_id}&session_date={parsed_date.isoformat()}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


# ---------------------------------------------------------------------------
# Admin Mode: Fees, Directory, Settings
# ---------------------------------------------------------------------------


@app.get("/admin/fees", response_class=HTMLResponse)
def admin_fees(
    request: Request,
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    enrollments = db.scalars(
        select(Enrollment)
        .options(joinedload(Enrollment.student), joinedload(Enrollment.batch))
        .where(Enrollment.studio_id == studio.id, Enrollment.status == "active")
    ).all()

    claimed_list = db.scalars(
        select(Payment)
        .options(joinedload(Payment.enrollment).joinedload(Enrollment.student), joinedload(Payment.enrollment).joinedload(Enrollment.batch))
        .where(Payment.studio_id == studio.id, Payment.status == "claimed")
        .order_by(Payment.created_at.desc())
    ).all()

    fee_rows: list[dict] = []
    total_pending = 0
    for enrollment in enrollments:
        _, billing = _compute_enrollment_billing(db, studio, enrollment)
        total_pending += billing.total_due_with_addons

        fee_rows.append(
            {
                "enrollment": enrollment,
                "billing": billing,
                "nudges": _build_student_nudges(studio, enrollment, billing),
            }
        )

    confirmed_total = sum(
        p.amount
        for p in db.scalars(
            select(Payment).where(Payment.studio_id == studio.id, Payment.status == "confirmed")
        ).all()
    )

    return _render(
        request,
        "admin_fees.html",
        {
            "studio": studio,
            "active_nav": "fees",
            "claimed_payments": claimed_list,
            "fee_rows": fee_rows,
            "total_pending": total_pending,
            "confirmed_total": confirmed_total,
        },
    )


@app.post("/admin/payments/record")
def admin_record_payment(
    request: Request,
    csrf_token: str = Form(""),
    enrollment_id: int = Form(...),
    amount: int = Form(...),
    sessions_covered: int = Form(...),
    payment_method: str = Form("upi"),
    reference_note: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    enrollment = db.scalars(
        select(Enrollment).where(
            Enrollment.id == enrollment_id,
            Enrollment.studio_id == studio.id,
        )
    ).first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found.")

    db.add(
        Payment(
            studio_id=studio.id,
            enrollment_id=enrollment.id,
            student_id=enrollment.student_id,
            amount=max(0, amount),
            sessions_covered=max(0, sessions_covered),
            status="confirmed",
            payment_method=payment_method.strip() or "upi",
            reference_note=reference_note.strip(),
            confirmed_at=datetime.now(timezone.utc),
        )
    )
    db.commit()
    response = RedirectResponse(url="/admin/fees", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, "Payment recorded and confirmed.")
    return response


@app.post("/admin/payments/{payment_id}/confirm")
def admin_confirm_payment(
    payment_id: int,
    request: Request,
    csrf_token: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    payment = db.scalars(
        select(Payment).where(Payment.id == payment_id, Payment.studio_id == studio.id)
    ).first()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found.")
    payment.status = "confirmed"
    payment.confirmed_at = datetime.now(timezone.utc)
    db.commit()
    response = RedirectResponse(url="/admin/fees", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, "Payment confirmed.")
    return response


@app.post("/admin/payments/{payment_id}/reject")
def admin_reject_payment(
    payment_id: int,
    request: Request,
    csrf_token: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    payment = db.scalars(
        select(Payment).where(Payment.id == payment_id, Payment.studio_id == studio.id)
    ).first()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found.")
    payment.status = "rejected"
    db.commit()
    response = RedirectResponse(url="/admin/fees", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, "Claimed payment marked rejected.")
    return response


@app.post("/admin/addons/add")
def admin_add_addon_charge(
    request: Request,
    csrf_token: str = Form(""),
    enrollment_id: int = Form(...),
    title: str = Form(...),
    amount: int = Form(...),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    if not studio.enable_addon_charges:
        raise HTTPException(status_code=404, detail="Add-on charges are disabled.")
    enrollment = db.scalars(
        select(Enrollment).where(Enrollment.id == enrollment_id, Enrollment.studio_id == studio.id)
    ).first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found.")
    cleaned_title = title.strip()
    if not cleaned_title or amount <= 0:
        response = RedirectResponse(url="/admin/fees", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(response, "Enter a valid charge title and positive amount.", kind="error")
        return response
    db.add(
        AddonCharge(
            studio_id=studio.id,
            enrollment_id=enrollment.id,
            student_id=enrollment.student_id,
            title=cleaned_title,
            amount=amount,
            status="pending",
        )
    )
    db.commit()
    response = RedirectResponse(url="/admin/fees", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Added '{cleaned_title}' charge.")
    return response


@app.post("/admin/addons/{addon_id}/paid")
def admin_mark_addon_paid(
    addon_id: int,
    request: Request,
    csrf_token: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    if not studio.enable_addon_charges:
        raise HTTPException(status_code=404, detail="Add-on charges are disabled.")
    addon = db.scalars(
        select(AddonCharge).where(AddonCharge.id == addon_id, AddonCharge.studio_id == studio.id)
    ).first()
    if not addon:
        raise HTTPException(status_code=404, detail="Charge not found.")
    addon.status = "paid"
    db.commit()
    response = RedirectResponse(url="/admin/fees", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Marked '{addon.title}' as paid.")
    return response


@app.get("/admin/directory", response_class=HTMLResponse)
def admin_directory(
    request: Request,
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    locations = db.scalars(
        select(Location).where(Location.studio_id == studio.id).order_by(Location.name)
    ).all()
    batches = db.scalars(
        select(Batch)
        .options(joinedload(Batch.location))
        .where(Batch.studio_id == studio.id)
        .order_by(Batch.name)
    ).all()
    enrollments = db.scalars(
        select(Enrollment)
        .options(joinedload(Enrollment.student), joinedload(Enrollment.batch))
        .where(Enrollment.studio_id == studio.id)
        .order_by(Enrollment.id.desc())
    ).all()

    access_rows = db.scalars(
        select(ParentAccess).where(ParentAccess.studio_id == studio.id)
    ).all()
    token_by_phone = {pa.parent_phone: pa.magic_token for pa in access_rows}

    directory_rows = []
    for enrollment in enrollments:
        _, billing = _compute_enrollment_billing(db, studio, enrollment)
        directory_rows.append(
            {
                "enrollment": enrollment,
                "billing": billing,
                "magic_token": token_by_phone.get(enrollment.student.parent_phone, ""),
            }
        )

    is_capped, active_student_count, max_students = _check_student_cap(db, studio)

    return _render(
        request,
        "admin_directory.html",
        {
            "studio": studio,
            "active_nav": "directory",
            "locations": locations,
            "batches": batches,
            "directory_rows": directory_rows,
            "is_capped": is_capped,
            "active_student_count": active_student_count,
            "max_students": max_students,
            "upgrade_wa_url": _build_upgrade_wa_url(studio),
        },
    )


@app.post("/admin/locations")
def admin_add_location(
    request: Request,
    csrf_token: str = Form(""),
    name: str = Form(...),
    address: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    cleaned = name.strip()
    if cleaned:
        db.add(Location(studio_id=studio.id, name=cleaned, address=address.strip()))
        db.commit()
    response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Location '{cleaned}' added.")
    return response


@app.post("/admin/batches")
def admin_add_batch(
    request: Request,
    csrf_token: str = Form(""),
    name: str = Form(...),
    location_id: str = Form(""),
    days_of_week: str = Form(...),
    start_time: str = Form(...),
    end_time: str = Form(...),
    billing_mode: str = Form(""),
    pack_expiry_days: str = Form(""),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    is_capped, _, cap = _check_student_cap(db, studio)
    if is_capped:
        response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(
            response,
            f"You've reached your {studio.plan_tier.title()} plan limit of {cap} active {get_labels(studio)['students'].lower()}. Upgrade to Pro to add more.",
            kind="error",
        )
        return response
    try:
        days_norm = normalize_days(days_of_week)
        start_norm, end_norm = validate_time_range(start_time, end_time)
        existing_batches = db.scalars(
            select(Batch).options(joinedload(Batch.location)).where(Batch.studio_id == studio.id)
        ).all()
        validate_teacher_batch_no_overlap(days_norm, start_norm, end_norm, existing_batches)

        loc_id = int(location_id) if location_id.strip().isdigit() else None
        if loc_id is not None:
            loc = db.scalars(
                select(Location).where(Location.id == loc_id, Location.studio_id == studio.id)
            ).first()
            if not loc:
                loc_id = None

        batch_mode = billing_mode.strip() if billing_mode.strip() in VALID_BILLING_MODES else None
        batch_expiry = int(pack_expiry_days) if pack_expiry_days.strip().isdigit() and int(pack_expiry_days) > 0 else None

        db.add(
            Batch(
                studio_id=studio.id,
                location_id=loc_id,
                name=name.strip(),
                days_of_week=days_norm,
                start_time=start_norm,
                end_time=end_norm,
                billing_mode=batch_mode,
                pack_expiry_days=batch_expiry,
            )
        )
        db.commit()
        response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(response, f"Batch '{name.strip()}' added.")
        return response
    except ValueError as exc:
        response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(response, str(exc), kind="error")
        return response


@app.post("/admin/students")
def admin_add_student(
    request: Request,
    csrf_token: str = Form(""),
    name: str = Form(...),
    parent_name: str = Form(""),
    parent_phone: str = Form(...),
    batch_id: int = Form(...),
    first_month_paid: str | None = Form(None),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    is_capped, _, cap = _check_student_cap(db, studio)
    if is_capped:
        response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(
            response,
            f"You've reached your {studio.plan_tier.title()} plan limit of {cap} active {get_labels(studio)['students'].lower()}. Upgrade to Pro to add more.",
            kind="error",
        )
        return response
    try:
        phone = validate_phone(parent_phone)
        batch = db.scalars(
            select(Batch).where(Batch.id == batch_id, Batch.studio_id == studio.id)
        ).first()
        if not batch:
            raise ValueError("Selected batch was not found in this studio.")

        student = Student(
            studio_id=studio.id,
            name=name.strip(),
            parent_name=parent_name.strip() or name.strip(),
            parent_phone=phone,
        )
        db.add(student)
        db.flush()

        enrollment = Enrollment(
            studio_id=studio.id,
            student_id=student.id,
            batch_id=batch.id,
            joined_on=date.today(),
        )
        db.add(enrollment)
        db.flush()

        if _parse_checkbox(first_month_paid):
            spc, fee = get_effective_plan(enrollment, batch, studio)
            mode, _ = get_effective_billing_mode(enrollment, batch, studio)
            db.add(
                Payment(
                    studio_id=studio.id,
                    enrollment_id=enrollment.id,
                    student_id=student.id,
                    amount=fee,
                    sessions_covered=1 if mode == "monthly" else spc,
                    status="confirmed",
                    payment_method="cash",
                    reference_note="First month paid on enrollment",
                    confirmed_at=datetime.now(timezone.utc),
                )
            )

        existing_pa = db.scalars(
            select(ParentAccess).where(
                ParentAccess.studio_id == studio.id,
                ParentAccess.parent_phone == phone,
            )
        ).first()
        if not existing_pa:
            db.add(
                ParentAccess(
                    studio_id=studio.id,
                    parent_phone=phone,
                    parent_name=student.parent_name,
                    code_hash=hash_pin(generate_family_code()),
                    magic_token=generate_magic_token(),
                )
            )

        existing_upd = db.scalars(
            select(UpdatesContact).where(
                UpdatesContact.studio_id == studio.id,
                UpdatesContact.phone == phone,
            )
        ).first()
        if not existing_upd:
            db.add(
                UpdatesContact(
                    studio_id=studio.id,
                    name=student.parent_name,
                    phone=phone,
                    source="directory",
                )
            )

        db.commit()
        response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(response, f"Added {student.name} to {batch.name}.")
        return response
    except ValueError as exc:
        response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(response, str(exc), kind="error")
        return response


@app.get("/admin/settings", response_class=HTMLResponse)
def admin_settings_page(
    request: Request,
    studio: Studio = Depends(get_current_studio),
):
    return _render(
        request,
        "admin_settings.html",
        {
            "studio": studio,
            "active_nav": "settings",
            "curated_palettes": CURATED_PALETTES,
            "suggested_palettes": _logo_suggestions_for_studio(studio),
        },
    )


@app.post("/admin/settings")
async def admin_settings_save(
    request: Request,
    csrf_token: str = Form(""),
    studio_name: str = Form(...),
    business_category: str = Form("art_classes"),
    tagline: str = Form(""),
    audience_mode: str = Form("kids_parents"),
    currency_symbol: str = Form("₹"),
    default_billing_mode: str = Form("session_cycle"),
    default_sessions_per_cycle: int = Form(8),
    default_cycle_fee: int = Form(2000),
    default_pack_expiry_days: str = Form(""),
    upi_id: str = Form(""),
    upi_payee_name: str = Form(""),
    payment_note: str = Form(""),
    accent_color: str = Form("#b47b16"),
    remove_logo: str | None = Form(None),
    show_public_page: str | None = Form(None),
    enable_multi_location: str | None = Form(None),
    enable_enquiries: str | None = Form(None),
    enable_trials: str | None = Form(None),
    enable_portal: str | None = Form(None),
    enable_upi_qr: str | None = Form(None),
    enable_updates_list: str | None = Form(None),
    enable_whatsapp_nudges: str | None = Form(None),
    enable_addon_charges: str | None = Form(None),
    logo: UploadFile | None = File(None),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    is_capped, _, cap = _check_student_cap(db, studio)
    if is_capped:
        response = RedirectResponse(url="/admin/directory", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(
            response,
            f"You've reached your {studio.plan_tier.title()} plan limit of {cap} active {get_labels(studio)['students'].lower()}. Upgrade to Pro to add more.",
            kind="error",
        )
        return response
    try:
        if _parse_checkbox(remove_logo):
            studio.logo_data_url = None
        elif logo is not None and logo.filename:
            raw = await logo.read()
            if raw:
                logo_data_url, _ = process_logo_upload(raw)
                studio.logo_data_url = logo_data_url

        studio.studio_name = studio_name.strip() or studio.studio_name
        studio.business_category = business_category.strip() or studio.business_category
        studio.tagline = tagline.strip()
        studio.audience_mode = (
            audience_mode if audience_mode in {"kids_parents", "adult_members"} else "kids_parents"
        )
        studio.currency_symbol = (currency_symbol.strip() or "₹")[:10]
        studio.default_billing_mode = (
            default_billing_mode.strip()
            if default_billing_mode.strip() in VALID_BILLING_MODES
            else "session_cycle"
        )
        studio.default_sessions_per_cycle = max(1, default_sessions_per_cycle)
        studio.default_cycle_fee = max(0, default_cycle_fee)
        studio.default_pack_expiry_days = (
            int(default_pack_expiry_days)
            if default_pack_expiry_days.strip().isdigit() and int(default_pack_expiry_days) > 0
            else None
        )
        studio.upi_id = upi_id.strip() or None
        studio.upi_payee_name = upi_payee_name.strip() or studio.studio_name
        studio.payment_note = payment_note.strip() or "Class Fees"
        studio.accent_color = resolve_palette(accent_color)["primary"]
        studio.show_public_page = _parse_checkbox(show_public_page)
        studio.enable_multi_location = _parse_checkbox(enable_multi_location)
        studio.enable_enquiries = _parse_checkbox(enable_enquiries)
        studio.enable_trials = _parse_checkbox(enable_trials)
        studio.enable_portal = _parse_checkbox(enable_portal)
        studio.enable_upi_qr = _parse_checkbox(enable_upi_qr) and bool(studio.upi_id)
        studio.enable_updates_list = _parse_checkbox(enable_updates_list)
        studio.enable_whatsapp_nudges = _parse_checkbox(enable_whatsapp_nudges)
        studio.enable_addon_charges = _parse_checkbox(enable_addon_charges)

        db.commit()
    except ValueError as exc:
        response = RedirectResponse(url="/admin/settings", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(response, str(exc), kind="error")
        return response

    response = RedirectResponse(url="/admin/settings", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, "Studio settings saved.")
    return response


# ---------------------------------------------------------------------------
# Customer Portal (/p/<token>)
# ---------------------------------------------------------------------------


@app.get("/p/{token}", response_class=HTMLResponse)
def customer_portal(
    token: str,
    request: Request,
    db: Session = Depends(get_db),
):
    access = db.scalars(
        select(ParentAccess).where(ParentAccess.magic_token == token, ParentAccess.is_active.is_(True))
    ).first()
    if not access:
        raise HTTPException(status_code=404, detail="Portal link not found.")

    studio = db.get(Studio, access.studio_id)
    if not studio or not studio.enable_portal:
        raise HTTPException(status_code=404, detail="Portal is unavailable.")
    if not studio.is_active:
        return _render(request, "paused.html", {"studio": studio}, status_code=403)

    students = db.scalars(
        select(Student).where(
            Student.studio_id == studio.id,
            Student.parent_phone == access.parent_phone,
            Student.is_active.is_(True),
        )
    ).all()
    student_ids = [s.id for s in students]

    enrollments = (
        db.scalars(
            select(Enrollment)
            .options(joinedload(Enrollment.student), joinedload(Enrollment.batch))
            .where(
                Enrollment.studio_id == studio.id,
                Enrollment.student_id.in_(student_ids),
                Enrollment.status == "active",
            )
        ).all()
        if student_ids
        else []
    )

    cards = []
    for enrollment in enrollments:
        att_rows, billing = _compute_enrollment_billing(db, studio, enrollment)
        attended_dates = sorted(
            [a.session_date for a in att_rows if a.status in {"present", "history_present"}],
            reverse=True,
        )

        upi_uri = ""
        qr_uri = ""
        if studio.enable_upi_qr and studio.upi_id and billing.total_due_with_addons > 0:
            upi_uri = build_upi_uri(
                studio.upi_id,
                studio.upi_payee_name or studio.studio_name,
                billing.total_due_with_addons,
                f"{studio.payment_note} - {enrollment.student.name}",
            )
            qr_uri = generate_upi_qr_data_uri(upi_uri)

        cards.append(
            {
                "enrollment": enrollment,
                "billing": billing,
                "attended_dates": attended_dates,
                "upi_uri": upi_uri,
                "qr_uri": qr_uri,
            }
        )

    session_data = _get_session_data(request)
    is_owner_preview = bool(session_data and session_data.get("studio_id") == studio.id)

    return _render(
        request,
        "portal.html",
        {
            "studio": studio,
            "access": access,
            "cards": cards,
            "token": token,
            "is_owner_preview": is_owner_preview,
        },
    )


@app.post("/p/{token}/claim")
def portal_claim_payment(
    token: str,
    request: Request,
    csrf_token: str = Form(""),
    enrollment_id: int = Form(...),
    reference_note: str = Form(""),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    access = db.scalars(
        select(ParentAccess).where(ParentAccess.magic_token == token, ParentAccess.is_active.is_(True))
    ).first()
    if not access:
        raise HTTPException(status_code=404, detail="Portal link not found.")

    studio = db.get(Studio, access.studio_id)
    if not studio or not studio.enable_portal:
        raise HTTPException(status_code=404, detail="Portal is unavailable.")

    enrollment = db.scalars(
        select(Enrollment)
        .options(joinedload(Enrollment.student), joinedload(Enrollment.batch))
        .where(
            Enrollment.id == enrollment_id,
            Enrollment.studio_id == studio.id,
        )
    ).first()
    if not enrollment or enrollment.student.parent_phone != access.parent_phone:
        raise HTTPException(status_code=404, detail="Enrollment not found.")

    _, billing = _compute_enrollment_billing(db, studio, enrollment)

    if billing.total_due_with_addons > 0:
        db.add(
            Payment(
                studio_id=studio.id,
                enrollment_id=enrollment.id,
                student_id=enrollment.student_id,
                amount=billing.total_due_with_addons,
                sessions_covered=billing.sessions_for_pending_cycles,
                status="claimed",
                payment_method="upi",
                reference_note=reference_note.strip() or "Claimed via Portal",
            )
        )
        db.commit()

    response = RedirectResponse(url=f"/p/{token}", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, "Payment claim submitted for studio confirmation.")
    return response


# ---------------------------------------------------------------------------
# Enquiries & Trials Pipeline (/admin/enquiries)
# ---------------------------------------------------------------------------


@app.get("/admin/enquiries", response_class=HTMLResponse)
def admin_enquiries(
    request: Request,
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    if not studio.enable_enquiries:
        raise HTTPException(status_code=404, detail="Enquiries feature is disabled.")

    enquiries = db.scalars(
        select(Enquiry)
        .options(joinedload(Enquiry.batch))
        .where(Enquiry.studio_id == studio.id)
        .order_by(Enquiry.created_at.desc())
    ).all()
    batches = db.scalars(
        select(Batch).where(Batch.studio_id == studio.id, Batch.is_active.is_(True)).order_by(Batch.name)
    ).all()

    allowed_statuses = (
        ["new", "trial_scheduled", "trial_done", "enrolled", "closed"]
        if studio.enable_trials
        else ["new", "enrolled", "closed"]
    )
    rows = []
    for enq in enquiries:
        trial_wa_url = ""
        if studio.enable_whatsapp_nudges and studio.enable_trials and enq.status in {"new", "trial_scheduled", "trial_done"}:
            trial_wa_url = _build_wa_url(
                enq.phone,
                f"Hi {enq.name}! Following up on your trial class enquiry at {studio.studio_name}. Would you like to confirm a slot?",
            )
        rows.append({"enquiry": enq, "trial_wa_url": trial_wa_url})

    is_capped, active_student_count, max_students = _check_student_cap(db, studio)

    return _render(
        request,
        "admin_enquiries.html",
        {
            "studio": studio,
            "active_nav": "enquiries",
            "enquiry_rows": rows,
            "batches": batches,
            "allowed_statuses": allowed_statuses,
            "is_capped": is_capped,
            "active_student_count": active_student_count,
            "max_students": max_students,
            "upgrade_wa_url": _build_upgrade_wa_url(studio),
        },
    )


@app.post("/admin/enquiries/{enquiry_id}/status")
def admin_update_enquiry_status(
    enquiry_id: int,
    request: Request,
    csrf_token: str = Form(""),
    new_status: str = Form(...),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    if not studio.enable_enquiries:
        raise HTTPException(status_code=404, detail="Enquiries feature is disabled.")
    is_capped, _, cap = _check_student_cap(db, studio)
    if is_capped:
        response = RedirectResponse(url="/admin/enquiries", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(
            response,
            f"You've reached your {studio.plan_tier.title()} plan limit of {cap} active {get_labels(studio)['students'].lower()}. Upgrade to Pro to convert more.",
            kind="error",
        )
        return response
    enq = db.scalars(
        select(Enquiry).where(Enquiry.id == enquiry_id, Enquiry.studio_id == studio.id)
    ).first()
    if not enq:
        raise HTTPException(status_code=404, detail="Enquiry not found.")

    allowed = (
        {"new", "trial_scheduled", "trial_done", "enrolled", "closed"}
        if studio.enable_trials
        else {"new", "enrolled", "closed"}
    )
    if new_status in allowed:
        enq.status = new_status
        db.commit()
    return RedirectResponse(url="/admin/enquiries", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/enquiries/{enquiry_id}/convert")
def admin_convert_enquiry(
    enquiry_id: int,
    request: Request,
    csrf_token: str = Form(""),
    batch_id: int = Form(...),
    studio: Studio = Depends(get_current_studio),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    if not studio.enable_enquiries:
        raise HTTPException(status_code=404, detail="Enquiries feature is disabled.")
    is_capped, _, cap = _check_student_cap(db, studio)
    if is_capped:
        response = RedirectResponse(url="/admin/enquiries", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(
            response,
            f"You've reached your {studio.plan_tier.title()} plan limit of {cap} active {get_labels(studio)['students'].lower()}. Upgrade to Pro to convert more.",
            kind="error",
        )
        return response
    enq = db.scalars(
        select(Enquiry).where(Enquiry.id == enquiry_id, Enquiry.studio_id == studio.id)
    ).first()
    if not enq:
        raise HTTPException(status_code=404, detail="Enquiry not found.")

    batch = db.scalars(
        select(Batch).where(Batch.id == batch_id, Batch.studio_id == studio.id)
    ).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found.")

    student = Student(
        studio_id=studio.id,
        name=enq.name,
        parent_name=enq.name,
        parent_phone=enq.phone,
        notes=enq.notes,
    )
    db.add(student)
    db.flush()

    db.add(
        Enrollment(
            studio_id=studio.id,
            student_id=student.id,
            batch_id=batch.id,
            joined_on=date.today(),
            pack_purchased_on=date.today(),
        )
    )

    if not db.scalars(
        select(ParentAccess).where(
            ParentAccess.studio_id == studio.id,
            ParentAccess.parent_phone == enq.phone,
        )
    ).first():
        db.add(
            ParentAccess(
                studio_id=studio.id,
                parent_phone=enq.phone,
                parent_name=enq.name,
                code_hash=hash_pin(generate_family_code()),
                magic_token=generate_magic_token(),
            )
        )

    if not db.scalars(
        select(UpdatesContact).where(
            UpdatesContact.studio_id == studio.id,
            UpdatesContact.phone == enq.phone,
        )
    ).first():
        db.add(
            UpdatesContact(
                studio_id=studio.id,
                name=enq.name,
                phone=enq.phone,
                source="enquiry",
            )
        )

    enq.status = "enrolled"
    db.commit()

    response = RedirectResponse(url="/admin/enquiries", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Converted {enq.name} to {batch.name}.")
    return response


# ---------------------------------------------------------------------------
# Public Link-in-Bio (/s/<slug>)
# ---------------------------------------------------------------------------


@app.get("/s/{slug}", response_class=HTMLResponse)
def public_studio_page(
    slug: str,
    request: Request,
    submitted: int = 0,
    db: Session = Depends(get_db),
):
    studio = db.scalars(
        select(Studio).where(Studio.slug == slug.strip().lower(), Studio.is_active.is_(True))
    ).first()
    if not studio or not studio.show_public_page:
        raise HTTPException(status_code=404, detail="Studio page not found.")

    batches = db.scalars(
        select(Batch)
        .options(joinedload(Batch.location))
        .where(Batch.studio_id == studio.id, Batch.is_active.is_(True))
        .order_by(Batch.name)
    ).all()

    return _render(
        request,
        "public_studio.html",
        {
            "studio": studio,
            "batches": batches,
            "submitted": bool(submitted),
        },
    )


@app.post("/s/{slug}/enquire")
def public_studio_enquire(
    slug: str,
    request: Request,
    csrf_token: str = Form(""),
    name: str = Form(...),
    phone: str = Form(...),
    batch_id: str = Form(""),
    notes: str = Form(""),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    studio = db.scalars(
        select(Studio).where(Studio.slug == slug.strip().lower(), Studio.is_active.is_(True))
    ).first()
    if not studio or not studio.show_public_page or not studio.enable_enquiries:
        raise HTTPException(status_code=404, detail="Enquiries are unavailable.")

    try:
        cleaned_phone = validate_phone(phone)
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Please enter your name.")
        b_id = int(batch_id) if batch_id.strip().isdigit() else None
        if b_id is not None:
            if not db.scalars(
                select(Batch.id).where(Batch.id == b_id, Batch.studio_id == studio.id)
            ).first():
                b_id = None

        db.add(
            Enquiry(
                studio_id=studio.id,
                name=cleaned_name,
                phone=cleaned_phone,
                batch_id=b_id,
                status="new",
                notes=notes.strip(),
            )
        )
        if studio.enable_updates_list and not db.scalars(
            select(UpdatesContact.id).where(
                UpdatesContact.studio_id == studio.id,
                UpdatesContact.phone == cleaned_phone,
            )
        ).first():
            db.add(
                UpdatesContact(
                    studio_id=studio.id,
                    name=cleaned_name,
                    phone=cleaned_phone,
                    source="enquiry",
                )
            )
        db.commit()
    except ValueError as exc:
        response = RedirectResponse(url=f"/s/{slug}", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(response, str(exc), kind="error")
        return response

    return RedirectResponse(url=f"/s/{slug}?submitted=1", status_code=status.HTTP_303_SEE_OTHER)


# ---------------------------------------------------------------------------
# Stealth Privacy-First Super Admin (/superadmin)
# ---------------------------------------------------------------------------


_CATEGORY_LABELS = {
    "art_classes": "Art & Craft Classes",
    "music_dance": "Music & Dance",
    "yoga_fitness": "Yoga & Fitness",
    "tuition": "Tuition & Coaching",
    "sports": "Sports Academy",
    "other": "Other",
}


def _human_category(raw: str) -> str:
    return _CATEGORY_LABELS.get((raw or "").strip(), (raw or "Other").replace("_", " ").title())


@app.get("/superadmin", response_class=HTMLResponse)
def superadmin_dashboard(
    request: Request,
    q: str = "",
    filter: str = "",
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    cutoff_7d = now - timedelta(days=7)
    cutoff_30d = date.today() - timedelta(days=30)

    all_studios = db.scalars(select(Studio).order_by(Studio.created_at.desc())).all()

    batch_counts = dict(
        db.execute(select(Batch.studio_id, func.count(Batch.id)).group_by(Batch.studio_id)).all()
    )
    student_counts = dict(
        db.execute(
            select(Student.studio_id, func.count(Student.id))
            .where(Student.is_active.is_(True))
            .group_by(Student.studio_id)
        ).all()
    )
    att_30d_counts = dict(
        db.execute(
            select(Attendance.studio_id, func.count(Attendance.id))
            .where(Attendance.session_date >= cutoff_30d)
            .group_by(Attendance.studio_id)
        ).all()
    )
    payment_counts = dict(
        db.execute(
            select(Payment.studio_id, func.count(Payment.id))
            .where(Payment.status == "confirmed")
            .group_by(Payment.studio_id)
        ).all()
    )

    def _aware(dt: datetime | None) -> datetime | None:
        if dt is None:
            return None
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

    total_studios = len(all_studios)
    new_7d = sum(1 for s in all_studios if (_aware(s.created_at) or now) >= cutoff_7d)
    active_7d = sum(
        1 for s in all_studios if s.last_active_at and _aware(s.last_active_at) >= cutoff_7d
    )
    total_active_students = sum(student_counts.values())
    tier_counts = {
        "free": sum(1 for s in all_studios if s.plan_tier == "free"),
        "beta": sum(1 for s in all_studios if s.plan_tier == "beta"),
        "pro": sum(1 for s in all_studios if s.plan_tier == "pro"),
    }

    search = q.strip().lower()
    active_filter = filter.strip().lower()
    filtered_studios = [
        s
        for s in all_studios
        if (
            not search
            or search in s.studio_name.lower()
            or search in s.slug.lower()
            or search in s.business_category.lower()
            or search in _human_category(s.business_category).lower()
            or search in s.owner_phone.lower()
        )
        and (
            not active_filter
            or (active_filter == "paused" and not s.is_active)
            or (active_filter in {"free", "beta", "pro"} and s.plan_tier == active_filter)
        )
    ]

    rows = []
    for s in filtered_studios:
        rows.append(
            {
                "studio": s,
                "category_label": _human_category(s.business_category),
                "batch_count": batch_counts.get(s.id, 0),
                "student_count": student_counts.get(s.id, 0),
                "att_30d_count": att_30d_counts.get(s.id, 0),
                "confirmed_payments": payment_counts.get(s.id, 0),
                "wa_url": f"https://wa.me/91{s.owner_phone}",
            }
        )

    pending_claims = sorted(
        [s for s in all_studios if s.pro_claim_status == "pending"],
        key=lambda s: _aware(s.pro_claimed_at) or now,
        reverse=True,
    )

    return _render(
        request,
        "superadmin.html",
        {
            "studio": None,
            "q": q,
            "active_filter": active_filter,
            "total_studios": total_studios,
            "new_7d": new_7d,
            "active_7d": active_7d,
            "total_active_students": total_active_students,
            "tier_counts": tier_counts,
            "pending_claims": pending_claims,
            "rows": rows,
        },
    )


@app.post("/superadmin/studios/{studio_id}/plan")
def superadmin_update_plan(
    studio_id: int,
    request: Request,
    csrf_token: str = Form(""),
    plan_tier: str = Form("free"),
    max_students: str = Form(""),
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    target = db.get(Studio, studio_id)
    if not target:
        raise HTTPException(status_code=404, detail="Studio not found.")

    tier = plan_tier.strip().lower()
    if tier not in {"free", "beta", "pro"}:
        tier = "free"
    prev_tier = target.plan_tier
    prev_cap = str(target.max_students) if target.max_students is not None else ""
    target.plan_tier = tier

    cleaned_cap = max_students.strip()
    if tier in {"beta", "pro"} and prev_tier == "free" and cleaned_cap in {"", prev_cap}:
        target.max_students = None
    elif cleaned_cap.isdigit() and int(cleaned_cap) > 0:
        target.max_students = int(cleaned_cap)
    elif tier == "free":
        target.max_students = 15
    else:
        target.max_students = None

    db.commit()
    response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Updated {target.studio_name} to {tier.upper()} plan.")
    return response


@app.post("/superadmin/studios/{studio_id}/toggle-active")
def superadmin_toggle_active(
    studio_id: int,
    request: Request,
    csrf_token: str = Form(""),
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    target = db.get(Studio, studio_id)
    if not target:
        raise HTTPException(status_code=404, detail="Studio not found.")
    target.is_active = not target.is_active
    db.commit()
    state = "reactivated" if target.is_active else "paused"
    response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"{target.studio_name} has been {state}.")
    return response


@app.post("/superadmin/studios/{studio_id}/reset-pin")
def superadmin_reset_pin(
    studio_id: int,
    request: Request,
    csrf_token: str = Form(""),
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    target = db.get(Studio, studio_id)
    if not target:
        raise HTTPException(status_code=404, detail="Studio not found.")
    temp_pin = f"{secrets.randbelow(900000) + 100000}"
    target.pin_hash = hash_pin(temp_pin)
    db.commit()
    response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(
        response,
        f"Temporary PIN for {target.studio_name} ({target.owner_phone}): {temp_pin} (shown once).",
    )
    return response


@app.post("/superadmin/studios/{studio_id}/notes")
def superadmin_save_notes(
    studio_id: int,
    request: Request,
    csrf_token: str = Form(""),
    admin_notes: str = Form(""),
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    target = db.get(Studio, studio_id)
    if not target:
        raise HTTPException(status_code=404, detail="Studio not found.")
    target.admin_notes = admin_notes.strip()
    db.commit()
    response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Saved notes for {target.studio_name}.")
    return response


@app.post("/superadmin/studios/{studio_id}/delete")
def superadmin_delete_studio(
    studio_id: int,
    request: Request,
    csrf_token: str = Form(""),
    confirm_text: str = Form(""),
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    target = db.get(Studio, studio_id)
    if not target:
        raise HTTPException(status_code=404, detail="Studio not found.")
    cleaned = confirm_text.strip()
    if cleaned not in {target.studio_name, target.slug}:
        response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
        _set_flash(
            response,
            f"Delete cancelled: type '{target.studio_name}' or '{target.slug}' to confirm.",
            kind="error",
        )
        return response

    name = target.studio_name
    db.delete(target)
    db.commit()
    response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Deleted studio '{name}'.")
    return response


@app.post("/superadmin/studios/{studio_id}/approve-pro")
def superadmin_approve_pro(
    studio_id: int,
    request: Request,
    csrf_token: str = Form(""),
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    target = db.get(Studio, studio_id)
    if not target:
        raise HTTPException(status_code=404, detail="Studio not found.")
    target.plan_tier = "pro"
    target.max_students = None
    target.pro_claim_status = "approved"
    db.commit()
    response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Approved Pro plan for {target.studio_name}.")
    return response


@app.post("/superadmin/studios/{studio_id}/reject-pro")
def superadmin_reject_pro(
    studio_id: int,
    request: Request,
    csrf_token: str = Form(""),
    _admin: dict = Depends(require_superadmin),
    db: Session = Depends(get_db),
):
    _verify_csrf(request, csrf_token)
    target = db.get(Studio, studio_id)
    if not target:
        raise HTTPException(status_code=404, detail="Studio not found.")
    target.plan_tier = "free"
    target.max_students = 15
    target.pro_claim_status = ""
    target.pro_claim_utr = ""
    target.pro_claimed_at = None
    db.commit()
    response = RedirectResponse(url="/superadmin", status_code=status.HTTP_303_SEE_OTHER)
    _set_flash(response, f"Rejected Pro claim for {target.studio_name}; kept on Free plan.")
    return response
