"""Mapping Studio on Pioneer entities (copied flow): stage, classify, decide, publish through the
trust gate, reuse the saved profile next time, and delete what a batch loaded."""
import pytest
from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app

from .util import csv_bytes, wipe

c = TestClient(app)
RATES = [{"Rate Class": "LAB-MQ", "Rate": 94, "Currency": "USD", "Valid From": "2026-01-01", "Approved By": "Controller",
          "Cost Centre": "CC-51"},
         {"Rate Class": "LAB-AS", "Rate": 78, "Currency": "USD", "Valid From": "2026-01-01", "Approved By": "Controller",
          "Cost Centre": "CC-55"}]


@pytest.fixture(autouse=True)
def clean():
    wipe()


def batch(rows, name="ERP_labour_rates.csv", **data):
    r = c.post("/api/batches", files=[("files", (name, csv_bytes(rows)))],
               data={"user": "steward", "mode": "review", "classification": "Commercially confidential", **data})
    assert r.status_code == 200, r.text
    return r.json()


def test_stage_map_publish_and_reuse_the_profile():
    b = batch(RATES, record_type="labor_rate")
    o = b["objects"][0]
    assert o["entity"] == "labor_rate" and b["data_classification"] == "Commercially confidential"
    v = c.get(f"/api/objects/{o['_id']}").json()
    by = {f["name"]: f for f in v["fields"]}
    assert by["Rate"]["canonical_field"] == "amount" and by["Valid From"]["canonical_field"] == "effective_from"
    c.patch(f"/api/objects/{o['_id']}/fields", json={"column": "Cost Centre", "action": "EXTENSION", "extension_key": "cost_centre",
                                                     "user": "steward"})
    c.post(f"/api/objects/{o['_id']}/accept-high-confidence", json={"user": "steward", "minimum": 0})
    v = c.get(f"/api/objects/{o['_id']}").json()
    assert v["gate"] == [], v["gate"]
    run = c.post(f"/api/batches/{b['_id']}/publish", json={"user": "steward"}).json()
    assert run["status"] == "COMPLETED", run
    recs = list(get_db().records.find({"record_type": "labor_rate"}))
    assert len(recs) == 2 and all(r["classification"] == "Commercially confidential" for r in recs)
    assert recs[0]["attributes"]["cost_centre"] in ("CC-51", "CC-55")
    c.post(f"/api/objects/{o['_id']}/profile", json={"user": "steward"})
    # the same layout next time publishes straight away with the person's decisions
    b2 = batch([{**RATES[0], "Rate": 97, "Valid From": "2027-01-01"}], name="ERP_labour_rates_2027.csv")
    assert b2["objects"][0]["status"] == "PUBLISHED"
    assert get_db().records.count_documents({"record_type": "labor_rate"}) == 3
    rows = c.get("/api/entities/labor_rate/records", params={"sort": "effective_from"}).json()["rows"]
    assert [r["amount"] for r in rows if r["rate_class"] == "LAB-MQ"] == [94, 97]


def test_delete_a_batch_removes_what_it_loaded_and_is_audited():
    b = batch(RATES, record_type="labor_rate")
    o = b["objects"][0]
    c.post(f"/api/objects/{o['_id']}/accept-high-confidence", json={"user": "steward", "minimum": 0})
    c.patch(f"/api/objects/{o['_id']}/fields", json={"column": "Cost Centre", "action": "IGNORED", "user": "steward"})
    c.post(f"/api/batches/{b['_id']}/publish", json={"user": "steward"})
    assert get_db().records.count_documents({}) == 2
    assert c.post(f"/api/batches/{b['_id']}/delete", json={"confirm": "nope", "user": "steward"}).status_code == 422
    r = c.post(f"/api/batches/{b['_id']}/delete", json={"confirm": "DELETE", "user": "steward", "reason": "wrong file"})
    assert r.status_code == 200 and get_db().records.count_documents({}) == 0
    assert get_db().audit.find_one({"action": "batch_delete"})["detail"]["reason"] == "wrong file"
    assert c.get("/api/audit/verify").json()["ok"]


# ---------------------------------------------------------------- ported from Maestro-SC test_studio / test_any_industry
from pathlib import Path  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
FILES = ["stock.xlsx", "rfq_queue.xlsx", "supplier_quote_ironvale.csv", "canteen_menu.csv"]


