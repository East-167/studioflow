"""Multi-tenant SQLAlchemy ORM models for StudioFlow."""

from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.labels import get_labels


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Studio(Base):
    """Tenant record representing an independent studio/academy."""

    __tablename__ = "studios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True, nullable=False)
    studio_name: Mapped[str] = mapped_column(String(120), nullable=False)
    business_category: Mapped[str] = mapped_column(String(80), nullable=False, default="art_classes")
    tagline: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    owner_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    pin_hash: Mapped[str] = mapped_column(String(255), nullable=False)

    audience_mode: Mapped[str] = mapped_column(String(30), nullable=False, default="kids_parents")
    currency_symbol: Mapped[str] = mapped_column(String(10), nullable=False, default="₹")
    accent_color: Mapped[str] = mapped_column(String(20), nullable=False, default="#b47b16")
    logo_data_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    default_billing_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default="session_cycle"
    )
    default_sessions_per_cycle: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    default_cycle_fee: Mapped[int] = mapped_column(Integer, nullable=False, default=2000)
    default_pack_expiry_days: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )

    upi_id: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    upi_payee_name: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    payment_note: Mapped[str] = mapped_column(String(120), nullable=False, default="Class Fees")

    show_public_page: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_multi_location: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_enquiries: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_trials: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_portal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_upi_qr: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enable_updates_list: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_whatsapp_nudges: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enable_addon_charges: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    plan_tier: Mapped[str] = mapped_column(String(20), nullable=False, default="free")
    max_students: Mapped[int | None] = mapped_column(Integer, nullable=True, default=15)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    admin_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    pro_claim_status: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    pro_claim_utr: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    pro_claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    locations: Mapped[list["Location"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    batches: Mapped[list["Batch"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    students: Mapped[list["Student"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    enrollments: Mapped[list["Enrollment"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    attendance_records: Mapped[list["Attendance"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    payments: Mapped[list["Payment"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    parent_accesses: Mapped[list["ParentAccess"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    updates_contacts: Mapped[list["UpdatesContact"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    enquiries: Mapped[list["Enquiry"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )
    addon_charges: Mapped[list["AddonCharge"]] = relationship(
        back_populates="studio", cascade="all, delete-orphan"
    )


# Backward-compatible alias used by app/billing.py
StudioSettings = Studio


class Location(Base):
    """Physical studio branch or community venue scoped to a Studio."""

    __tablename__ = "locations"
    __table_args__ = (
        UniqueConstraint("studio_id", "name", name="uq_location_studio_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="locations")
    batches: Mapped[list["Batch"]] = relationship(back_populates="location")


class Batch(Base):
    """Recurring class batch/group scoped to a Studio."""

    __tablename__ = "batches"
    __table_args__ = (
        UniqueConstraint("studio_id", "name", name="uq_batch_studio_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    location_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("locations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    days_of_week: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    start_time: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    end_time: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    sessions_per_cycle: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    cycle_fee: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    billing_mode: Mapped[str | None] = mapped_column(String(30), nullable=True, default=None)
    pack_expiry_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="batches")
    location: Mapped["Location | None"] = relationship(back_populates="batches")
    enrollments: Mapped[list["Enrollment"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )


class Student(Base):
    """Student or Member profile scoped to a Studio."""

    __tablename__ = "students"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    parent_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    parent_phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    age: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="students")
    enrollments: Mapped[list["Enrollment"]] = relationship(
        back_populates="student", cascade="all, delete-orphan"
    )


class Enrollment(Base):
    """Link between a Student and a Batch within a Studio, with optional plan overrides."""

    __tablename__ = "enrollments"
    __table_args__ = (
        UniqueConstraint("studio_id", "student_id", "batch_id", name="uq_enrollment_studio_student_batch"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    student_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    batch_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("batches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sessions_per_cycle: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    cycle_fee: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    billing_mode: Mapped[str | None] = mapped_column(String(30), nullable=True, default=None)
    pack_expiry_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    pack_purchased_on: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    initial_sessions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    joined_on: Mapped[date | None] = mapped_column(Date, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="enrollments")
    student: Mapped["Student"] = relationship(back_populates="enrollments")
    batch: Mapped["Batch"] = relationship(back_populates="enrollments")
    attendance_records: Mapped[list["Attendance"]] = relationship(
        back_populates="enrollment", cascade="all, delete-orphan"
    )
    payments: Mapped[list["Payment"]] = relationship(
        back_populates="enrollment", cascade="all, delete-orphan"
    )


class Attendance(Base):
    """Per-session attendance record scoped to a Studio and Enrollment."""

    __tablename__ = "attendance"
    __table_args__ = (
        UniqueConstraint(
            "studio_id",
            "enrollment_id",
            "session_date",
            name="uq_attendance_studio_enrollment_date",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("enrollments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    student_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    batch_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("batches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="present")
    notes: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="attendance_records")
    enrollment: Mapped["Enrollment"] = relationship(back_populates="attendance_records")


class Payment(Base):
    """Fee payment or claimed payment scoped to a Studio and Enrollment."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("enrollments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    student_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    sessions_covered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="confirmed")
    payment_method: Mapped[str] = mapped_column(String(30), nullable=False, default="upi")
    reference_note: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    paid_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="payments")
    enrollment: Mapped["Enrollment"] = relationship(back_populates="payments")


class ParentAccess(Base):
    """Portal access credentials and magic link for a parent/client within a Studio."""

    __tablename__ = "parent_access"
    __table_args__ = (
        UniqueConstraint("studio_id", "parent_phone", name="uq_parent_access_studio_phone"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    parent_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    magic_token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="parent_accesses")


class UpdatesContact(Base):
    """Broadcast/updates contact list entry scoped to a Studio."""

    __tablename__ = "updates_contacts"
    __table_args__ = (
        UniqueConstraint("studio_id", "phone", name="uq_updates_contact_studio_phone"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="manual")
    notes: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="updates_contacts")


class Enquiry(Base):
    """Lead / trial enquiry scoped to a Studio."""

    __tablename__ = "enquiries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    batch_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("batches.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="new")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="enquiries")
    batch: Mapped["Batch | None"] = relationship()


class AddonCharge(Base):
    """One-off extra charge (kit, costume, drop-in) scoped to a Studio and Enrollment."""

    __tablename__ = "addon_charges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    studio_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("studios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    enrollment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("enrollments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    student_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    studio: Mapped["Studio"] = relationship(back_populates="addon_charges")


__all__ = [
    "AddonCharge",
    "Attendance",
    "Batch",
    "Enquiry",
    "Enrollment",
    "Location",
    "ParentAccess",
    "Payment",
    "Studio",
    "StudioSettings",
    "Student",
    "UpdatesContact",
    "get_labels",
]
