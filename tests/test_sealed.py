"""Sealed bids (DESIGN.md 6.3, Phase 1 "done when"): no route reveals a sealed price before the
opening. The test walks EVERY registered route: each GET route is called with every value its
path parameters can take (and with filter / sort / group / aggregate variants on the sealed
fields); every other route is either called too or explicitly listed as a write that is out of
scope here, so a new route cannot be added without deciding which it is.

A positive control proves the walk would see a leak: after the audited opening, the same
probe values are readable."""
import json
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import access, audit, demo, registry
from app.db import get_db
from app.main import app
from app.models import ENTITIES

from .util import csv_bytes, iso, upload, wipe

c = TestClient(app)
EVENT = "SE-PROBE"
PROBES = ["98765.43", "PROBE-SEALED", "Probeville", "43219", "31337", "PROBE-UNMAPPED", "1234.5678", "PROBE-QUARANTINE",
          "55555.55", "PROBE-STAGED", "PROBE-DOC-TEXT", "2027-06-30"]

QUOTE = [
    {"Quote No": "Q-PROBE-1", "Event": EVENT, "Line": "1", "Supplier": "Probe Supplier Inc", "Rev": 1, "Qty": 10, "UOM": "EA",
     "Price": 98765.4321, "Currency": "EUR", "Lead Time": 43219, "MOQ": 31337, "Valid Until": "2027-06-30", "Incoterms": "DDP",
     "Incoterm place": "Probeville", "Remarks": "PROBE-SEALED-NOTE", "Secret Discount": "PROBE-UNMAPPED-33"},
    {"Quote No": "Q-PROBE-2", "Event": EVENT, "Line": "1", "Supplier": "Second Probe Ltd", "Rev": 1, "Qty": 10, "UOM": "EA",
     "Price": -1234.5678, "Currency": "EUR", "Lead Time": 5, "MOQ": 1, "Valid Until": "2027-06-30", "Incoterms": "DAP",
     "Remarks": "PROBE-QUARANTINE-NOTE"},
]

# non-GET routes called by the walk (they return views of data)
CALLED = {
    ("POST", "/api/ask"), ("POST", "/api/governance/run"), ("POST", "/api/objects/{object_id}/accept-high-confidence"),
    ("PATCH", "/api/objects/{object_id}/entity"), ("POST", "/api/batches/{batch_id}/publish"),
}
# writes that are out of scope for a read-leak walk (each is a deliberate decision)
WRITES = {
    ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"), ("POST", "/api/auth/request-access"),
    ("POST", "/api/auth/reset-request"), ("POST", "/api/auth/reset"), ("POST", "/api/auth/change-passcode"),
    ("POST", "/api/auth/setup"), ("POST", "/api/admin/users"),
    ("POST", "/api/admin/users/{username}/approve"), ("POST", "/api/admin/users/{username}/reject"),
    ("PATCH", "/api/admin/users/{username}"), ("POST", "/api/admin/users/{username}/reset-code"),
    ("PUT", "/api/admin/groups/{name}"), ("DELETE", "/api/admin/groups/{name}"), ("PUT", "/api/admin/teams/{kind}/{scope_id}"),
    ("POST", "/api/admin/demo-data"), ("PUT", "/api/admin/alert-rules"), ("POST", "/api/admin/alerts/notify"),
    ("POST", "/api/ingest/file"), ("POST", "/api/ingest/api"), ("POST", "/api/batches"), ("POST", "/api/batches/{batch_id}/files"),
    ("POST", "/api/batches/{batch_id}/delete"), ("POST", "/api/objects/{object_id}/delete"),
    ("POST", "/api/objects/{object_id}/publish"), ("PATCH", "/api/objects/{object_id}/fields"),
    ("POST", "/api/objects/{object_id}/profile"), ("POST", "/api/objects/{object_id}/register-entity"),
    ("POST", "/api/entities"), ("DELETE", "/api/entities/{entity}"), ("POST", "/api/packs/{pid}/enable"),
    ("POST", "/api/data/sources/{source}/delete"), ("POST", "/api/data/delete-all"), ("PUT", "/api/governance/config"),
    ("POST", "/api/governance/products/{pid}/certify"), ("POST", "/api/governance/quarantine/{qid}/close"),
    ("POST", "/api/governance/decisions/{did}/{action}"), ("POST", "/api/alerts/{key}/{action}"),
    ("POST", "/api/sourcing-events/{event_id}/open"),      # the audited opening itself: tested below
    ("PUT", "/api/branding/profile"), ("POST", "/api/branding/logo"),
    ("POST", "/api/workflow/config/setup"), ("POST", "/api/workflow/config/propose"),
    ("POST", "/api/workflow/changes/{version}/approve"), ("POST", "/api/workflow/changes/{version}/reject"),
    ("POST", "/api/opportunities/{opportunity_id}/process-plan"), ("POST", "/api/opportunities/{opportunity_id}/delivery"),
    ("POST", "/api/opportunities/{opportunity_id}/costs"), ("POST", "/api/opportunities/{opportunity_id}/costs/{cost_element_id}/update"),
    ("POST", "/api/opportunities/{opportunity_id}/costs/{cost_element_id}/remove"), ("POST", "/api/opportunities/{opportunity_id}/price"),
    ("POST", "/api/opportunities/{opportunity_id}/approve"),
    ("POST", "/api/opportunities/{opportunity_id}/return"), ("POST", "/api/opportunities/{opportunity_id}/no-bid"),
    ("POST", "/api/opportunities/{opportunity_id}/dispositions"), ("POST", "/api/opportunities/{opportunity_id}/journal"),
    ("POST", "/api/response-templates"), ("PUT", "/api/response-templates/{template_id}"), ("POST", "/api/response-templates/{template_id}/default"),
    ("POST", "/api/response-templates/{template_id}/archive"), ("POST", "/api/response-templates/{template_id}/preview"),
    ("POST", "/api/opportunities/{opportunity_id}/responses"), ("POST", "/api/responses/{response_id}/submit"),
    ("POST", "/api/responses/{response_id}/approve"), ("POST", "/api/responses/{response_id}/return"),
    ("POST", "/api/responses/{response_id}/send"), ("POST", "/api/responses/{response_id}/record-submission"),
}


