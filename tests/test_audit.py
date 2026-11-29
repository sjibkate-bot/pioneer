"""Tamper-evident audit (DESIGN.md 6.4, Phase 1 "done when"): verify detects an edited entry."""
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import audit, governance, storage
from app.db import get_db
from app.main import app

from .util import wipe

c = TestClient(app)


@pytest.fixture(autouse=True)
def clean():
    wipe()
    for n in storage.backend().list_named(audit.ANCHOR_PREFIX):     # anchors of earlier tests
        p = storage.backend()._named(n)
        p.chmod(0o644)
        p.unlink()


def entries(n=5):
    for i in range(n):
        governance.audit("test_action", "tester", {"i": i, "note": f"entry {i}"})


def test_chain_links_every_entry():
    entries()
    rows = list(get_db().audit.find({}).sort("seq", 1))
    assert [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
    assert rows[0]["prev_hash"] == audit.GENESIS
    for a, b in zip(rows, rows[1:]):
        assert b["prev_hash"] == a["hash"]
    v = c.get("/api/audit/verify").json()
    assert v["ok"] and v["entries"] == len(rows) and v["first_break"] is None and v["head"]["hash"] == rows[-1]["hash"]


def test_verify_detects_an_edited_entry():
    entries()
    db = get_db()
    target = db.audit.find_one({"action": "test_action", "detail.i": 2})
    db.audit.update_one({"_id": target["_id"]}, {"$set": {"detail.note": "quietly changed"}})
    v = c.get("/api/audit/verify").json()
    assert v["ok"] is False
    assert v["first_break"]["seq"] == target["seq"] and "edited" in v["first_break"]["problem"]


def test_verify_detects_a_changed_user_and_a_removed_entry():
    entries()
    db = get_db()
    t = db.audit.find_one({"detail.i": 1})
    db.audit.update_one({"_id": t["_id"]}, {"$set": {"user": "someone else"}})
    assert c.get("/api/audit/verify").json()["first_break"]["seq"] == t["seq"]
    db.audit.update_one({"_id": t["_id"]}, {"$set": {"user": "tester"}})
    assert c.get("/api/audit/verify").json()["ok"]
    t3 = db.audit.find_one({"detail.i": 3})
    db.audit.delete_one({"_id": t3["_id"]})
    v = c.get("/api/audit/verify").json()
    assert not v["ok"] and v["first_break"]["expected_seq"] == t3["seq"] and "missing" in v["first_break"]["problem"]


def test_rewriting_the_whole_chain_is_caught_by_the_anchor():
    entries()
    a = audit.anchor(date(2026, 11, 28))
    assert a and c.get("/api/audit/verify").json()["anchors"][0]["ok"]
    # an attacker with database access edits an entry and recomputes every hash after it
    db = get_db()
    rows = list(db.audit.find({}).sort("seq", 1))
    rows[1]["detail"] = {"i": 0, "note": "rewritten"}
    prev = audit.GENESIS
    for r in rows:
        r["prev_hash"] = prev
        r["hash"] = audit.entry_hash(prev, r)
        db.audit.replace_one({"_id": r["_id"]}, r)
        prev = r["hash"]
    v = c.get("/api/audit/verify").json()
    assert v["ok"] is False and "rewritten" in v["first_break"]["problem"]
    # the anchor is retention-locked: it cannot be overwritten to match
    with pytest.raises(PermissionError):
        storage.backend().put_named(f"{audit.ANCHOR_PREFIX}2026-11-28.json", json.dumps({"seq": 1, "hash": "x"}).encode())


def test_copied_maestro_audit_calls_go_through_the_chain():
    c.post("/api/packs/commercial/enable", json={"user": "tester"})
    e = get_db().audit.find_one({"action": "pack_enabled", "detail.pack": "commercial"})
    assert e and e["seq"] >= 1 and len(e["hash"]) == 64
    assert c.get("/api/audit", params={"limit": 3}).json()[0]["seq"] == get_db().audit.count_documents({})
