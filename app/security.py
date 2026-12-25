"""Security helpers: scrypt PIN hashing, CSRF tokens, and login rate limiting."""

from collections import defaultdict
import hashlib
import hmac
import os
import secrets
import time


def hash_pin(pin: str) -> str:
    """Hash a numeric PIN/code using scrypt with a random per-hash salt."""
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(
        pin.encode("utf-8"),
        salt=salt.encode("utf-8"),
        n=16384,
        r=8,
        p=1,
    ).hex()
    return f"scrypt${salt}${digest}"


def verify_pin(pin: str, stored_hash: str) -> bool:
    """Verify a candidate PIN against a stored scrypt hash in constant time."""
    if not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    parts = stored_hash.split("$", 2)
    if len(parts) != 3:
        return False
    _, salt, expected_hex = parts
    candidate_hex = hashlib.scrypt(
        (pin or "").encode("utf-8"),
        salt=salt.encode("utf-8"),
        n=16384,
        r=8,
        p=1,
    ).hex()
    return hmac.compare_digest(candidate_hex, expected_hex)


def validate_pin_format(raw_pin: str, min_len: int = 4, max_len: int = 6) -> str:
    """Validate that a PIN consists of digits within the allowed length."""
    cleaned = (raw_pin or "").strip()
    if not cleaned.isdigit() or not (min_len <= len(cleaned) <= max_len):
        raise ValueError(f"PIN must be {min_len} to {max_len} digits.")
    return cleaned


def generate_family_code() -> str:
    """Generate a random 4-digit access code (1000-9999) for a parent."""
    return f"{secrets.randbelow(9000) + 1000}"


def generate_magic_token() -> str:
    """Generate an unguessable URL-safe token for private parent login links."""
    return secrets.token_urlsafe(24)


def get_superadmin_phone() -> str:
    """Return normalized SUPERADMIN_PHONE from environment, or empty string if unset."""
    raw = (os.getenv("SUPERADMIN_PHONE") or "").strip()
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) > 10 and digits.startswith("91") and len(digits) == 12:
        return digits[2:]
    return digits or raw


def get_support_whatsapp() -> str:
    """Return SUPPORT_WHATSAPP digits from environment, or empty string if unset."""
    raw = (os.getenv("SUPPORT_WHATSAPP") or "").strip()
    return "".join(ch for ch in raw if ch.isdigit())


def verify_superadmin_credentials(phone: str, pin: str) -> bool:
    """Constant-time check against SUPERADMIN_PHONE and SUPERADMIN_PIN env vars."""
    expected_phone = get_superadmin_phone()
    expected_pin = (os.getenv("SUPERADMIN_PIN") or "").strip()
    if not expected_phone or not expected_pin:
        return False
    return hmac.compare_digest(phone or "", expected_phone) and hmac.compare_digest(
        (pin or "").strip(), expected_pin
    )


class LoginRateLimiter:
    """In-memory sliding-window rate limiter to stop brute-force login attempts."""

    def __init__(
        self,
        max_attempts_per_key: int = 8,
        max_attempts_per_ip: int = 20,
        window_seconds: int = 300,
    ) -> None:
        self.max_attempts_per_key = max_attempts_per_key
        self.max_attempts_per_ip = max_attempts_per_ip
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _prune(self, bucket_key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        recent = [ts for ts in self._failures[bucket_key] if ts > cutoff]
        if recent:
            self._failures[bucket_key] = recent
        else:
            self._failures.pop(bucket_key, None)
        return recent

    def check_allowed(self, ip: str, phone: str) -> tuple[bool, int]:
        """Return (is_allowed, retry_after_seconds)."""
        now = time.monotonic()
        ip_recent = self._prune(f"ip:{ip}", now)
        pair_recent = self._prune(f"pair:{ip}:{phone}", now)

        if len(pair_recent) >= self.max_attempts_per_key:
            retry = max(1, int(self.window_seconds - (now - pair_recent[0])))
            return False, retry
        if len(ip_recent) >= self.max_attempts_per_ip:
            retry = max(1, int(self.window_seconds - (now - ip_recent[0])))
            return False, retry
        return True, 0

    def record_failure(self, ip: str, phone: str) -> None:
        now = time.monotonic()
        self._failures[f"ip:{ip}"].append(now)
        self._failures[f"pair:{ip}:{phone}"].append(now)

    def reset(self, ip: str, phone: str) -> None:
        self._failures.pop(f"pair:{ip}:{phone}", None)

    def clear_all(self) -> None:
        self._failures.clear()
