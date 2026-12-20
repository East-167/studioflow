"""Logo processing (192x192 PNG/WebP/JPG), dominant color extraction, and curated palettes."""

import base64
import colorsys
from io import BytesIO
import re

from PIL import Image, ImageOps

ALLOWED_IMAGE_FORMATS = {"PNG", "JPEG", "WEBP"}
LOGO_SIZE = (192, 192)
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

CURATED_PALETTES: list[dict[str, str]] = [
    {
        "key": "warm_ochre",
        "name": "Warm Ochre",
        "primary": "#b47b16",
        "soft": "#fbf3e2",
        "dark": "#8f5f0e",
        "on_primary": "#ffffff",
    },
    {
        "key": "cobalt",
        "name": "Cobalt",
        "primary": "#2563eb",
        "soft": "#eff6ff",
        "dark": "#1d4ed8",
        "on_primary": "#ffffff",
    },
    {
        "key": "sage_green",
        "name": "Sage Green",
        "primary": "#4d7c5b",
        "soft": "#edf5ef",
        "dark": "#3b6147",
        "on_primary": "#ffffff",
    },
    {
        "key": "terracotta",
        "name": "Terracotta",
        "primary": "#c25438",
        "soft": "#fdf0ec",
        "dark": "#9e4129",
        "on_primary": "#ffffff",
    },
    {
        "key": "plum",
        "name": "Plum",
        "primary": "#7e22ce",
        "soft": "#f5ebff",
        "dark": "#6519a8",
        "on_primary": "#ffffff",
    },
    {
        "key": "ocean_teal",
        "name": "Ocean Teal",
        "primary": "#0d7377",
        "soft": "#e7f5f5",
        "dark": "#09575a",
        "on_primary": "#ffffff",
    },
    {
        "key": "emerald",
        "name": "Emerald",
        "primary": "#059669",
        "soft": "#e7f8f2",
        "dark": "#047857",
        "on_primary": "#ffffff",
    },
    {
        "key": "rose_clay",
        "name": "Rose Clay",
        "primary": "#be4b6b",
        "soft": "#fdf0f4",
        "dark": "#9a3a55",
        "on_primary": "#ffffff",
    },
    {
        "key": "charcoal",
        "name": "Charcoal",
        "primary": "#334155",
        "soft": "#f1f5f9",
        "dark": "#1e293b",
        "on_primary": "#ffffff",
    },
]

_PALETTE_BY_HEX = {p["primary"].lower(): p for p in CURATED_PALETTES}
_PALETTE_BY_KEY = {p["key"]: p for p in CURATED_PALETTES}


def studio_initials(studio_name: str) -> str:
    """Return 1-2 uppercase initials for a studio without a custom logo."""
    words = [w for w in re.split(r"\s+", (studio_name or "").strip()) if w]
    if not words:
        return "SF"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def _srgb_channel(c: int) -> float:
    v = c / 255.0
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    r, g, b = rgb
    return 0.2126 * _srgb_channel(r) + 0.7152 * _srgb_channel(g) + 0.0722 * _srgb_channel(b)


def contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = relative_luminance(rgb1)
    l2 = relative_luminance(rgb2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.lstrip("#")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def _ensure_accessible_primary(rgb: tuple[int, int, int]) -> tuple[tuple[int, int, int], str]:
    """Adjust overly bright brand colors so white button text stays >= 4.5:1 readable."""
    white = (255, 255, 255)
    if contrast_ratio(rgb, white) >= 4.5:
        return rgb, "#ffffff"

    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    # Darken lightness until white text achieves >= 4.5:1 contrast
    for step in range(1, 20):
        candidate_l = max(0.18, l - step * 0.04)
        cr, cg, cb = colorsys.hls_to_rgb(h, candidate_l, s)
        candidate_rgb = (round(cr * 255), round(cg * 255), round(cb * 255))
        if contrast_ratio(candidate_rgb, white) >= 4.5:
            return candidate_rgb, "#ffffff"

    # Fallback: keep original if very light and use dark text
    dark_text = (17, 24, 39)
    if contrast_ratio(rgb, dark_text) >= 4.5:
        return rgb, "#111827"
    return (51, 65, 85), "#ffffff"


def build_palette_from_hex(hex_color: str, name: str = "Custom", key: str = "custom") -> dict[str, str]:
    """Derive primary, soft tint, dark hover, and readable text color from a hex color."""
    if not _HEX_RE.match((hex_color or "").strip()):
        return dict(CURATED_PALETTES[0])

    raw_rgb = hex_to_rgb(hex_color.strip())
    rgb, on_primary = _ensure_accessible_primary(raw_rgb)
    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)

    # Soft tint: very light version of the same hue
    soft_rgb = tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, 0.94, min(s, 0.65)))
    # Dark hover: slightly deeper than primary
    dark_rgb = tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, max(0.14, l * 0.78), s))

    return {
        "key": key,
        "name": name,
        "primary": rgb_to_hex(rgb),
        "soft": rgb_to_hex(soft_rgb),
        "dark": rgb_to_hex(dark_rgb),
        "on_primary": on_primary,
    }


