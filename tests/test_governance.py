"""Bronze -> Silver -> Gold governance (ported from Maestro-SC's test_governance and test_delete,
on fictional bid data): trust scores, hard rules and quarantine, fix at source, versions,
certification (Gate 2), the AI decision gate, control totals, drift, drill-down and lineage,
and confirmed, audited deletion."""
import io
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app import governance
from app.db import get_db
from app.main import app

from .util import csv_bytes, wipe

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
client = TestClient(app)
USER = {"user": "Test Owner"}


@pytest.fixture(autouse=True)
def clean():
    wipe()


def upload(name, data=None, **form):
    data = data if data is not None else (SAMPLES / name).read_bytes()
    r = client.post("/api/ingest/file", files={"file": (name, data)}, data={"classification": "Internal", **form})
    assert r.status_code == 200, r.text
    return r.json()["batches"]


def opps(rows):
    return csv_bytes([{"Opportunity": o, "Title": t, "Bid Step": s, "Due Date": "2026-12-20T21:00:00Z"} for o, t, s in rows])


def test_good_data_reaches_silver_and_gold_with_a_trust_score():
    upload("stock.xlsx")
    db = get_db()
    assert db.records.count_documents({"record_type": "material_item", "layer": "silver", "trust.grade": "A"}) == 18
    p = next(p for p in governance.products() if p["id"] == "facility_capability")
    assert p["grade"] == "A" and p["records"] == 18 and p["certification"] == "PENDING" and p["owner"] == "Facility Operations Manager"
    assert client.get("/api/entities/material_item/records").json()["total"] == 18          # Gold by default


def test_hard_rule_quarantines_and_keeps_out_of_gold():
    upload("rfq_queue.xlsx")
    upload("bad_rows.csv", opps([("OPP-S-101", "Valve body", "Pending"),          # stage not in the allowed list
                                 ("", "No id", "Review")]))                         # identity key missing
    q = governance.quarantine()
    assert {x["reason_code"] for x in q} == {"INVALID_CODE", "MISSING_KEY"}
    assert all(x["steward"] == "Bid Data Steward" and x["status"] == "open" for x in q)
    gold = client.get("/api/entities/opportunity/records").json()["rows"]
    assert {r["opportunity_id"] for r in gold} == {"OPP-S-001", "OPP-S-002", "OPP-S-003", "OPP-S-004"}   # modules read Gold only
    ov = client.get("/api/governance/overview").json()
    assert ov["kpis"]["quarantine"] == 2 and ov["kpis"]["review_queue"] == 2


def test_negative_price_is_a_hard_rule():
    upload("q.csv", csv_bytes([{"Quote No": "Q-1", "Event": "SE-1", "Line": "1", "Supplier": "Ironvale Castings", "Price": -5}]))
    [q] = governance.quarantine()
    assert q["reason_code"] == "OUT_OF_RANGE" and q["steward"] == "Sourcing Data Steward"


def test_fix_at_source_resolves_quarantine():
    upload("bad.csv", opps([("OPP-S-101", "Valve body", "Pending")]))
    assert len(governance.quarantine()) == 1
    upload("fixed.csv", opps([("OPP-S-101", "Valve body", "Review")]))          # the source re-sends it corrected
    assert governance.quarantine() == []
    assert governance.quarantine("resolved")[0]["resolution"].startswith("replaced by a corrected record")


def test_a_reload_keeps_one_current_version_and_the_rest_as_history():
    upload("stock.xlsx")
    upload("stock_again.xlsx", (SAMPLES / "stock.xlsx").read_bytes())
    db = get_db()
    assert db.records.count_documents({"record_type": "material_item", "layer": "silver"}) == 18
    assert db.records.count_documents({"record_type": "material_item", "layer": "history"}) == 18
    assert db.records.count_documents({"record_type": "material_item"}) == 36          # nothing overwritten