_HEX = re.compile(r"[0-9a-fA-F]{16,}")


def leaks(text: str) -> list[str]:
    """Probe values found in a response. Hashes and ids (long hex runs) are dropped first, and a number only counts
    when it does not continue a longer number (e.g. the microseconds of a time): by chance either can contain a probe."""
    text = _HEX.sub("#", text)
    return [p for p in PROBES if re.search(r"(?<![0-9.])" + re.escape(p) if p[0].isdigit() else re.escape(p), text)]


@pytest.fixture(scope="module")
def loaded():
    wipe()
    demo.load("test loader")
    upload(c, "probe_event.csv", [{"sourcing_event_id": EVENT, "kind": "RFQ", "title": "Probe event", "owner": "buyer.one",
                                   "opening_at": iso(hours=-1), "closes_at": iso(hours=-2), "state": "closed", "sealed": "yes"}],
           "sourcing_event", "Commercially confidential")
    out = [upload(c, "probe_quote.csv", QUOTE, "supplier_bid_line", "Commercially confidential",
                  sourcing_event_id=EVENT, supplier_responses=True)]
    r = c.post("/api/ingest/file", files={"file": ("probe_quote_letter.txt", b"PROBE-DOC-TEXT unit price 98765.4321 EUR")},
               data={"classification": "Commercially confidential", "sourcing_event_id": EVENT, "supplier_responses": "true"})
    assert r.status_code == 200
    out.append(r.json())
    staged = c.post("/api/batches", files=[("files", ("probe_staged.csv", csv_bytes(
        [{**QUOTE[0], "Quote No": "Q-PROBE-3", "Price": 55555.55, "Remarks": "PROBE-STAGED-NOTE"}])))],
        data={"user": "tester", "mode": "review", "classification": "Commercially confidential",
              "sourcing_event_id": EVENT, "supplier_responses": "true"})
    assert staged.status_code == 200, staged.text
    out.append(staged.json())
    for o in out:   # the upload answers themselves must not echo sealed values
        assert not leaks(json.dumps(o, default=str)), leaks(json.dumps(o, default=str))
    db = get_db()
    assert db.records.count_documents({"record_type": "supplier_bid_line", "sourcing_event_id": EVENT}) == 2
    assert db.quarantine.count_documents({"record_type": "supplier_bid_line"}) == 1, "the negative price is quarantined"
    return staged.json()["_id"]