def resolve_palette(accent_color: str | None) -> dict[str, str]:
    """Resolve a stored accent_color (hex or curated key) into full palette CSS tokens."""
    val = (accent_color or "").strip().lower()
    if val in _PALETTE_BY_KEY:
        return dict(_PALETTE_BY_KEY[val])
    if val in _PALETTE_BY_HEX:
        return dict(_PALETTE_BY_HEX[val])
    if _HEX_RE.match(val):
        return build_palette_from_hex(val)
    return dict(CURATED_PALETTES[0])


def extract_logo_palettes(image: Image.Image, max_palettes: int = 3) -> list[dict[str, str]]:
    """Extract 2-3 dominant non-neutral colors from a logo and build accessible palettes."""
    rgba = image.convert("RGBA")
    # Composite onto white so semi-transparent pixels don't skew dark
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    composited = Image.alpha_composite(bg, rgba).convert("RGB")
    small = composited.resize((64, 64), Image.Resampling.LANCZOS)

    quantized = small.quantize(colors=16, method=Image.Quantize.MEDIANCUT).convert("RGB")
    counts = quantized.getcolors(maxcolors=64) or []
    counts.sort(key=lambda item: item[0], reverse=True)

    suggestions: list[dict[str, str]] = []
    seen_hues: list[float] = []

    for _count, rgb in counts:
        r, g, b = rgb
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        # Filter out near-white, near-black, and low-saturation neutrals
        if l > 0.90 or l < 0.08 or s < 0.18:
            continue
        # Avoid near-duplicate hues
        if any(min(abs(h - sh), 1.0 - abs(h - sh)) < 0.09 for sh in seen_hues):
            continue

        seen_hues.append(h)
        idx = len(suggestions) + 1
        palette = build_palette_from_hex(
            rgb_to_hex(rgb),
            name=f"Logo Match {idx}",
            key=f"logo_{idx}",
        )
        suggestions.append(palette)
        if len(suggestions) >= max_palettes:
            break

    return suggestions


def process_logo_upload(file_bytes: bytes) -> tuple[str, list[dict[str, str]]]:
    """Validate, resize/compress a PNG/JPG/WebP logo to 192x192 PNG data URL + extract palettes."""
    if not file_bytes:
        raise ValueError("Uploaded logo file is empty.")

    try:
        img = Image.open(BytesIO(file_bytes))
        img.load()
    except Exception as exc:
        raise ValueError("Invalid image file. Please upload a PNG, JPG, or WebP logo.") from exc

    if img.format not in ALLOWED_IMAGE_FORMATS:
        raise ValueError("Logo must be a PNG, JPG, or WebP image.")

    img = ImageOps.exif_transpose(img).convert("RGBA")
    suggestions = extract_logo_palettes(img, max_palettes=3)

    # Fit inside 192x192 preserving aspect ratio, centered on transparent 192x192 canvas
    img.thumbnail(LOGO_SIZE, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", LOGO_SIZE, (0, 0, 0, 0))
    offset = ((LOGO_SIZE[0] - img.width) // 2, (LOGO_SIZE[1] - img.height) // 2)
    canvas.paste(img, offset, img)

    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    encoded = base64.b64encode(out.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}", suggestions