def test_certification_gate_and_recertify():
    upload("rfq_queue.xlsx")
    r = client.post("/api/governance/products/sell_pipeline/certify", json=USER)
    assert r.status_code == 200 and r.json()["certification"] == "CERTIFIED"
    upload("again.xlsx", (SAMPLES / "rfq_queue.xlsx").read_bytes())
    p = next(p for p in governance.products() if p["id"] == "sell_pipeline")
    assert p["certification"] == "RECERTIFY"
    assert get_db().audit.find_one({"action": "certify"})


def test_certification_blocked_below_b():
    upload("rfq_queue.xlsx")
    client.put("/api/governance/config", params={"user": "council"}, json={"grades": {"A": 101, "B": 100.5, "C": 99}})
    r = client.post("/api/governance/products/sell_pipeline/certify", json=USER)
    assert r.status_code == 409 and "Gate 2" in r.json()["detail"]


def test_config_weights_must_total_100():
    r = client.put("/api/governance/config", json={"weights": {"completeness": 50, "validity": 10, "timeliness": 10,
                                                               "consistency": 10, "uniqueness": 10, "provenance": 5}})
    assert r.status_code == 400


@pytest.mark.parametrize("grade,conf,verdict", [
    ("A", 0.9, "RECOMMEND"), ("A", 0.7, "RECOMMEND_WITH_CAVEAT"), ("A", 0.3, "ADVISORY"),
    ("B", 0.9, "RECOMMEND_WITH_CAVEAT"), ("B", 0.7, "ADVISORY"), ("B", 0.3, "WITHHOLD"),
    ("C", 0.99, "WITHHOLD"), ("D", 0.99, "WITHHOLD"), ("A", None, "WITHHOLD")])
def test_decision_gate_matrix(grade, conf, verdict):
    assert governance.decision_gate(grade, conf)["verdict"] == verdict


def test_decisions_accept_modify_override():
    upload("rfq_queue.xlsx")
    d = governance.record_decision("q", {"answer": "a", "confidence": 0.9}, {"grade": "A", "score": 99}, "m")
    assert d["gate"]["verdict"] == "RECOMMEND" and d["status"] == "PENDING"
    assert client.post(f"/api/governance/decisions/{d['id']}/override", json=USER).status_code == 409      # needs a reason
    r = client.post(f"/api/governance/decisions/{d['id']}/override", json={**USER, "text": "customer extended the due date"})
    assert r.json()["status"] == "OVERRIDDEN"
    assert client.get("/api/governance/stage/monitor").json()["monitor"]["override_rate"] == 100.0


def test_ask_without_ai_is_withheld():
    upload("rfq_queue.xlsx")
    j = client.post("/api/ask", json={"question": "Which bids are late?"}).json()
    assert j["decision"]["gate"]["verdict"] == "WITHHOLD" and j["decision"]["status"] == "WITHHELD"


def test_audit_balance_accounts_for_every_row():
    upload("stock.xlsx")
    upload("rfq_queue.xlsx")
    upload("canteen_menu.csv")
    upload("bad.csv", opps([("OPP-S-101", "Valve body", "Pending")]))
    bal = client.get("/api/governance/stage/audit").json()["balance"]
    assert len(bal) == 5 and all(b["balanced"] for b in bal)
    assert sum(b["blocked"] for b in bal) == 3 and sum(b["quarantine"] for b in bal) == 1


def test_all_stage_views_load():
    upload("stock.xlsx")
    for s in ("plan", "filter", "clean", "enrich", "audit", "monitor"):
        assert client.get(f"/api/governance/stage/{s}").status_code == 200


def test_unparseable_values_are_scored_and_shown_in_clean():
    upload("rates.csv", csv_bytes([{"Rate Class": "LAB-MQ", "Rate": "ninety", "Currency": "USD", "Valid From": "2026-01-01"}]),
           record_type="labor_rate")
    r = get_db().records.find_one({"record_type": "labor_rate"})
    assert any(i["code"] == "UNPARSEABLE" for i in r["trust"]["issues"])
    ex = client.get("/api/governance/stage/clean").json()["examples"]
    assert any(e["field"] == "amount" and e["raw"] == "ninety" for e in ex)


