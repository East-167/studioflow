"""Schedule normalization, formatting, and conflict detection helpers."""

from datetime import datetime
import re

from app.models import Batch

DAY_ORDER = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_DAY_SET = set(DAY_ORDER)
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def normalize_days(days: list[str] | str) -> str:
    """Normalize selected weekday codes into canonical comma-separated order."""
    if isinstance(days, str):
        raw_items = [part.strip().title()[:3] for part in days.split(",") if part.strip()]
    else:
        raw_items = [part.strip().title()[:3] for part in days if part.strip()]

    valid = {item for item in raw_items if item in _DAY_SET}
    if not valid:
        raise ValueError("Please select at least one day of the week.")
    ordered = [day for day in DAY_ORDER if day in valid]
    return ",".join(ordered)


def validate_time_range(start_time: str, end_time: str) -> tuple[str, str]:
    """Validate HH:MM 24-hour times and ensure start_time < end_time."""
    start = (start_time or "").strip()
    end = (end_time or "").strip()
    if not _TIME_RE.match(start) or not _TIME_RE.match(end):
        raise ValueError("Please enter valid start and end times.")
    if start >= end:
        raise ValueError("End time must be after start time.")
    return start, end


def format_time_12h(hhmm: str) -> str:
    """Format '17:30' -> '5:30 PM'."""
    if not _TIME_RE.match(hhmm or ""):
        return hhmm
    dt = datetime.strptime(hhmm, "%H:%M")
    return dt.strftime("%I:%M %p").lstrip("0")


def format_batch_schedule(
    days_of_week: str,
    start_time: str,
    end_time: str,
    fallback: str = "",
) -> str:
    """Build a human-friendly schedule label such as 'Mon, Wed • 5:00 PM – 6:00 PM'."""
    if days_of_week and start_time and end_time:
        days_label = ", ".join(d for d in days_of_week.split(",") if d)
        return f"{days_label} • {format_time_12h(start_time)} – {format_time_12h(end_time)}"
    return fallback or "Schedule not set"


def _days_set(batch: Batch) -> set[str]:
    if not batch.days_of_week:
        return set()
    return {d.strip() for d in batch.days_of_week.split(",") if d.strip()}


def schedules_overlap(
    days_a: str,
    start_a: str,
    end_a: str,
    days_b: str,
    start_b: str,
    end_b: str,
) -> list[str]:
    """Return overlapping day names if two schedules share days and overlap in time."""
    if not (days_a and start_a and end_a and days_b and start_b and end_b):
        return []

    set_a = {d.strip() for d in days_a.split(",") if d.strip()}
    set_b = {d.strip() for d in days_b.split(",") if d.strip()}
    shared_days = [d for d in DAY_ORDER if d in (set_a & set_b)]
    if not shared_days:
        return []

    if start_a < end_b and start_b < end_a:
        return shared_days
    return []


def validate_teacher_batch_no_overlap(
    candidate_days: str,
    candidate_start: str,
    candidate_end: str,
    existing_batches: list[Batch],
    exclude_batch_id: int | None = None,
) -> None:
    """Prevent creating/editing a batch that overlaps another active batch at the same time."""
    for batch in existing_batches:
        if not batch.is_active:
            continue
        if exclude_batch_id is not None and batch.id == exclude_batch_id:
            continue

        shared_days = schedules_overlap(
            candidate_days,
            candidate_start,
            candidate_end,
            batch.days_of_week,
            batch.start_time,
            batch.end_time,
        )
        if shared_days:
            loc_name = batch.location.name if batch.location else "General"
            days_str = ", ".join(shared_days)
            raise ValueError(
                f"Time conflict with '{batch.name}' at {loc_name} "
                f"({days_str} {format_time_12h(batch.start_time)} – {format_time_12h(batch.end_time)}). "
                "You cannot schedule two batches at the same time."
            )


def batches_conflict_same_community_time(b1: Batch, b2: Batch) -> bool:
    """Return True if two batches are in the same community/location at overlapping times."""
    if b1.id == b2.id:
        return False
    if b1.location_id is None or b2.location_id is None:
        return False
    if b1.location_id != b2.location_id:
        return False
    return bool(
        schedules_overlap(
            b1.days_of_week,
            b1.start_time,
            b1.end_time,
            b2.days_of_week,
            b2.start_time,
            b2.end_time,
        )
    )


def validate_student_batches_no_conflict(student_name: str, batches: list[Batch]) -> None:
    """Ensure a child is never enrolled in two batches in the same community at the same time."""
    for i in range(len(batches)):
        for j in range(i + 1, len(batches)):
            b1, b2 = batches[i], batches[j]
            if batches_conflict_same_community_time(b1, b2):
                loc_name = b1.location.name if b1.location else "this community"
                raise ValueError(
                    f"{student_name} cannot be enrolled in both '{b1.name}' and '{b2.name}' "
                    f"because both are at {loc_name} at the same time."
                )
