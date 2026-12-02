"""Company profile and theme: the organisation using Pioneer, its logo, address and contact person
(used on responses and quotations), and the app's colours, taken from the logo.

* The logo is stored in the object store by its hash (Public); PNG, JPEG, GIF or WebP up to 2 MB.
* Colours: the logo is reduced to a small palette; near-white, near-black and grey pixels and
  transparent ones are ignored; the most common remaining colour is the primary, the next distinct
  one the secondary. The primary is darkened until white text on it is readable (WCAG AA, 4.5:1)
  for the light theme, and lightened for the dark theme. An administrator can override them.
"""
import colorsys
import io
from typing import Optional

from . import audit, storage
from .db import get_db
from .models import now

FIELDS = ("company_name", "address", "contact_name", "contact_title", "contact_email", "contact_phone", "website", "cage_code", "uei")
DEFAULT_PRIMARY = "#1f5fa8"
MAX_LOGO = 2 * 1024 * 1024


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(c)))) for c in rgb[:3])


def _rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _lum(rgb) -> float:
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(c) for c in rgb[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _shift(rgb, dl: float):
    h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in rgb[:3]))
    return tuple(c * 255 for c in colorsys.hls_to_rgb(h, max(0.0, min(1.0, l + dl)), s))


def readable_on_white(rgb):
    """Darken until white text on it (and it on white) reaches 4.5:1."""
    out = rgb
    for _ in range(40):
        if contrast(out, (255, 255, 255)) >= 4.5:
            return out
        out = _shift(out, -0.03)
    return out


def readable_on_dark(rgb, bg=(21, 26, 33)):
    out = rgb
    for _ in range(40):
        if contrast(out, bg) >= 4.5:
            return out
        out = _shift(out, +0.03)
    return out


def colors_from_image(data: bytes) -> dict:
    from PIL import Image
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    img.thumbnail((96, 96))
    px = [p for p in (img.getpixel((x, y)) for y in range(img.height) for x in range(img.width)) if p[3] > 128]
    keep = []
    for r, g, b, _a in px:
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        if 0.12 < l < 0.9 and s > 0.22:
            keep.append((r, g, b))
    if not keep:
        return {"primary": DEFAULT_PRIMARY, "secondary": None, "palette": [], "source": "default (the logo has no strong colour)"}
    pal = Image.new("RGB", (len(keep), 1))
    pal.putdata(keep)
    q = pal.quantize(colors=6, method=Image.Quantize.MEDIANCUT)
    counts = sorted(q.getcolors(), reverse=True)
    pv = q.getpalette()
    colors = [tuple(pv[i * 3:i * 3 + 3]) for _n, i in counts]
    primary = colors[0]
    secondary = next((c for c in colors[1:] if abs(colorsys.rgb_to_hls(*(x / 255 for x in c))[0] -
                                                    colorsys.rgb_to_hls(*(x / 255 for x in primary))[0]) > 0.08), None)
    return {"primary": _hex(primary), "secondary": _hex(secondary) if secondary else None, "palette": [_hex(c) for c in colors],
            "source": "logo"}


def theme_from(primary: str, secondary: Optional[str] = None) -> dict:
    p = _rgb(primary)
    light = readable_on_white(p)
    dark = readable_on_dark(p)
    soft = tuple(c + (255 - c) * 0.88 for c in light)
    soft_dark = tuple(21 + (c - 21) * 0.22 for c in dark)
    return {"accent": _hex(light), "accent_soft": _hex(soft), "accent_dark": _hex(dark), "accent_soft_dark": _hex(soft_dark),
            "secondary": secondary, "contrast_on_white": round(contrast(light, (255, 255, 255)), 2)}


# ---------------------------------------------------------------- the profile

def profile() -> dict:
    d = get_db().settings.find_one({"_id": "company_profile"}) or {}
    d.pop("_id", None)
    colors = d.get("colors") or {"primary": DEFAULT_PRIMARY, "secondary": None, "palette": [], "source": "default"}
    primary = d.get("primary_override") or colors["primary"]
    return {**{k: d.get(k) or "" for k in FIELDS}, "logo_sha256": d.get("logo_sha256"), "logo_filename": d.get("logo_filename"),
            "colors": colors, "primary_override": d.get("primary_override"), "theme": theme_from(primary, colors.get("secondary")),
            "updated_by": d.get("updated_by"), "updated_at": d.get("updated_at")}


def set_profile(changes: dict, user: str) -> dict:
    if not (user or "").strip():
        raise ValueError("Say who is changing the company profile")
    upd = {k: str(changes[k]).strip()[:500] for k in FIELDS if k in changes}
    if "contact_email" in upd and upd["contact_email"] and "@" not in upd["contact_email"]:
        raise ValueError("The contact email doesn't look like an email address")
    if "primary_override" in changes:
        po = (changes.get("primary_override") or "").strip()
        if po and not (len(po) == 7 and po.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in po[1:])):
            raise ValueError("The colour must look like #1f5fa8")
        upd["primary_override"] = po or None
    get_db().settings.update_one({"_id": "company_profile"}, {"$set": {**upd, "updated_by": user.strip(), "updated_at": now()}}, upsert=True)
    audit.record("company_profile", user.strip(), {"changed": sorted(upd)})
    return profile()


def set_logo(data: bytes, filename: str, user: str) -> dict:
    from PIL import Image, UnidentifiedImageError
    if not (user or "").strip():
        raise ValueError("Say who is uploading the logo")
    if not data:
        raise ValueError("Choose an image file")
    if len(data) > MAX_LOGO:
        raise ValueError("The logo must be 2 MB or smaller")
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        fmt = Image.open(io.BytesIO(data)).format
    except (UnidentifiedImageError, OSError, SyntaxError):
        raise ValueError("Use a PNG, JPEG, GIF or WebP image")
    if fmt not in ("PNG", "JPEG", "GIF", "WEBP"):
        raise ValueError("Use a PNG, JPEG, GIF or WebP image")
    put = storage.put(data, "Public")
    colors = colors_from_image(data)
    get_db().settings.update_one({"_id": "company_profile"}, {"$set": {"logo_sha256": put["sha256"], "logo_filename": filename, "logo_format": fmt,
                                                                      "colors": colors, "updated_by": user.strip(), "updated_at": now()}}, upsert=True)
    audit.record("company_logo", user.strip(), {"sha256": put["sha256"], "colors": colors})
    return profile()


def logo() -> Optional[tuple[bytes, str]]:
    d = get_db().settings.find_one({"_id": "company_profile"}) or {}
    if not d.get("logo_sha256"):
        return None
    return storage.get(d["logo_sha256"]), {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}.get(
        d.get("logo_format"), "application/octet-stream")


def public_theme() -> dict:
    """What every page (the sign-in page included) needs: name, colours, whether there is a logo."""
    p = profile()
    return {"company_name": p["company_name"], "has_logo": bool(p["logo_sha256"]), "logo_version": (p["logo_sha256"] or "")[:12], **p["theme"]}