def upload_files(names, mode="review", **data):
    files = [("files", (n, (SAMPLES / n).read_bytes())) for n in names]
    r = c.post("/api/batches", files=files, data={"user": "steward", "mode": mode, "classification": "Internal", **data})
    assert r.status_code == 200, r.text
    return r.json()


def test_multi_file_batch_classifies_and_holds_the_unrecognised():
    b = upload_files(FILES)
    by = {o["name"]: o for o in b["objects"]}
    assert by["stock.xlsx · Stock"]["entity"] == "material_item" and by["stock.xlsx · SAP_MARD"]["entity"] == "material_item"
    assert by["rfq_queue.xlsx · RFQ Queue"]["entity"] == "opportunity"
    assert by["supplier_quote_ironvale.csv"]["entity"] == "supplier_bid_line"
    assert by["canteen_menu.csv"]["entity"] == "other" and "Entity not recognised" in by["canteen_menu.csv"]["gate"][0]
    run = c.post(f"/api/batches/{b['_id']}/publish", json={"user": "steward"}).json()
    held = [o for o in run["objects"] if not o.get("published")]
    assert run["status"] in ("PARTIAL", "COMPLETED") and any(o["object"] == "canteen_menu.csv" for o in held)
    assert get_db().records.count_documents({"record_type": "other"}) == 0           # never forced into an entity
    ov = c.get("/api/governance/overview").json()
    assert ov["awaiting_publish"]["objects"] >= 1                                     # what is left waits, visibly


def test_governance_shows_tables_waiting_to_be_published():
    b = upload_files(["stock.xlsx"])
    ov = c.get("/api/governance/overview").json()
    w = ov["awaiting_publish"]
    assert w["objects"] == 2 and w["rows"] == 18 and w["batches"][0]["batch_id"] == b["_id"]
    p = next(p for p in ov["products"] if p["id"] == "facility_capability")
    assert p["records"] == 0 and p["awaiting_rows"] == 18
    for o in b["objects"]:
        c.post(f"/api/objects/{o['_id']}/accept-high-confidence", json={"user": "steward", "minimum": 0})
    c.post(f"/api/batches/{b['_id']}/publish", json={"user": "steward"})
    assert c.get("/api/governance/overview").json()["awaiting_publish"]["objects"] == 0


def test_profile_reuse_and_drift_when_columns_change():
    b = upload_files(["supplier_quote_ironvale.csv"])
    o = b["objects"][0]
    c.post(f"/api/objects/{o['_id']}/accept-high-confidence", json={"user": "steward", "minimum": 0})
    c.post(f"/api/objects/{o['_id']}/profile", json={"user": "steward"})
    rows = [{**r, "Freight": "included"} for r in __import__("csv").DictReader(open(SAMPLES / "supplier_quote_ironvale.csv"))]
    r = c.post("/api/batches", files=[("files", ("supplier_quote_ironvale.csv", csv_bytes(rows)))],
               data={"user": "steward", "mode": "review", "classification": "Internal"}).json()
    o2 = r["objects"][0]
    assert o2["status"] == "DRIFT"
    v = c.get(f"/api/objects/{o2['_id']}").json()
    assert v["drift"]["added"] == ["Freight"] and any("Columns changed" in g for g in v["gate"])
    by = {f["name"]: f for f in v["fields"]}
    assert by["Price"]["canonical_field"] == "unit_price" and by["Price"]["status"] == "ACCEPTED"     # earlier decisions kept


def test_auto_mode_and_the_single_file_endpoint_publish_directly():
    b = upload_files(["stock.xlsx"], mode="auto")
    assert all(o["status"] == "PUBLISHED" for o in b["objects"])
    assert get_db().records.count_documents({"record_type": "material_item"}) == 18


def test_files_can_be_added_one_by_one_to_a_batch():
    b = upload_files(FILES[:1])
    for n in FILES[1:3]:
        r = c.post(f"/api/batches/{b['_id']}/files", files=[("files", (n, (SAMPLES / n).read_bytes()))])
        assert r.status_code == 200 and r.json()["load"][0]["file"] == n
    v = c.get(f"/api/batches/{b['_id']}").json()
    assert len(v["objects"]) == 4 and v["data_classification"] == "Internal"
    assert c.post("/api/batches/nope/files", files=[("files", ("x.csv", b"a\n1\n"))]).status_code == 404


