"""Phone normalization and per-batch flexible billing calculations."""

from dataclasses import dataclass, field
from datetime import date, timedelta
import re

from app.models import AddonCharge, Batch, Enrollment, Payment, StudioSettings

VALID_BILLING_MODES = {"session_cycle", "session_pack", "monthly"}


@dataclass
class BillingSummary:
    """Calculated attendance & pending fee breakdown for one student-batch enrollment."""

    sessions_per_cycle: int
    cycle_fee: int
    total_attended: int
    settled_sessions: int
    unpaid_sessions: int
    cycles_due: int
    pending_amount: int
    sessions_for_pending_cycles: int
    display_cycle_sessions: int
    extra_next_cycle_sessions: int
    progress_percent: int
    claimed_payments: list[Payment]
    claimed_amount: int
    billing_mode: str = "session_cycle"
    pack_expiry_days: int | None = None
    pack_sessions_remaining: int = 0
    pack_days_remaining: int | None = None
    pack_expired: bool = False
    addon_charges: list[AddonCharge] = field(default_factory=list)
    addon_pending_amount: int = 0

    @property
    def has_pending_fee(self) -> bool:
        return self.total_due_with_addons > 0

    @property
    def total_due_with_addons(self) -> int:
        return self.pending_amount + self.addon_pending_amount

    @property
    def has_claimed_payment(self) -> bool:
        return len(self.claimed_payments) > 0


# Backward-compatible alias
StudentBillingSummary = BillingSummary


def normalize_phone(raw_phone: str) -> str:
    """Extract a clean 10-digit Indian phone number when possible."""
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) > 10:
        if digits.startswith("91") and len(digits) == 12:
            return digits[2:]
        if digits.startswith("0") and len(digits) == 11:
            return digits[1:]
        return digits[-10:]
    return digits


def validate_phone(raw_phone: str) -> str:
    """Normalize and validate that a phone number has exactly 10 digits."""
    normalized = normalize_phone(raw_phone)
    if len(normalized) != 10:
        raise ValueError("Please enter a valid 10-digit mobile number.")
    return normalized


def get_effective_plan(
    enrollment: Enrollment,
    batch: Batch | None,
    settings: StudioSettings,
) -> tuple[int, int]:
    """Resolve (sessions_per_cycle, cycle_fee) using Enrollment -> Batch -> StudioSettings."""
    sessions = (
        enrollment.sessions_per_cycle
        if enrollment.sessions_per_cycle and enrollment.sessions_per_cycle > 0
        else (
            batch.sessions_per_cycle
            if batch and batch.sessions_per_cycle and batch.sessions_per_cycle > 0
            else settings.default_sessions_per_cycle
        )
    )
    fee = (
        enrollment.cycle_fee
        if enrollment.cycle_fee is not None and enrollment.cycle_fee >= 0
        else (
            batch.cycle_fee
            if batch and batch.cycle_fee is not None and batch.cycle_fee >= 0
            else settings.default_cycle_fee
        )
    )
    return max(1, sessions), max(0, fee)


def get_effective_billing_mode(
    enrollment: Enrollment,
    batch: Batch | None,
    settings: StudioSettings,
) -> tuple[str, int | None]:
    """Resolve (billing_mode, pack_expiry_days) using Enrollment -> Batch -> Studio."""
    raw_mode = (
        getattr(enrollment, "billing_mode", None)
        or (getattr(batch, "billing_mode", None) if batch else None)
        or getattr(settings, "default_billing_mode", "session_cycle")
        or "session_cycle"
    )
    mode = raw_mode if raw_mode in VALID_BILLING_MODES else "session_cycle"

    raw_expiry = (
        getattr(enrollment, "pack_expiry_days", None)
        or (getattr(batch, "pack_expiry_days", None) if batch else None)
        or getattr(settings, "default_pack_expiry_days", None)
    )
    expiry = max(1, int(raw_expiry)) if raw_expiry is not None and int(raw_expiry) > 0 else None
    return mode, expiry


