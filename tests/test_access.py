"""Need-to-know, classification and module access with sign-in on (DESIGN.md 6.1, 6.2), and the
sealed redaction for administrators and event owners (6.3)."""
import pytest
from fastapi.testclient import TestClient

from app import access, auth, storage
from app.db import get_db
from app.main import app

from .util import iso, upload, wipe

ADMIN_PW = "Admin-passcode-2026"
PW = "Member-passcode-2026"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    wipe()
    loader = TestClient(app)
    # data loaded with sign-in off (as the demo loader / a data steward would)
    upload(loader, "opps.csv", [
        {"opportunity_id": "OPP-A", "title": "Bracket A", "stage": "Review", "due_at": iso(10)},
        {"opportunity_id": "OPP-B", "title": "Housing B", "stage": "Finance", "due_at": iso(12)}],
        "opportunity", "Commercially confidential")
    upload(loader, "orgs.csv", [{"organisation_id": "ORG-1", "name": "Ironvale Castings", "kind": "supplier"}],
           "organisation", "Public")
    upload(loader, "reqs.csv", [{"requirement_id": "R1", "tender_id": "T-A", "opportunity_id": "OPP-A", "ref": "REQ-1",
                                 "requirement_text": "Bore A shall be 12.700 mm."}], "requirement", "CUI", opportunity_id="OPP-A")
    upload(loader, "ev.csv", [{"sourcing_event_id": "SE-1", "title": "Castings", "opening_at": iso(hours=-1)}],
           "sourcing_event", "Commercially confidential")
    upload(loader, "quote.csv", [{"Quote No": "Q1", "Event": "SE-1", "Line": "1", "Supplier": "Ironvale Castings", "Price": 198.5,
                                  "Currency": "USD", "Lead Time": 63}], "supplier_bid_line", "Commercially confidential",
           sourcing_event_id="SE-1", supplier_responses=True)
    loader.post("/api/ingest/file", files={"file": ("dwg.txt", b"drawing notes")}, data={"classification": "CUI", "opportunity_id": "OPP-A"})
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("PIONEER_ADMIN_USER", "chief")
    monkeypatch.setenv("PIONEER_ADMIN_PASSWORD", ADMIN_PW)
    auth.ensure_bootstrap()


def signed_in(user, pw):
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": user, "passcode": pw})
    assert r.status_code == 200, r.text
    return c


def member(admin, name, groups, **attrs):
    c = TestClient(app)
    assert c.post("/api/auth/request-access", json={"username": name, "email": f"{name}@example.com", "department": "Bids",
                                                    "passcode": PW}).status_code == 200
    assert admin.post(f"/api/admin/users/{name}/approve", json={"groups": groups}).status_code == 200
    if attrs:
        r = admin.patch(f"/api/admin/users/{name}", json=attrs)
        assert r.status_code == 200, r.text
    return signed_in(name, PW)


def total(c, entity, **q):
    r = c.get(f"/api/entities/{entity}/records", params={"layer": "all", **q})
    assert r.status_code == 200, r.text
    return r.json()["total"]


def test_need_to_know_by_team_and_counts_do_not_leak():
    admin = signed_in("chief", ADMIN_PW)
    admin.put("/api/admin/teams/opportunity/OPP-A", json={"members": [{"username": "ana", "role": "owner"}]})
    ana = member(admin, "ana", ["Bid team"], clearances=["Public", "Internal", "Commercially confidential"])
    ben = member(admin, "ben", ["Bid team"], clearances=["Public", "Internal", "Commercially confidential"])
    org = member(admin, "olga", ["Bid team"], clearances=["Public", "Internal", "Commercially confidential"], org_wide=True)
    assert [r["opportunity_id"] for r in ana.get("/api/entities/opportunity/records").json()["rows"]] == ["OPP-A"]
    assert total(ben, "opportunity") == 0
    assert total(org, "opportunity") == 2
    cat = {e["name"]: e["records"] for e in ben.get("/api/entities").json()}
    assert cat["opportunity"] == 0 and cat["organisation"] == 1          # counts only what ben may see
    agg = ben.get("/api/entities/opportunity/aggregate", params={"group_by": "stage"}).json()
    assert agg["rows"] == []
    rid = str(get_db().records.find_one({"record_type": "opportunity", "opportunity_id": "OPP-A"})["_id"])
    assert ben.get(f"/api/records/{rid}").status_code == 404 and ben.get(f"/api/governance/record/{rid}").status_code == 403  # governance module
    assert ana.get(f"/api/records/{rid}").status_code == 200