def _values() -> dict:
    db = get_db()
    registry.ensure_loaded()
    sealed_ids = [str(r["_id"]) for r in db.records.find({"record_type": "supplier_bid_line"}, {"_id": 1})]
    other_ids = [str(r["_id"]) for r in db.records.find({"record_type": {"$ne": "supplier_bid_line"}}, {"_id": 1}).limit(15)]
    return {
        "entity": sorted(e for e in ENTITIES if e != "other"),
        "rid": sealed_ids + other_ids + ["000000000000000000000000", "not-an-id"],
        "batch_id": [b["_id"] for b in db.ingest_batches.find({}, {"_id": 1})] + list(db.raw.distinct("batch_id")),
        "object_id": [o["_id"] for o in db.source_objects.find({}, {"_id": 1})],
        "sha256": list(db.documents.distinct("sha256")),
        "name": ["admin.js", "studio.js", "plan", "filter", "clean", "enrich", "audit", "monitor"],
        "opportunity_id": ["OPP-2026-0147", "OPP-2026-2001", "NOPE"],
        "template_id": ["TPL-001", "NOPE"],
        "response_id": [d["_id"] for d in db.responses.find({}, {"_id": 1})] + ["NOPE"],
        "pid": [p["id"] for p in json.loads(c.get("/api/governance/products").text)],
    }


def _queries(path: str) -> list[dict]:
    if path == "/api/entities/{entity}/records":
        return [{}, {"layer": "all"}, {"layer": "silver"}, {"sort": "-unit_price"}, {"unit_price__gt": "0"},
                {"unit_price__lt": "0", "layer": "all"}, {"q": "PROBE"}, {"q": "Probeville"}, {"ext.Secret Discount__exists": "true"},
                {"notes__contains": "PROBE"}, {"fields": "unit_price,notes,supplier"}]
    if path == "/api/entities/{entity}/aggregate":
        return [{}, {"metric": "sum", "field": "unit_price"}, {"metric": "max", "field": "unit_price", "layer": "all"},
                {"group_by": "unit_price"}, {"group_by": "notes", "layer": "all"}, {"group_by": "incoterm_place"},
                {"metric": "min", "field": "lead_time_days", "group_by": "supplier"}, {"date_field": "validity_until", "bucket": "month"},
                {"group_by": "ext.Secret Discount"}]
    if path == "/api/entities/{entity}/summary":
        return [{}, {"layer": "all"}]
    if path == "/api/governance/drill":
        return [{}, {"record_type": "supplier_bid_line"}, {"layer": "quarantine"}, {"issue": "OUT_OF_RANGE"}, {"gold": "true"},
                {"product": "sourcing"}]
    if path == "/api/governance/quarantine":
        return [{}, {"status": "all"}]
    if path == "/api/governance/diagnose":
        return [{"entities": "supplier_bid_line,sourcing_event"}]
    if path in ("/api/audit", "/api/ai/calls", "/api/documents"):
        return [{"limit": "1000"}]
    return [{}]


def walk(values: dict) -> list[tuple[str, int]]:
    """Call every GET route with every value of its path parameters. Returns (url, status) seen."""
    seen = []
    for r in app.routes:
        if not isinstance(r, APIRoute) or "GET" not in r.methods:
            continue
        params = re.findall(r"{(\w+)}", r.path)
        urls = [r.path]
        for p in params:
            assert p in values, f"the route walk has no values for {{{p}}} in {r.path}: add them to _values()"
            urls = [u.replace("{" + p + "}", str(v), 1) for u in urls for v in values[p]]
        for u in urls:
            for q in _queries(r.path):
                resp = c.get(u, params=q)
                body = resp.text
                found = leaks(body)
                assert not found, f"GET {u} {q} -> {resp.status_code} reveals sealed values {found}: {body[:400]}"
                seen.append((u, resp.status_code))
    return seen


def test_every_route_is_walked_or_declared():
    declared = CALLED | WRITES
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        for m in r.methods - {"GET", "HEAD"}:
            assert (m, r.path) in declared, f"{m} {r.path} is a new route: add it to CALLED (walked) or WRITES in this test"


