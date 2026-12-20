"""Dynamic UPI payment URI and QR code image generation."""

import base64
from io import BytesIO
from urllib.parse import urlencode

import qrcode


def build_upi_uri(
    upi_id: str,
    payee_name: str,
    amount: int,
    note: str = "Art Class Fees",
) -> str:
    """Create a standard NPCI UPI deep-link URI for dynamic QR & mobile apps."""
    params = {
        "pa": upi_id.strip(),
        "pn": payee_name.strip() or "Art Classes",
        "am": f"{max(0, amount):.2f}",
        "cu": "INR",
        "tn": note.strip()[:50],
    }
    return f"upi://pay?{urlencode(params)}"


def generate_upi_qr_data_uri(upi_uri: str) -> str:
    """Render a UPI URI as an inline base64 PNG data URI for HTML <img> tags."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(upi_uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#111827", back_color="#ffffff")
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"
