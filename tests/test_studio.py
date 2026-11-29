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
