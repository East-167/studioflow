# StudioFlow — Project Handoff

## Overview
**StudioFlow** is a multi-tenant FastAPI + Jinja2 web application for independent class studios (art classes, yoga/fitness, music/dance, tuition, sports) to manage batches, roll-call attendance, session-cycle billing, UPI QR payments, and parent/member portals.

## Completed Milestones
- **Stage 1**: Copied core helpers (`database.py`, `security.py`, `scheduling.py`, `billing.py`, `qr.py`, `styles.css`), linked GitHub repo `East-167/studioflow`, provisioned Neon DB.
- **Stage 2**:
  - Updated `app/database.py` to default to `studioflow.db` for local SQLite while supporting Neon/Render `postgres://` URLs via `psycopg`.
  - Built multi-tenant ORM in `app/models.py` (`Studio` + `studio_id`-scoped `Location`, `Batch`, `Student`, `Enrollment`, `Attendance`, `Payment`, `ParentAccess`, `UpdatesContact`) with per-studio uniqueness constraints and cascade deletes.
  - Added `get_labels(studio)` in `app/labels.py` for `kids_parents` vs `adult_members` terminology.
  - Verified with `tests/test_models_and_isolation.py`.
- **Stage 3**:
  - Built `app/branding.py` with Pillow 192×192 logo resizing/compression, dominant non-neutral color extraction with WCAG contrast checks, 9 curated palettes, and initials badge fallback.
  - Built `app/main.py` and Jinja2 templates (`landing.html`, `signup.html`, `login.html`, `teacher.html`, `admin_fees.html`, `admin_directory.html`, `admin_settings.html`, `portal.html`).
  - Wired dynamic CSS variables (`--primary`, `--primary-dark`, `--primary-soft`, `--on-primary`) and `get_labels(studio)` into `base.html` and `styles.css`.
  - Fixed `/signup` 3-step wizard HTML5 constraint validation (`novalidate` + per-step `validatePanel` and submit-time step jump) so hidden `required` fields in Step 1/2 never silently block submission on Step 3.
  - Verified end-to-end with `tests/test_stage3_e2e.py`.
- **Stage 4**:
  - Added toggleable growth features on `Studio`: `show_public_page`, `enable_trials`, `enable_whatsapp_nudges`, `enable_addon_charges` (plus `default_pack_expiry_days`), wired into `/signup` and `/admin/settings`.
  - Added `Enquiry` and `AddonCharge` models in `app/models.py` and per-batch/enrollment `billing_mode` + `pack_expiry_days`.
  - Implemented `session_pack` (with optional `pack_expiry_days`), `monthly`, and `addon_charges` in `app/billing.py`.
  - Built Public Link-in-Bio (`/s/<slug>` + `/s/<slug>/enquire`), Admin Enquiries & Trials pipeline (`/admin/enquiries` with 1-tap Convert to Student/Member), 1-tap WhatsApp nudges (`wa.me`), and Admin Add-on Charges (`/admin/fees`).
  - Added idempotent startup migrations in `app/migrations.py` (`run_startup_migrations`) wired into `app/main.py` lifespan to safely `ALTER TABLE ... ADD COLUMN` for new Stage 3/4 columns on existing SQLite/PostgreSQL databases.
  - Verified with `tests/test_stage4_features.py` and `tests/test_migrations.py`.
- **Stage 5 (Deployment Prep)**:
  - Added `api/index.py` and `vercel.json` (`builds` + `routes` forwarding `/(.*)` to `api/index.py`).
  - Added `Procfile` and `Dockerfile` for portability to Render, Railway, or AWS.
  - Verified `app/database.py` Neon `sslmode=require` URL normalization, `SECRET_KEY` env var loading in `app/main.py`, and `.gitignore` exclusion of `.env`, `.venv/`, and `*.db`.
- **UI & UX Overhaul**:
  - Modernized `app/static/styles.css` (`#F8FAFC` canvas, `#FFFFFF` cards, `#E2E8F0` borders, uniform 44px form inputs, single-row scrollable `.seg-tabs` pill nav, and `.switch` pill toggles).
  - Removed technical jargon across all templates, streamlined `/signup` (dynamic billing mode fields, 3 key toggles, silent `₹` + `<Studio Name> Fees` defaults), and added `app/static/brand_picker.js` for instant client-side `<canvas>` logo color extraction and live CSS theme preview.
  - Cleaned up QR placement: removed UPI QR from Owner Fees Ledger (`/admin/fees`) and updated `/p/<token>` Portal to show Attendance Cycle dots, Days Attended date chips, an on-demand `Pay` button opening a QR modal (`Pay via UPI` + `I've Paid`), and a `← Back to Teacher` preview bar when viewed by a logged-in studio owner.
  - Fixed Monthly billing display & join-date timing: replaced 8 cycle dots with `Monthly: Current Period Due` / `Monthly: Paid` status pills + attended count, deferred monthly due until first attended class, and added a `First month already paid` toggle on Add Student/Member.
- **Stage 6 (Privacy-First Super Admin & Free 15-Student Cap)**:
  - Added `plan_tier` (`free`/`beta`/`pro`), `max_students` (default `15` on `free`), `last_active_at`, and `admin_notes` on `Studio` with safe `ALTER TABLE` startup migrations.
  - Added stealth env-var Super Admin auth (`SUPERADMIN_PHONE`, `SUPERADMIN_PIN`, `SUPPORT_WHATSAPP`) returning `404` for non-superadmin requests and blocking `SUPERADMIN_PHONE` on `/signup`.
  - Built `/superadmin` KPI dashboard & searchable studios table with quick filter pills (`All · Free · Beta · Pro · Paused`), compact summary rows + `Manage ▾` 3-section drawer (`Plan & Cap`, `Notes`, `Actions` with collapsible `Delete...`), human-readable categories, and aggregate counts only (zero student/parent/enquiry PII).
  - Enforced the 15-student Free cap on `/admin/students` and `/admin/enquiries/{id}/convert` with a 1-tap WhatsApp upgrade CTA.
- **Stage 7 (Step 4 Free vs Pro Plan Selection & Super Admin Approval)**:
  - Added `pro_claim_status`, `pro_claim_utr`, and `pro_claimed_at` on `Studio` with safe `ALTER TABLE` startup migrations.
  - Added `/choose-plan` Step 4 after `/signup` with Free (`₹0`) vs Pro (`PRO_PLAN_PRICE`, default `₹199`) cards (no Beta shown), Free 15-student confirmation modal, dynamic Platform UPI QR (`PLATFORM_UPI_ID` / `PLATFORM_UPI_PAYEE`), and `"I've Paid"` UTR claim submission.
  - Added `"Pro verification pending"` badge + WhatsApp link in `_nav.html` and a **Pending Pro Claims** queue at the top of `/superadmin` with 1-tap **Approve Pro** and **Reject / Keep Free**.
  - Verified full test suite (`20 passed`).

## Running Locally
```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```
Run tests:
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