def test_classification_clearance_cui_training_and_itar():
    admin = signed_in("chief", ADMIN_PW)
    admin.put("/api/admin/teams/opportunity/OPP-A", json={"members": [{"username": n} for n in ("cara", "dev", "eve")]})
    cara = member(admin, "cara", ["Bid team"], clearances=["Public", "Internal", "Commercially confidential"])
    dev = member(admin, "dev", ["Bid team"], clearances=["Public", "Internal", "Commercially confidential", "CUI"])
    eve = member(admin, "eve", ["Bid team"], clearances=["Public", "Internal", "Commercially confidential", "CUI"], cui_trained=True)
    assert total(cara, "requirement") == 0
    assert total(dev, "requirement") == 0, "CUI also needs cui_trained"
    assert total(eve, "requirement") == 1
    p = access.Principal("x", ["sell"], ["ITAR"], us_person=False)
    assert not p.sees("ITAR") and access.Principal("y", ["sell"], ["ITAR"], us_person=True).sees("ITAR")
    docs = {d["filename"]: d for d in eve.get("/api/documents").json()}
    assert "dwg.txt" in docs and "dwg.txt" not in {d["filename"] for d in cara.get("/api/documents").json()}
    assert eve.get(f"/api/documents/{docs['dwg.txt']['sha256']}/content").status_code == 200
    # the CUI file is in the restricted store, apart from the rest
    assert get_db().documents.find_one({"filename": "dwg.txt"})["restricted"] is True
    assert "/restricted/" in get_db().documents.find_one({"filename": "dwg.txt"})["storage_uri"]
    assert storage.get(docs["dwg.txt"]["sha256"]) == b"drawing notes"


def test_module_is_required_too():
    admin = signed_in("chief", ADMIN_PW)
    sel = member(admin, "sel", ["Bid team"], clearances=list(access.LEVELS), us_person=True, cui_trained=True, org_wide=True)
    assert total(sel, "opportunity") == 2
    assert total(sel, "supplier_bid_line") == 0, "supplier bids belong to the buy module"
    assert total(sel, "organisation") == 1, "shared entities need no module"


def test_admin_gets_no_automatic_data_access():
    admin = signed_in("chief", ADMIN_PW)
    assert total(admin, "opportunity") == 0 and total(admin, "organisation") == 1
    assert total(admin, "requirement") == 0


def test_sealed_prices_are_redacted_for_admins_and_event_owners():
    admin = signed_in("chief", ADMIN_PW)
    admin.patch("/api/admin/users/chief", json={"clearances": list(access.LEVELS), "us_person": True, "cui_trained": True,
                                               "org_wide": True})
    admin = signed_in("chief", ADMIN_PW)
    admin.put("/api/admin/teams/sourcing_event/SE-1", json={"members": [{"username": "chief", "role": "owner"},
                                                                         {"username": "opal", "role": "opener"}]})
    rows = admin.get("/api/entities/supplier_bid_line/records").json()["rows"]
    assert rows and rows[0]["supplier"] == "Ironvale Castings" and rows[0]["unit_price"] is None
    assert "198.5" not in admin.get("/api/entities/supplier_bid_line/summary").text
    # an event owner is not an opener; the opener (on the team) may open after opening_at
    opal = member(admin, "opal", ["Sourcing team"], clearances=["Public", "Internal", "Commercially confidential"])
    assert opal.get("/api/entities/supplier_bid_line/records").json()["rows"][0]["unit_price"] is None
    r = admin.post("/api/sourcing-events/SE-1/open", json={"user": "chief"})
    assert r.status_code == 403 and "opener" in r.json()["detail"], "an administrator who is not the opener cannot open"
    admin.patch("/api/admin/users/opal", json={"groups": ["Sourcing team"]})
    assert opal.post("/api/sourcing-events/SE-1/open", json={"user": "opal"}).status_code == 200
    assert opal.get("/api/entities/supplier_bid_line/records").json()["rows"][0]["unit_price"] == 198.5
