# StudioFlow — Backlog

## Completed
- [x] **Enquiries & Trials Pipeline**: Public link-in-bio & enquiry form (`/s/<slug>`), trial status tracking (`new` → `trial_scheduled` → `trial_done` → `enrolled` / `closed`), and 1-tap conversion to `Student` + `Enrollment` + `UpdatesContact`.
- [x] **Flexible Billing Modes**: `session_cycle`, `session_pack` (with expiry days), `monthly` billing, and optional `AddonCharge` support in `app/billing.py`.

## Upcoming Stages & Enhancements
- [ ] **Neon / Alembic Migrations**: Add Alembic migrations for schema evolution on Neon PostgreSQL.
- [ ] **Role Separation (Teacher vs Admin PIN)**: Optional separate teacher PIN so staff can take roll call without accessing Admin Fees or Settings.
- [ ] **CSV Export & Attendance History**: Export fee ledger and monthly attendance logs per batch.
- [ ] **Production Deployment**: Configure Render/Fly/Railway deployment with `DATABASE_URL` (Neon) and persistent `SECRET_KEY`.