def test_drift_compares_loads_of_the_same_sheet_only():
    upload("stock.xlsx")                                           # two sheets of the same entity: no drift between them
    assert get_db().drift.count_documents({}) == 0
    wb = openpyxl.load_workbook(SAMPLES / "stock.xlsx")
    for row in wb["Stock"].iter_rows(min_row=5):
        row[4].value = (row[4].value or 0) * 3                     # next week's on-hand tripled
    buf = io.BytesIO()
    wb.save(buf)
    upload("stock_week2.xlsx", buf.getvalue())
    drift = list(get_db().drift.find({}))
    assert [d["field"] for d in drift] == ["on_hand"] and drift[0]["change_pct"] > 100


def test_drill_down_facets_and_record_lineage():
    upload("rfq_queue.xlsx")
    upload("bad.csv", opps([("OPP-S-101", "Valve body", "Pending")]))
    d = client.get("/api/governance/drill", params={"product": "sell_pipeline", "layer": "quarantine"}).json()
    assert d["total"] == 1 and d["facets"]["issue"] == {"INVALID_CODE": 1}
    r = client.get(f"/api/governance/record/{d['items'][0]['id']}").json()
    assert r["lineage"]["file"]["filename"] == "bad.csv"
    assert r["lineage"]["source_row"]["Bid Step"] == "Pending"                     # the exact Bronze row
    assert r["lineage"]["gold"]["included"] is False and r["quarantine"]["reason_code"] == "INVALID_CODE"
    assert r["record_lineage"][0]["locator"] == "row 1"
    ok = client.get("/api/governance/drill", params={"record_type": "opportunity", "gold": True}).json()
    assert ok["total"] == 4


def test_issue_filter_and_batch_view():
    upload("bad.csv", opps([("OPP-S-101", "Valve body", "Pending")]))
    d = client.get("/api/governance/drill", params={"issue": "INVALID_CODE"}).json()
    assert d["total"] == 1 and d["items"][0]["record_type"] == "opportunity"
    upload("canteen_menu.csv")
    blocked = client.get("/api/governance/batches", params={"blocked": True}).json()
    assert [b["source_id"] for b in blocked] == ["canteen_menu.csv"]
    b = client.get(f"/api/governance/batch/{blocked[0]['batch_id']}").json()
    assert b["rows_received"] == 3 and b["columns"][0] == "Weekday"


def test_empty_product_explains_why():
    upload("stock.xlsx")
    d = client.get("/api/governance/diagnose", params={"entities": "opportunity,tender"}).json()
    assert d["gold_records"] == 0 and "No opportunity, tender records" in d["reasons"][0]
    assert {p["id"]: p for p in governance.products()}["sell_pipeline"]["certification"] == "NO DATA"


# ---------------------------------------------------------------- deleting loaded data (Maestro test_delete)

def test_sources_listed_with_contents():
    upload("stock.xlsx")
    upload("rfq_queue.xlsx")
    ss = {s["source_id"]: s for s in client.get("/api/data/sources").json()}
    assert set(ss) == {"stock.xlsx", "rfq_queue.xlsx"}
    assert ss["stock.xlsx"]["entities"] == ["material_item"] and ss["stock.xlsx"]["files"] == 1 and ss["stock.xlsx"]["records"] == 18


def test_wrong_or_missing_confirmation_deletes_nothing():
    upload("stock.xlsx")
    n = get_db().records.count_documents({})
    for body in ({"confirm": "yes", "user": "me"}, {"confirm": "stock.xlsx", "user": ""}):
        assert client.post("/api/data/sources/stock.xlsx/delete", json=body).status_code == 400
    assert client.post("/api/data/delete-all", json={"confirm": "delete all", "user": "me"}).status_code == 400
    assert get_db().records.count_documents({}) == n


