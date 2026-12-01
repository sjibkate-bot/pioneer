"""Bid workflow for one request (workflow.py): stages, gates, approvals, return, No Bid, journal,
the process timer and its alerts."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import access, alerts, audit
from app.db import get_db
from app.main import app
from app.models import now

from .util import iso, upload, wipe

c = TestClient(app)
OPP = "OPP-W-1"


@pytest.fixture(autouse=True)
def rfq():
    wipe()
    upload(c, "opp.csv", [{"opportunity_id": OPP, "title": "Bracket, 24 EA", "stage": "New", "due_at": iso(20), "status": "on time"}],
           "opportunity", "Commercially confidential")
    upload(c, "tender.csv", [{"tender_id": "T-W-1", "opportunity_id": OPP, "rfq_number": "W-26-001", "revision": "0", "issued_by": "Agency"}],
           "tender", "Commercially confidential", opportunity_id=OPP)
    upload(c, "reqs.csv", [{"requirement_id": f"R{i}", "tender_id": "T-W-1", "opportunity_id": OPP, "ref": f"REQ-00{i}",
                            "requirement_text": t, "mandatory": m} for i, (t, m) in enumerate([("Forged 7075-T7351", "yes"),
                                                                                                ("Ultrasonic class A", "yes"),
                                                                                                ("Break edges", "no")], 1)],
           "requirement", "CUI", opportunity_id=OPP)


def wf():
    r = c.get(f"/api/opportunities/{OPP}/workflow")
    assert r.status_code == 200, r.text
    return r.json()


def approve(**kw):
    return c.post(f"/api/opportunities/{OPP}/approve", json={"user": "bid.manager", **kw})


def failing(v):
    return [x["text"] for x in v["checks"] if not x["ok"] and not x["warning"]]


def test_one_request_through_every_stage():
    v = wf()
    assert v["stage"] == "New" and [s["state"] for s in v["stages"]][:2] == ["current", "todo"]
    assert approve().status_code == 200 and wf()["stage"] == "Review"
    # Review: every mandatory requirement needs a disposition; unavailable / clarification blocks
    v = wf()
    assert "Every mandatory requirement has a disposition" in failing(v) and v["can_approve"] is False
    r = approve()
    assert r.status_code == 409 and "cannot be approved yet" in r.json()["detail"]
    bad = c.post(f"/api/opportunities/{OPP}/dispositions", json={"user": "engineer.one", "items": [
        {"requirement_id": "R1", "disposition": "in-house"}, {"requirement_id": "R2", "disposition": "clarification"}]})
    assert bad.status_code == 409 and "give a reason" in bad.json()["detail"]
    c.post(f"/api/opportunities/{OPP}/dispositions", json={"user": "engineer.one", "items": [
        {"requirement_id": "R1", "disposition": "in-house", "evidence": "CAP-MF-01"},
        {"requirement_id": "R2", "disposition": "clarification", "reason": "class not stated on the QAP"}]})
    v = wf()
    assert failing(v) == ["No mandatory requirement is unavailable or waiting for clarification"]
    assert {r["ref"]: r["disposition"] for r in v["requirements"]} == {"REQ-001": "in-house", "REQ-002": "clarification", "REQ-003": None}
    c.post(f"/api/opportunities/{OPP}/dispositions", json={"user": "engineer.one", "items": [
        {"requirement_id": "R2", "disposition": "qualified subcontract", "evidence": "SE-AC-052"}]})
    assert approve(comment="all mandatory requirements covered").status_code == 200
    # Engineering needs a process plan; Production a delivery commitment; Finance costs and prices
    assert wf()["stage"] == "Engineering" and approve().status_code == 409
    upload(c, "plan.csv", [{"bid_version_id": "BV-W", "opportunity_id": OPP, "seq": 10, "work_card_id": "WC-1", "run_hrs_per_unit": 0.5,
                            "crew": 2, "labor_hrs": 1.0}], "process_plan_line", "Commercially confidential", opportunity_id=OPP)
    assert approve().status_code == 200 and wf()["stage"] == "Production"
    assert approve().status_code == 409
    upload(c, "bv.csv", [{"bid_version_id": "BV-W", "bid_id": "B-W", "opportunity_id": OPP, "version": 1, "delivery_commitment_date": "2027-05-28",
                          "driving_constraint": "forging lead time"}], "bid_version", "Commercially confidential", opportunity_id=OPP)
    assert approve().status_code == 200
    assert approve().status_code == 409                                  # Finance: no costs or prices yet
    upload(c, "costs.csv", [{"cost_element_id": "CE-1", "bid_version_id": "BV-W", "opportunity_id": OPP, "category": "direct labor", "amount": 2256}],
           "cost_element", "Commercially confidential", opportunity_id=OPP)
    upload(c, "price.csv", [{"bid_version_id": "BV-W", "opportunity_id": OPP, "tender_line_id": "TL-1", "quantity_break": 24, "total_price": 9800}],
           "price_line", "Commercially confidential", opportunity_id=OPP)
    assert approve().status_code == 200 and wf()["stage"] == "Bid Approval"
    assert approve(user="director.one", comment="approved").status_code == 200
    v = wf()
    assert v["stage"] == "Submitted" and all(s["state"] == "done" for s in v["stages"][:-1])
    assert v["stages"][5]["approval"]["by"] == "director.one"
    rec = c.get("/api/entities/opportunity/records", params={"opportunity_id": OPP}).json()["rows"][0]
    assert rec["stage"] == "Submitted"
    assert approve().status_code == 409                                  # nothing after Submitted
    actions = [e["action"] for e in get_db().audit.find({"action": {"$regex": "^workflow_"}})]
    assert actions.count("workflow_approve") == 6 and audit.verify()["ok"]


def test_return_to_an_earlier_stage_clears_later_approvals():
    approve()
    c.post(f"/api/opportunities/{OPP}/dispositions", json={"user": "e", "items": [{"requirement_id": "R1", "disposition": "in-house"},
                                                                                  {"requirement_id": "R2", "disposition": "in-house"}]})
    approve()
    assert wf()["stage"] == "Engineering"
    assert c.post(f"/api/opportunities/{OPP}/return", json={"user": "bid.manager", "to_stage": "Review"}).status_code == 409   # reason needed
    r = c.post(f"/api/opportunities/{OPP}/return", json={"user": "bid.manager", "to_stage": "Review", "reason": "customer amended REQ-002"})
    v = r.json()
    assert v["stage"] == "Review" and v["stages"][1]["approval"] is None and v["stages"][0]["approval"]
    assert v["history"][0]["action"] == "return" and v["history"][0]["approvals_cleared"] == ["Review"]
    assert c.post(f"/api/opportunities/{OPP}/return", json={"user": "x", "to_stage": "Finance", "reason": "r"}).status_code == 409


def test_no_bid_needs_a_reason_and_closes_the_request():
    assert c.post(f"/api/opportunities/{OPP}/no-bid", json={"user": "bid.manager", "reason_code": "Capacity"}).status_code == 409
    assert c.post(f"/api/opportunities/{OPP}/no-bid", json={"user": "bid.manager", "reason_code": "Bored", "reason": "x"}).status_code == 409
    v = c.post(f"/api/opportunities/{OPP}/no-bid", json={"user": "bid.manager", "reason_code": "Capability gap",
                                                       "reason": "no forging source qualified in time"}).json()
    assert v["no_bid"]["reason_code"] == "Capability gap" and v["can_approve"] is False
    assert c.get("/api/entities/opportunity/records", params={"opportunity_id": OPP}).json()["rows"][0]["stage"] == "No Bid"
    assert approve().status_code == 409


def test_journal_needs_the_no_classified_certification():
    r = c.post(f"/api/opportunities/{OPP}/journal", json={"user": "bid.manager", "text": "Called the buyer"})
    assert r.status_code == 409 and "classified" in r.json()["detail"]
    r = c.post(f"/api/opportunities/{OPP}/journal", json={"user": "bid.manager", "text": "Called the buyer about REQ-002",
                                                        "certified_no_classified": True})
    assert r.status_code == 200 and r.json()[0]["entry_text"] == "Called the buyer about REQ-002"
    j = get_db().records.find_one({"record_type": "journal_entry"})
    assert j["classification"] == "Commercially confidential" and j["scope"] == {"opportunity_id": OPP} and j["layer"] == "silver"


def test_process_timer_raises_alerts_and_sets_the_status():
    approve()                                                             # into Review, target 2 days
    get_db().workflows.update_one({"_id": OPP}, {"$set": {"entered_at.Review": now() - timedelta(days=5)}})
    alerts._cache.clear()
    items = [a for a in c.get("/api/alerts").json()["items"] if a["category"] == "Bid deadlines"]
    assert any("over its 2-day target by 3 day(s)" in a["text"] for a in items) and items[0]["link"] == f"/#rfq/{OPP}"
    assert "_rec" not in items[0]
    # due within 3 days: due soon; past due: late (critical)
    get_db().records.update_one({"record_type": "opportunity", "opportunity_id": OPP}, {"$set": {"due_at": now() + timedelta(days=1)}})
    assert wf()["status"] == "due soon"
    get_db().records.update_one({"record_type": "opportunity", "opportunity_id": OPP}, {"$set": {"due_at": now() - timedelta(hours=2)}})
    alerts._cache.clear()
    assert wf()["status"] == "late"
    assert any(a["level"] == "critical" for a in c.get("/api/alerts").json()["items"] if a["category"] == "Bid deadlines")
    # the timer is a setting
    s = c.put("/api/admin/workflow-settings", json={"target_days": {"Review": 10}}).json()
    assert s["target_days"]["Review"] == 10
    assert c.put("/api/admin/workflow-settings", json={"target_days": {"Review": -1}}).status_code == 422


def test_deadline_alerts_follow_need_to_know():
    approve()
    get_db().workflows.update_one({"_id": OPP}, {"$set": {"entered_at.Review": now() - timedelta(days=5)}})
    alerts._cache.clear()
    a = next(x for x in alerts.collect() if x["category"] == "Bid deadlines")
    cleared = access.Principal("p1", ["sell"], ["Public", "Internal", "Commercially confidential"], org_wide=True)
    not_cleared = access.Principal("p2", ["sell"], ["Public", "Internal"], org_wide=True)
    assert alerts._may_see(a, cleared) and not alerts._may_see(a, not_cleared)


def test_unknown_or_invisible_opportunity_is_404():
    assert c.get("/api/opportunities/NOPE/workflow").status_code == 404
    assert c.post("/api/opportunities/NOPE/approve", json={"user": "x"}).status_code == 404