def calculate_enrollment_billing(
    enrollment: Enrollment,
    present_count: int,
    payments: list[Payment],
    settings: StudioSettings,
    history_present_count: int = 0,
    addon_charges: list[AddonCharge] | None = None,
    as_of_date: date | None = None,
) -> BillingSummary:
    """Compute completed cycles/packs/months, pending fees, and addon charges."""
    sessions_per_cycle, cycle_fee = get_effective_plan(enrollment, enrollment.batch, settings)
    billing_mode, pack_expiry_days = get_effective_billing_mode(
        enrollment, enrollment.batch, settings
    )

    billable_total = max(0, enrollment.initial_sessions) + max(0, present_count)
    total_attended = billable_total + max(0, history_present_count)
    settled_sessions = sum(
        p.sessions_covered for p in payments if p.status == "confirmed"
    )
    claimed_payments = [p for p in payments if p.status == "claimed"]
    claimed_amount = sum(p.amount for p in claimed_payments)

    pending_addons = [c for c in (addon_charges or []) if c.status == "pending"]
    addon_pending_amount = sum(c.amount for c in pending_addons)

    today = as_of_date or date.today()
    pack_sessions_remaining = 0
    pack_days_remaining: int | None = None
    pack_expired = False

    if billing_mode == "session_pack":
        if pack_expiry_days is not None:
            start_date = (
                getattr(enrollment, "pack_purchased_on", None)
                or getattr(enrollment, "joined_on", None)
                or today
            )
            expiry_date = start_date + timedelta(days=pack_expiry_days)
            pack_days_remaining = (expiry_date - today).days
            pack_expired = pack_days_remaining < 0

        if settled_sessions > billable_total and not pack_expired:
            pack_sessions_remaining = settled_sessions - billable_total
            unpaid_sessions = 0
            cycles_due = 0
            pending_amount = 0
            sessions_for_pending_cycles = 0
            display_cycle_sessions = min(sessions_per_cycle, pack_sessions_remaining)
            extra_next_cycle_sessions = 0
            progress_percent = min(
                100, round((display_cycle_sessions / sessions_per_cycle) * 100)
            )
        else:
            unpaid_sessions = max(0, billable_total - settled_sessions)
            if settled_sessions == 0 and billable_total == 0:
                cycles_due = 0
            elif pack_expired:
                cycles_due = max(1, (unpaid_sessions + sessions_per_cycle - 1) // sessions_per_cycle)
            else:
                cycles_due = (unpaid_sessions // sessions_per_cycle) + (
                    1 if unpaid_sessions % sessions_per_cycle > 0 or settled_sessions == 0 else 0
                )
            pending_amount = cycles_due * cycle_fee
            sessions_for_pending_cycles = cycles_due * sessions_per_cycle
            display_cycle_sessions = unpaid_sessions % sessions_per_cycle
            extra_next_cycle_sessions = 0
            progress_percent = 100 if cycles_due > 0 else 0

    elif billing_mode == "monthly":
        start_date = getattr(enrollment, "joined_on", None) or today
        months_elapsed = max(
            1, (today.year - start_date.year) * 12 + (today.month - start_date.month) + 1
        )
        confirmed_months = sum(
            1 for p in payments if p.status == "confirmed"
        )
        if billable_total == 0 and not getattr(enrollment, "bill_upfront", False):
            months_due = 0
        else:
            months_due = max(0, months_elapsed - confirmed_months)
        unpaid_sessions = months_due
        cycles_due = months_due
        pending_amount = months_due * cycle_fee
        sessions_for_pending_cycles = months_due
        display_cycle_sessions = 0
        extra_next_cycle_sessions = 0
        progress_percent = 100 if months_due > 0 else 0

    else:
        # Default: session_cycle
        unpaid_sessions = max(0, billable_total - settled_sessions)
        cycles_due = unpaid_sessions // sessions_per_cycle
        pending_amount = cycles_due * cycle_fee
        sessions_for_pending_cycles = cycles_due * sessions_per_cycle

        remainder = unpaid_sessions % sessions_per_cycle
        if cycles_due > 0:
            display_cycle_sessions = sessions_per_cycle
            extra_next_cycle_sessions = remainder
            progress_percent = 100
        else:
            display_cycle_sessions = remainder
            extra_next_cycle_sessions = 0
            progress_percent = min(100, round((remainder / sessions_per_cycle) * 100))

    return BillingSummary(
        sessions_per_cycle=sessions_per_cycle,
        cycle_fee=cycle_fee,
        total_attended=total_attended,
        settled_sessions=settled_sessions,
        unpaid_sessions=unpaid_sessions,
        cycles_due=cycles_due,
        pending_amount=pending_amount,
        sessions_for_pending_cycles=sessions_for_pending_cycles,
        display_cycle_sessions=display_cycle_sessions,
        extra_next_cycle_sessions=extra_next_cycle_sessions,
        progress_percent=progress_percent,
        claimed_payments=claimed_payments,
        claimed_amount=claimed_amount,
        billing_mode=billing_mode,
        pack_expiry_days=pack_expiry_days,
        pack_sessions_remaining=pack_sessions_remaining,
        pack_days_remaining=pack_days_remaining,
        pack_expired=pack_expired,
        addon_charges=pending_addons,
        addon_pending_amount=addon_pending_amount,
    )