def test_no_route_reveals_a_sealed_price_before_the_opening(loaded):
    values = _values()
    seen = walk(values)
    assert len(seen) > 300
    ok = {u for u, s in seen if s == 200}
    assert "/api/entities/supplier_bid_line/records" in ok
    # the non-GET routes that return views
    bodies = [c.post("/api/ask", json={"question": "What did the suppliers quote, and the lead times?"}).text,
              c.post("/api/governance/run").text]
    for oid in values["object_id"]:
        bodies.append(c.post(f"/api/objects/{oid}/accept-high-confidence", json={"user": "tester", "minimum": 101}).text)
        bodies.append(c.patch(f"/api/objects/{oid}/entity", json={"user": "tester", "entity": "supplier_bid_line"}).text)
    bodies.append(c.post(f"/api/batches/{loaded}/publish", json={"user": "tester"}).text)
    for b in bodies:
        assert not leaks(b), leaks(b)
    # after publishing the staged responses, walk again: still sealed
    walk(_values())


def test_redacted_rows_show_supplier_and_receipt_but_not_terms(loaded):
    rows = c.get("/api/entities/supplier_bid_line/records", params={"sourcing_event_id": EVENT, "layer": "all"}).json()["rows"]
    assert {r["supplier"] for r in rows} >= {"Probe Supplier Inc"}
    r = next(x for x in rows if x["supplier"] == "Probe Supplier Inc")
    for f in access.sealed_spec("supplier_bid_line")["fields"]:
        assert r[f] is None, f
    assert not [k for k in r if k.startswith("ext.")]
    assert r["_meta"]["redacted"]["fields"] and "sealed until" in r["_meta"]["redacted"]["reason"]
    # filtering or sorting on a sealed field only sees unsealed records: nothing from this event
    assert c.get("/api/entities/supplier_bid_line/records", params={"unit_price__gt": "0", "sourcing_event_id": EVENT}).json()["total"] == 0
    agg = c.get("/api/entities/supplier_bid_line/aggregate", params={"metric": "sum", "field": "unit_price",
                                                                      "sourcing_event_id": EVENT}).json()
    assert agg["rows"] == []
    # counting bids per supplier touches no sealed field and works
    agg = c.get("/api/entities/supplier_bid_line/aggregate", params={"group_by": "supplier", "sourcing_event_id": EVENT}).json()
    assert {r["supplier"] for r in agg["rows"]} == {"Probe Supplier Inc"}


def test_opening_is_refused_before_opening_at_and_audited_after(loaded):
    ev = {e["sourcing_event_id"]: e for e in c.get("/api/sourcing-events/openings").json()}
    assert ev[EVENT]["state"] == "sealed" and ev[EVENT]["can_open_now"] and ev[EVENT]["bids"] == 3
    assert ev["SE-2026-032"]["can_open_now"] is False
    r = c.post("/api/sourcing-events/SE-2026-032/open", json={"user": "opener.one"})   # demo event opening in 16 days
    assert r.status_code == 409 and "sealed until the opening" in r.json()["detail"]
    assert c.post("/api/sourcing-events/NOPE/open", json={"user": "opener.one"}).status_code == 404
    before = get_db().audit.count_documents({"action": "sealed_opening"})
    r = c.post(f"/api/sourcing-events/{EVENT}/open", json={"user": "opener.one"})
    assert r.status_code == 200 and r.json()["opened_by"] == ["opener.one"]
    assert {e["sourcing_event_id"]: e for e in c.get("/api/sourcing-events/openings").json()}[EVENT]["state"] == "opened"
    e = get_db().audit.find_one({"action": "sealed_opening"}, sort=[("seq", -1)])
    assert get_db().audit.count_documents({"action": "sealed_opening"}) == before + 1
    assert e["detail"]["sourcing_event_id"] == EVENT and audit.verify()["ok"]


def test_positive_control_after_opening_the_values_are_readable(loaded):
    if EVENT not in access.unsealed_events():
        access.open_event(EVENT, "opener.one")
    body = c.get("/api/entities/supplier_bid_line/records", params={"sourcing_event_id": EVENT, "layer": "all"}).text
    assert "98765.4321" in body and "PROBE-SEALED-NOTE" in body and "Probeville" in body and "PROBE-UNMAPPED-33" in body
    docs = [d for d in c.get("/api/documents").json() if d["filename"] == "probe_quote_letter.txt"]
    assert docs and docs[0]["content_available"]
    assert b"PROBE-DOC-TEXT" in c.get(f"/api/documents/{docs[0]['sha256']}/content").content
    # other demo events stay sealed
    other = c.get("/api/entities/supplier_bid_line/records", params={"sourcing_event_id": "SE-2026-032"}).json()["rows"]
    assert other and all(r["unit_price"] is None for r in other)