def test_delete_one_source_from_every_layer():
    upload("stock.xlsx")
    upload("rfq_queue.xlsx")
    upload("bad.csv", opps([("OPP-S-101", "Valve body", "Pending")]))
    client.post("/api/governance/products/facility_capability/certify", json=USER)
    client.post("/api/governance/products/sell_pipeline/certify", json=USER)
    pv = client.get("/api/data/delete-preview", params={"source": "bad.csv"}).json()
    assert pv["records"] == 1 and pv["quarantine_items"] == 1 and pv["products_affected"] == ["Opportunities, Tenders & Requirements"]
    r = client.post("/api/data/sources/bad.csv/delete", json={"confirm": "bad.csv", "user": "Tester", "reason": "test file"})
    assert r.status_code == 200 and r.json()["certifications_withdrawn"] == ["sell_pipeline"]
    db = get_db()
    for c in ("records", "raw", "bronze_files"):
        assert db[c].count_documents({"source_id": "bad.csv"}) == 0
    assert governance.quarantine("all") == []
    ps = {p["id"]: p for p in governance.products()}
    assert ps["facility_capability"]["certification"] == "CERTIFIED"          # untouched product keeps its certificate
    assert ps["sell_pipeline"]["certification"] == "PENDING"
    a = db.audit.find_one({"action": "data_delete"})
    assert a["user"] == "Tester" and a["detail"]["reason"] == "test file" and a["detail"]["records"] == 1
    assert client.get("/api/audit/verify").json()["ok"]


def test_deleting_the_newer_load_makes_the_older_version_current():
    upload("stock.xlsx", source="week1")
    upload("stock.xlsx", source="week2")
    db = get_db()
    assert db.records.count_documents({"source_id": "week1", "layer": "history"}) == 18
    client.post("/api/data/sources/week2/delete", json={"confirm": "week2", "user": "Tester"})
    assert db.records.count_documents({"source_id": "week1", "layer": "silver"}) == 18
    assert client.get("/api/entities/material_item/records").json()["total"] == 18


def test_delete_all_and_unknown_source():
    upload("stock.xlsx")
    upload("rfq_queue.xlsx")
    assert client.post("/api/data/sources/nope/delete", json={"confirm": "nope", "user": "Tester"}).status_code == 404
    assert client.post("/api/data/delete-all", json={"confirm": "DELETE ALL", "user": "Tester"}).status_code == 200
    db = get_db()
    assert db.records.count_documents({}) == db.raw.count_documents({}) == db.bronze_files.count_documents({}) == 0
    assert client.get("/api/data/sources").json() == []
    assert db.audit.find_one({"action": "data_delete"})["detail"]["all"] is True
    assert "opportunity" in {e["name"] for e in client.get("/api/entities").json()}      # the model stays


def test_ai_answers_leave_the_overview_when_cleared_or_data_deleted():
    d1 = governance.record_decision("which bids are late", {"answer": "none", "confidence": .9}, {}, "test-model")
    assert client.get("/api/governance/overview").json()["latest_decision"]["question"] == "which bids are late"
    assert client.post(f"/api/governance/decisions/{d1['id']}/clear", json={"user": "", "text": ""}).status_code in (400, 409, 422)
    assert client.post(f"/api/governance/decisions/{d1['id']}/clear", json={"user": "tester", "text": "stale"}).status_code == 200
    assert client.get("/api/governance/overview").json()["latest_decision"] is None
    hist = client.get("/api/governance/decisions").json()
    assert hist[0]["archived"] and hist[0]["archived_reason"] == "stale"
    governance.record_decision("second question", {"answer": "x", "confidence": .9}, {}, "test-model")
    upload("stock.xlsx")
    client.post("/api/data/delete-all", json={"confirm": "DELETE ALL", "user": "tester"})
    assert client.get("/api/governance/overview").json()["latest_decision"] is None
