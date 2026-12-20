"""Dynamic UI terminology helpers based on a studio's audience mode."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models import Studio

AUDIENCE_LABELS: dict[str, dict[str, str]] = {
    "kids_parents": {
        "student": "Student",
        "students": "Students",
        "parent": "Parent",
        "parents": "Parents",
        "guardian_label": "Parent / Guardian",
        "portal_title": "Parent Portal",
        "enroll_verb": "Enroll",
    },
    "adult_members": {
        "student": "Member",
        "students": "Members",
        "parent": "Client",
        "parents": "Clients",
        "guardian_label": "Contact",
        "portal_title": "Member Portal",
        "enroll_verb": "Join",
    },
}


def get_labels(studio: "Studio | None" = None) -> dict[str, str]:
    """Return UI terminology labels tailored to the studio's audience_mode."""
    mode = getattr(studio, "audience_mode", None) or "kids_parents"
    return dict(AUDIENCE_LABELS.get(mode, AUDIENCE_LABELS["kids_parents"]))
