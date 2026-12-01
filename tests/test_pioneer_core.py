"""The Pioneer data model as packs, the governed fields on every record, and the demo data set."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from app import demo, packs, registry
from app.db import get_db
from app.main import app

from .util import upload, wipe

c = TestClient(app)


@pytest.fixture(autouse=True)
def clean():
    wipe()


def test_core_pack_is_always_on_and_defines_the_design_entities():
    names = {e["name"] for e in c.get("/api/entities").json()}
    for e in ("organisation", "document", "journal_entry", "capability", "work_card", "labor_rate", "material_item", "capacity_slot",
              "opportunity", "tender", "tender_line", "requirement", "requirement_disposition", "bid", "bid_version",
              "process_plan_line", "material_line", "cost_element", "price_line", "approval", "submission", "clarification",
              "outcome", "sourcing_event", "event_line", "invited_supplier", "supplier_bid", "supplier_bid_line",
              "evaluation_criterion", "score", "coi_declaration", "award"):
        assert e in names, e
    d = c.get("/api/entities/supplier_bid_line").json()
    assert d["module"] == "buy" and d["sealed"]["by"] == "sourcing_event_id" and "unit_price" in d["sealed"]["fields"]
    # deleting everything brings the always-on pack back
    c.post("/api/data/delete-all", json={"confirm": "DELETE ALL", "user": "tester"})
    get_db().packs.delete_many({})
    get_db().entity_registry.delete_many({})
    registry.load()
    assert "opportunity" in {e["name"] for e in c.get("/api/entities").json()}


def test_defense_and_commercial_packs_extend_and_relabel():
    r = c.post("/api/packs/defense/enable", json={"user": "tester"}).json()
    assert "tender_line" in r["extended"]
    d = c.get("/api/entities/tender_line").json()
    assert {"nsn", "niin", "cage_code"} <= {f["name"] for f in d["fields"]} and d["label"] == "CLIN / line item"
    assert c.post("/api/packs/defense/enable", json={"user": "tester"}).json()["extended"] == []      # repeatable
    c.post("/api/packs/commercial/enable", json={"user": "tester"})
    d = c.get("/api/entities/tender_line").json()
    assert d["label"] == "Line item" and "nsn" in {f["name"] for f in d["fields"]}, "latest labels win; fields stay"
    assert packs.retention_rules()[0]["id"] == "far_4_703"


def test_every_record_carries_classification_scope_version_lineage_retention():
    upload(c, "lines.csv", [{"tender_line_id": "TL1", "tender_id": "T1", "opportunity_id": "OPP-9", "line_number": "1",
                             "quantity": 4}], "tender_line", "Commercially confidential")
    r = get_db().records.find_one({"record_type": "tender_line"})
    assert r["classification"] == "Commercially confidential"
    assert r["scope"] == {"opportunity_id": "OPP-9"}            # from the entity's scope_field
    assert r["version"] == 1 and r["supersedes"] is None
    assert [x["entity"] for x in r["lineage"]] == ["bronze_table", "document"] and r["lineage"][0]["locator"] == "row 1"
    assert get_db().documents.find_one({"sha256": r["lineage"][1]["id"]})
    assert set(r["retention"]) == {"rule", "dispose_after"}
    row = c.get("/api/entities/tender_line/records").json()["rows"][0]
    assert row["_meta"]["classification"] == "Commercially confidential" and row["_meta"]["scope"] == {"opportunity_id": "OPP-9"}


def test_same_file_twice_is_one_document_raised_to_the_higher_classification():
    rows = [{"organisation_id": "O1", "name": "Alder Metals Supply"}]
    upload(c, "orgs.csv", rows, "organisation", "Public")
    upload(c, "orgs.csv", rows, "organisation", "Commercially confidential")
    assert get_db().documents.count_documents({}) == 1
    assert get_db().documents.find_one({})["classification"] == "Commercially confidential"
    assert get_db().bronze_files.count_documents({}) == 2 and "content" not in get_db().bronze_files.find_one({})


def test_unknown_classification_is_refused():
    r = c.post("/api/ingest/file", files={"file": ("x.csv", b"a,b\n1,2\n")}, data={"classification": "Top Secret"})
    assert r.status_code == 422 and "Unknown classification" in r.json()["detail"]


def test_labour_hours_are_run_times_crew():
    upload(c, "plan.csv", [
        {"bid_version_id": "BV1", "opportunity_id": "O1", "seq": 10, "run_hrs_per_unit": 0.5, "crew": 2, "labor_hrs": 1.0, "machine_hrs": 0.5},
        {"bid_version_id": "BV1", "opportunity_id": "O1", "seq": 20, "run_hrs_per_unit": 0.5, "crew": 2, "labor_hrs": 0.5}],
        "process_plan_line", "Internal")
    good, bad = sorted(get_db().records.find({"record_type": "process_plan_line"}), key=lambda r: r["seq"])
    assert not [i for i in good["trust"]["issues"] if i["code"] == "HOURS_MISMATCH"]
    assert [i for i in bad["trust"]["issues"] if i["code"] == "HOURS_MISMATCH"]


REAL_NAMES = re.compile(r"\bDLA\b|Defense Logistics|76th|CMXG|Tinker|Oklahoma City|U\.?S\.? Air Force|USAF|OC-ALC", re.I)


def test_demo_data_loads_through_the_pipeline_with_fictional_names_only():
    out = demo.load("tester")
    db = get_db()
    assert out["records"] > 700
    assert db.records.count_documents({"record_type": "opportunity"}) == 91
    assert db.records.count_documents({"record_type": "work_card"}) == 40
    stages = {r["stage"] for r in db.records.find({"record_type": "opportunity"}, {"stage": 1})}
    assert {"New", "Review", "Engineering", "Production", "Finance", "Bid Approval"} <= stages
    assert {r["currency"] for r in db.records.find({"record_type": "supplier_bid_line"})} == {"USD", "EUR", "GBP"}
    assert db.records.count_documents({"record_type": "supplier_bid_line", "supplier_bid_id": "Q-IVC-1187"}) == 2   # revised quote
    assert {r["classification"] for r in db.records.find({}, {"classification": 1})} == {"Public", "Internal", "Commercially confidential", "CUI"}
    assert db.records.count_documents({"layer": "quarantine"}) == 0
    # acceptance check 3 in the worked example: 0.5 h run x 2 operators = 1.0 labour-hour, 0.5 machine-hour
    op = db.records.find_one({"record_type": "process_plan_line", "bid_version_id": demo.EX_BV, "seq": 20})
    assert (op["labor_hrs"], op["machine_hrs"]) == (1.0, 0.5)
    text = json.dumps([{k: v for k, v in r.items() if k not in ("_id", "trust", "ingested_at")}
                       for r in db.records.find({})], default=str)
    assert not REAL_NAMES.search(text), REAL_NAMES.search(text)
    assert not REAL_NAMES.search(json.dumps([d for d in db.documents.find({}, {"_id": 0})], default=str))
    # every sealed event's prices are redacted through the API
    rows = c.get("/api/entities/supplier_bid_line/records", params={"page_size": 100}).json()["rows"]
    assert rows and all(r["unit_price"] is None for r in rows)


def test_pages_are_never_served_stale_and_old_maestro_addresses_redirect():
    for p in ("/", "/governance", "/login", "/static/studio.js"):
        r = c.get(p)
        assert r.status_code == 200 and "no-cache" in r.headers["cache-control"], p
        assert "MAESTRO-SC" not in r.text and "Maestro modules" not in r.text, p
    for p in ("/maestro", "/supply"):
        r = c.get(p, follow_redirects=False)
        assert r.status_code in (302, 307) and r.headers["location"] == "/"
    assert "cache-control" not in c.get("/api/health").headers


def test_a_new_browser_is_told_once_to_drop_pages_cached_from_another_app():
    from fastapi.testclient import TestClient as TC
    fresh = TC(app)
    r = fresh.get("/api/health")
    assert r.headers.get("clear-site-data") == '"cache"' and "pioneer_cache" in r.headers.get("set-cookie", "")
    assert "clear-site-data" not in fresh.get("/api/health").headers        # only once: the cookie is now set
    assert "clear-site-data" not in fresh.get("/governance").headers
