"""Company profile and theme colours taken from the logo."""
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import branding
from app.db import get_db
from app.main import app

from .util import wipe

c = TestClient(app)


@pytest.fixture(autouse=True)
def clean():
    wipe()


def logo(color=(204, 40, 40), size=(200, 80), fmt="PNG") -> bytes:
    img = Image.new("RGBA", size, (255, 255, 255, 0))
    for x in range(20, 180):            # a coloured mark on transparent / white
        for y in range(15, 65):
            img.putpixel((x, y), color + (255,))
    for x in range(20, 60):             # a little dark text-like block, ignored as near-black
        for y in range(68, 76):
            img.putpixel((x, y), (20, 20, 20, 255))
    buf = io.BytesIO()
    img.convert("RGB" if fmt == "JPEG" else "RGBA").save(buf, fmt)
    return buf.getvalue()


def test_colours_come_from_the_logo_and_stay_readable():
    col = branding.colors_from_image(logo((230, 120, 20)))            # a light orange
    r, g, b = branding._rgb(col["primary"])
    assert r > 180 and 80 < g < 160 and b < 60, col
    t = branding.theme_from(col["primary"])
    assert branding.contrast(branding._rgb(t["accent"]), (255, 255, 255)) >= 4.5         # darkened for white text
    assert branding.contrast(branding._rgb(t["accent_dark"]), (21, 26, 33)) >= 4.5       # lightened for the dark theme
    assert branding.colors_from_image(logo((128, 128, 128)))["source"].startswith("default")   # grey logo: default colour


def test_upload_logo_profile_and_public_theme():
    assert c.get("/api/branding/theme").json()["has_logo"] is False
    r = c.post("/api/branding/logo", files={"file": ("npw.png", logo((20, 110, 60)))}, data={"user": "admin"})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["colors"]["source"] == "logo" and p["theme"]["accent"].startswith("#")
    assert c.get("/api/branding/logo").headers["content-type"] == "image/png"
    t = c.get("/api/branding/theme").json()
    assert t["has_logo"] and t["accent"] == p["theme"]["accent"]
    assert c.post("/api/branding/logo", files={"file": ("x.png", b"not an image")}, data={"user": "admin"}).status_code == 422
    assert c.post("/api/branding/logo", files={"file": ("x.svg", b"<svg/>")}, data={"user": "admin"}).status_code == 422
    r = c.put("/api/branding/profile", json={"user": "admin", "company_name": "Northfield Precision Works", "address": "1 Mill Road\nNorthfield",
                                            "contact_name": "Jordan Reyes", "contact_email": "bids@northfield.example", "primary_override": "#7a1fa8"})
    assert r.status_code == 200 and r.json()["company_name"] == "Northfield Precision Works"
    assert c.get("/api/branding/theme").json()["company_name"] == "Northfield Precision Works"
    assert r.json()["theme"]["accent"] != p["theme"]["accent"]                       # the chosen colour wins over the logo
    assert c.put("/api/branding/profile", json={"user": "admin", "primary_override": "purple"}).status_code == 422
    assert c.put("/api/branding/profile", json={"user": "admin", "contact_email": "nope"}).status_code == 422
    assert get_db().audit.find_one({"action": "company_logo"}) and get_db().audit.find_one({"action": "company_profile"})


def test_theme_and_logo_are_open_but_changes_need_the_configuration_module(monkeypatch):
    from app import auth
    monkeypatch.setenv("AUTH_ENABLED", "true")
    auth.ensure_bootstrap()
    anon = TestClient(app)
    assert anon.get("/api/branding/theme").status_code == 200
    assert anon.get("/api/branding/profile").status_code == 401
    assert anon.put("/api/branding/profile", json={"user": "x"}).status_code == 401
