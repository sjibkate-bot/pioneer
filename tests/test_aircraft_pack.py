"""The aircraft test pack (samples/aircraft_pack): load every file the way a person would, with
the classification, scope and supplier-response seal its manifest gives, and check what Pioneer
does with each one, then the whole scenario: sealed quotes, the opening, CUI and the AI gate."""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import access, audit
from app.ai import gate
from app.db import get_db
from app.main import app

from .util import wipe

PACK = Path(__file__).resolve().parent.parent / "samples" / "aircraft_pack" / "out"
MANIFEST = json.loads((PACK / "manifest.json").read_text())
c = TestClient(app)


def load(m: dict) -> list[dict]:
    data = {"classification": m["classification"]}
    if m.get("entity"):
        data["record_type"] = m["entity"]
    for k in ("opportunity_id", "sourcing_event_id"):
        if m.get(k):
            data[k] = m[k]
    if m.get("supplier_responses"):
        data["supplier_responses"] = "true"
    r = c.post("/api/ingest/file", files={"file": (m["file"], (PACK / m["file"]).read_bytes())}, data=data)
    assert r.status_code == 200, f"{m['file']}: {r.text}"
    return r.json()["batches"]


@pytest.fixture(scope="module")
def loaded():
    wipe()
    assert c.post("/api/packs/defense/enable", json={"user": "tester"}).status_code == 200    # NSN, CAGE, CLIN names
    return {m["file"]: load(m) for m in MANIFEST}


@pytest.mark.parametrize("m", MANIFEST, ids=[m["file"] for m in MANIFEST])
def test_each_file_is_read_as_its_manifest_says(loaded, m):
    batches, exp, db = loaded[m["file"]], m["expect"], get_db()
    assert sum(b.get("records", 0) for b in batches) == exp["records"], batches
    if "sheets" in exp:
        assert {b["sheet"]: b["record_type"] for b in batches} == exp["sheets"]
    elif m.get("entity"):
        assert {b["record_type"] for b in batches} == {m["entity"]}
    if "quarantine" in exp:
        assert sum(db.quarantine.count_documents({"batch_id": b["batch_id"]}) for b in batches) == exp["quarantine"]
    if "blocked" in exp:
        assert sum(b.get("blocked") or 0 for b in batches) == exp["blocked"]
    for b in batches:               # every record carries what was declared for its file
        for r in db.records.find({"batch_id": b.get("batch_id")}):
            assert r["classification"] == m["classification"]
            if m.get("opportunity_id") and "opportunity_id" not in str(r["scope"]):
                pytest.fail(f"{m['file']}: record without its opportunity scope")
    assert db.documents.find_one({"filename": m["file"]}), "the original file is kept"


def test_the_rfq_and_its_lines(loaded):
    t = c.get("/api/entities/tender/records", params={"rfq_number": "FLA-26-Q-0412"}).json()["rows"]
    assert t and t[0]["opportunity_id"] == "OPP-AC-0412"
    lines = c.get("/api/entities/tender_line/records", params={"tender_id": "T-FLA-26-0412", "sort": "line_number"}).json()["rows"]
    assert [(r["line_number"], r["nsn"], r["quantity"]) for r in lines][:2] == [("0001", "1620-00-555-7720", 18.0), ("0002", "1650-00-555-3104", 12.0)]
    q = {x["key"] for x in c.get("/api/governance/quarantine").json() if x["record_type"] == "opportunity"}
    assert q == {"OPP-AC-0418"}, "the queue row with an unknown bid step is held back"
    gold = {r["opportunity_id"] for r in c.get("/api/entities/opportunity/records", params={"page_size": 50}).json()["rows"]}
    assert "OPP-AC-0412" in gold and "OPP-AC-0418" not in gold