def test_publish_one_table_then_delete_it_and_the_batch():
    b = upload_files(["stock.xlsx", "rfq_queue.xlsx"])
    o = {x["name"]: x for x in b["objects"]}
    stock = o["stock.xlsx · Stock"]
    c.post(f"/api/objects/{stock['_id']}/accept-high-confidence", json={"user": "steward", "minimum": 0})
    run = c.post(f"/api/objects/{stock['_id']}/publish", json={"user": "steward"}).json()
    assert run["status"] == "COMPLETED" and run["scope"] == "selected tables" and run["records"] == 10
    assert get_db().records.count_documents({"record_type": "opportunity"}) == 0            # others untouched
    assert c.post(f"/api/objects/{stock['_id']}/delete", json={"confirm": "nope", "user": "t"}).status_code == 422
    assert c.post(f"/api/objects/{stock['_id']}/delete", json={"confirm": "DELETE", "user": "steward"}).status_code == 200
    assert get_db().records.count_documents({"record_type": "material_item"}) == 0
    assert c.post(f"/api/batches/{b['_id']}/delete", json={"confirm": "DELETE", "user": "steward"}).status_code == 200
    db = get_db()
    assert db.source_objects.count_documents({}) == 0 and db.staged_rows.count_documents({}) == 0
    assert db.audit.count_documents({"action": {"$in": ["batch_delete", "table_delete"]}}) == 2
    assert c.get(f"/api/batches/{b['_id']}").status_code == 404


def test_deleting_one_batch_keeps_another_batch_of_the_same_source():
    upload_files(["stock.xlsx"], mode="auto")
    b2 = upload_files(["stock.xlsx"], mode="auto")
    assert get_db().records.count_documents({"record_type": "material_item", "layer": "silver"}) == 18
    c.post(f"/api/batches/{b2['_id']}/delete", json={"confirm": "DELETE", "user": "steward"})
    assert get_db().records.count_documents({"record_type": "material_item", "layer": "silver"}) == 18   # the first copy is current again


def test_delete_all_clears_staging():
    upload_files(FILES)
    assert c.post("/api/data/delete-all", json={"confirm": "DELETE ALL", "user": "steward"}).status_code == 200
    assert get_db().source_objects.count_documents({}) == 0 and get_db().staged_rows.count_documents({}) == 0


def test_register_an_entity_from_an_unknown_source_and_retire_it():
    b = upload_files(["canteen_menu.csv"])
    o = b["objects"][0]
    prop = c.get(f"/api/objects/{o['_id']}/propose-entity", params={"name": "canteen_menu", "domain": "facility"}).json()
    assert prop["name"] == "canteen_menu" and {f["source_column"] for f in prop["fields"]} == {"Weekday", "Soup", "Main course", "Vegetarian"}
    r = c.post(f"/api/objects/{o['_id']}/register-entity", json={"definition": prop, "user": "steward"})
    assert r.status_code == 200 and r.json()["entity"] == "canteen_menu" and r.json()["gate"] == []
    c.post(f"/api/batches/{b['_id']}/publish", json={"user": "steward"})
    assert c.get("/api/entities/canteen_menu/records").json()["total"] == 3
    assert c.delete("/api/entities/canteen_menu", params={"user": "steward"}).status_code == 409     # has records
    c.post(f"/api/batches/{b['_id']}/delete", json={"confirm": "DELETE", "user": "steward"})
    assert c.delete("/api/entities/canteen_menu", params={"user": "steward"}).status_code == 200


def test_allowed_values_are_scoped_to_their_entity():
    # "status" has different allowed values on opportunity and submission; each is checked against its own list
    cfg = c.get("/api/governance/config").json()
    assert "on time" in cfg["enums"]["opportunity.status"] and "confirmed" in cfg["enums"]["submission.status"]
    r = c.post("/api/ingest/file", files={"file": ("subs.csv", csv_bytes([{"submission_id": "S1", "bid_version_id": "BV1",
                                                                            "opportunity_id": "O1", "status": "confirmed"}]))},
               data={"record_type": "submission"})
    assert r.status_code == 200
    rec = get_db().records.find_one({"record_type": "submission"})
    assert rec["layer"] == "silver" and not [i for i in rec["trust"]["issues"] if i["code"] == "INVALID_CODE"]