def test_reference_data_for_pricing(loaded):
    mq = c.get("/api/entities/labor_rate/records", params={"rate_class": "LAB-MQ", "sort": "effective_from"}).json()["rows"]
    assert [r["amount"] for r in mq] == [94.0, 97.3], "both effective-dated versions are kept"
    op = c.get("/api/entities/work_card_operation/records", params={"work_card_id": "WC-LGB-01", "seq": "20"}).json()["rows"][0]
    assert (op["run_hrs_per_unit"], op["crew"]) == (0.5, 2.0)
    stock = c.get("/api/entities/material_item/records", params={"part_number": "7075-BAR-060"}).json()["rows"][0]
    assert stock["on_hand"] == 120 and stock["lead_time_days"] == 28


def test_supplier_quotes_are_sealed_until_the_opening(loaded):
    rows = c.get("/api/entities/supplier_bid_line/records", params={"layer": "all"}).json()["rows"]
    assert {r["supplier"] for r in rows} == {"Ironvale Forgings", "Kestrel Forge", "ClearView NDT Services", "Alder Metals Supply"}
    assert all(r["unit_price"] is None and r["lead_time_days"] is None for r in rows)
    body = json.dumps(c.get("/api/governance/quarantine").json())
    assert "-65" not in body, "the quarantined quote's reason does not reveal its price"
    # the NDT event opens later: refused now
    with pytest.raises(ValueError, match="sealed until the opening"):
        access.open_event("SE-AC-052", "opener.one")
    # the forging event's opening time has passed: an audited opening unseals it, and only it
    access.open_event("SE-AC-051", "opener.one")
    forge = c.get("/api/entities/supplier_bid_line/records", params={"sourcing_event_id": "SE-AC-051", "sort": "supplier,event_line_id"}).json()["rows"]
    assert [(r["supplier"], r["unit_price"], r["currency"]) for r in forge] == [
        ("Ironvale Forgings", 612.0, "USD"), ("Ironvale Forgings", 4800.0, "USD"), ("Kestrel Forge", 548.0, "EUR"), ("Kestrel Forge", 3900.0, "EUR")]
    ndt = c.get("/api/entities/supplier_bid_line/records", params={"sourcing_event_id": "SE-AC-052", "layer": "all"}).json()["rows"]
    assert ndt and all(r["unit_price"] is None for r in ndt)
    assert get_db().audit.find_one({"action": "sealed_opening", "detail.sourcing_event_id": "SE-AC-051"})


def test_cui_requirements_and_drawing_notes(loaded):
    db = get_db()
    req = db.records.find_one({"record_type": "requirement"})
    cleared = access.Principal("eng", ["sell"], ["Public", "Internal", "Commercially confidential", "CUI"], cui_trained=True, org_wide=True)
    untrained = access.Principal("eng2", ["sell"], ["Public", "Internal", "Commercially confidential", "CUI"], org_wide=True)
    assert access.can(cleared, "read", req).allow and not access.can(untrained, "read", req).allow
    doc = db.documents.find_one({"filename": "07_Drawing_Notes_LGB-7720_RevD.txt"})
    assert doc["classification"] == "CUI" and doc["restricted"] is True
    text = (PACK / "07_Drawing_Notes_LGB-7720_RevD.txt").read_text()
    assert gate.check(text, "Internal")["allowed"] is False, "the drawing notes never go to an external AI, even mislabelled"
    assert gate.check(req["requirement_text"], "CUI")["allowed"] is False


def test_the_whole_load_is_governed_and_audited(loaded):
    ov = c.get("/api/governance/overview").json()
    assert ov["kpis"]["blocked_at_ingest"] == 3                       # the canteen menu
    assert ov["kpis"]["quarantine"] == 1 + 4 + 1                      # queue row, letter lines, negative price
    bal = c.get("/api/governance/stage/audit").json()["balance"]
    assert bal and all(b["balanced"] for b in bal)
    assert audit.verify()["ok"]


def test_only_fictional_names():
    real = re.compile(r"\bDLA\b|Defense Logistics|76th|CMXG|Tinker|U\.?S\.? Air Force|USAF|Boeing|Lockheed|Airbus|F-1[56]|C-130|B-52", re.I)
    for f in PACK.iterdir():
        if f.suffix in (".csv", ".txt", ".json"):
            assert not real.search(f.read_text()), f.name
