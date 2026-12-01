"""The bid workflow as configuration: set up once, then changed only with a Manager's and a Director's
approval; check modes and approver groups take effect; the inline actions leave no check a dead end."""
import copy

import pytest
from fastapi.testclient import TestClient

from app import auth, workflow
from app.db import get_db
from app.main import app

from .util import iso, upload, wipe

c = TestClient(app)
OPP = "OPP-C-1"


@pytest.fixture(autouse=True)
def clean():
    wipe()
    auth.ensure_bootstrap()
    upload(c, "opp.csv", [{"opportunity_id": OPP, "title": "Valve body, 30 EA", "stage": "Engineering", "due_at": iso(20)}],
           "opportunity", "Commercially confidential")


def cfg():
    return c.get("/api/workflow/config").json()


def definition():
    return copy.deepcopy(cfg()["active"]["definition"])


def test_set_up_once_then_changes_need_a_manager_and_a_director():
    o = cfg()
    assert o["configured"] is False and o["active"]["status"] == "default"
    d = definition()
    d["stages"]["Engineering"]["target_days"] = 4
    assert c.post("/api/workflow/config/propose", json={"user": "ops", "definition": d, "reason": "x"}).status_code == 422   # not set up yet
    r = c.post("/api/workflow/config/setup", json={"user": "ops.lead", "definition": d})
    assert r.status_code == 200 and r.json()["configured"] and r.json()["active"]["version"] == 1
    assert workflow.settings()["target_days"]["Engineering"] == 4
    assert c.post("/api/workflow/config/setup", json={"user": "ops.lead", "definition": d}).status_code == 422             # only once
    # a change: proposal with a reason, waiting
    d["stages"]["Engineering"]["target_days"] = 5
    d["stages"]["Production"]["label"] = "3. Production planning"
    assert c.post("/api/workflow/config/propose", json={"user": "ops.lead", "definition": d}).status_code == 422          # reason needed
    p = c.post("/api/workflow/config/propose", json={"user": "ops.lead", "definition": d, "reason": "forging RFQs take longer"}).json()
    v = p["proposal"]["version"]
    assert v == 2 and p["changes"] == ["2. Engineering review: target days 4 → 5", "3. Production planning: name 3. Production input → 3. Production planning"]
    assert workflow.settings()["target_days"]["Engineering"] == 4, "not in force before both approvals"
    assert c.post("/api/workflow/config/propose", json={"user": "x", "definition": d, "reason": "r"}).status_code == 422   # one at a time
    # approvals: not the proposer, not the same person twice, one Manager and one Director
    assert c.post(f"/api/workflow/changes/{v}/approve", json={"user": "ops.lead", "role": "Manager"}).status_code == 403
    assert c.post(f"/api/workflow/changes/{v}/approve", json={"user": "mia", "role": "Chief"}).status_code == 422
    assert c.post(f"/api/workflow/changes/{v}/approve", json={"user": "mia", "role": "Manager", "comment": "ok"}).status_code == 200
    assert c.post(f"/api/workflow/changes/{v}/approve", json={"user": "ned", "role": "Manager"}).status_code == 422       # already has one
    assert c.post(f"/api/workflow/changes/{v}/approve", json={"user": "mia", "role": "Director"}).status_code == 403      # two people
    assert workflow.settings()["target_days"]["Engineering"] == 4
    r = c.post(f"/api/workflow/changes/{v}/approve", json={"user": "dee", "role": "Director"}).json()
    assert r["active"]["version"] == 2 and r["proposal"] is None
    assert workflow.settings()["target_days"]["Engineering"] == 5 and workflow.label("Production") == "3. Production planning"
    assert [h["status"] for h in r["history"]] == ["active", "superseded"]
    acts = [a["action"] for a in get_db().audit.find({"action": {"$regex": "^workflow_config"}}).sort("seq", 1)]
    assert acts == ["workflow_config_setup", "workflow_config_proposed", "workflow_config_approved", "workflow_config_approved",
                    "workflow_config_activated"]


def test_a_change_can_be_rejected():
    c.post("/api/workflow/config/setup", json={"user": "ops.lead", "definition": definition()})
    d = definition()
    d["due_soon_days"] = 7
    v = c.post("/api/workflow/config/propose", json={"user": "ops.lead", "definition": d, "reason": "earlier warning"}).json()["proposal"]["version"]
    assert c.post(f"/api/workflow/changes/{v}/reject", json={"user": "dee"}).status_code == 422
    r = c.post(f"/api/workflow/changes/{v}/reject", json={"user": "dee", "reason": "3 days is enough"}).json()
    assert r["proposal"] is None and r["history"][0]["status"] == "rejected" and workflow.settings()["due_soon_days"] == 3


def test_check_modes_take_effect():
    assert c.post(f"/api/opportunities/{OPP}/approve", json={"user": "eng"}).status_code == 409       # no process plan
    d = definition()
    d["stages"]["Engineering"]["checks"] = {"plan_exists": "advisory", "ops_sourced": "off"}
    c.post("/api/workflow/config/setup", json={"user": "ops.lead", "definition": d})
    v = c.get(f"/api/opportunities/{OPP}/workflow").json()
    assert [(x["id"], x["mode"], x["warning"]) for x in v["checks"]] == [("plan_exists", "advisory", True)] and v["can_approve"]
    assert c.post(f"/api/opportunities/{OPP}/approve", json={"user": "eng"}).status_code == 200
    bad = definition()
    bad["stages"]["Finance"]["checks"]["prices_exist"] = "sometimes"
    bad["stages"]["Review"]["target_days"] = 0
    r = c.post("/api/workflow/config/propose", json={"user": "x", "definition": bad, "reason": "r"})
    assert r.status_code == 422 and "target days" in r.json()["detail"] and "required, advisory or off" in r.json()["detail"]


def test_inline_actions_take_a_request_to_submitted_without_loading_files():
    upload(c, "wc.csv", [{"work_card_id": "WC-9", "version": 1, "seq": s, "machine_id": m, "crew": cr, "run_hrs_per_unit": run,
                          "description": d} for s, m, cr, run, d in [(10, "M-CNC5-1", 2, 0.5, "CNC machine"), (20, "", 1, 0.25, "Deburr")]],
           "work_card_operation", "Internal")
    v = c.get(f"/api/opportunities/{OPP}/workflow").json()
    assert v["step"]["label"] == "2. Engineering review" and v["blocking"] == ["A process plan exists", "Every operation comes from a work card or is described"]
    v = c.post(f"/api/opportunities/{OPP}/process-plan", json={"user": "eng", "work_card_id": "WC-9"}).json()
    assert v["can_approve"]
    ops = sorted(get_db().records.find({"record_type": "process_plan_line", "opportunity_id": OPP}), key=lambda r: r["seq"])
    assert [(o["labor_hrs"], o["machine_hrs"]) for o in ops] == [(1.0, 0.5), (0.25, 0)]          # 0.5 h x 2 operators
    c.post(f"/api/opportunities/{OPP}/approve", json={"user": "eng"})
    assert c.post(f"/api/opportunities/{OPP}/delivery", json={"user": "prod", "date": "2027-05-28"}).status_code == 409   # constraint needed
    c.post(f"/api/opportunities/{OPP}/delivery", json={"user": "prod", "date": "2027-05-28", "constraint": "forging lead time"})
    assert c.post(f"/api/opportunities/{OPP}/approve", json={"user": "prod"}).status_code == 200
    assert c.post(f"/api/opportunities/{OPP}/costs", json={"user": "fin", "category": "direct labor", "amount": "abc"}).status_code == 409
    c.post(f"/api/opportunities/{OPP}/costs", json={"user": "fin", "category": "direct labor", "amount": 1880, "basis": "hours x rate"})
    v = c.post(f"/api/opportunities/{OPP}/price", json={"user": "fin", "total_price": 9800, "first_unit_price": 4100}).json()
    assert v["can_approve"] and "total 9,800.00" in next(x["detail"] for x in v["checks"] if x["id"] == "prices_exist")
    assert c.post(f"/api/opportunities/{OPP}/approve", json={"user": "fin"}).status_code == 200
    assert c.post(f"/api/opportunities/{OPP}/approve", json={"user": "director"}).json()["stage"] == "Submitted"
    assert all(r["classification"] == "Commercially confidential" and r["scope"] == {"opportunity_id": OPP}
               for r in get_db().records.find({"opportunity_id": OPP, "record_type": {"$in": ["process_plan_line", "cost_element", "price_line"]}}))


@pytest.fixture
def signed_in_users(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("PIONEER_ADMIN_USER", "chief")
    monkeypatch.setenv("PIONEER_ADMIN_PASSWORD", "Admin-passcode-2026")
    get_db().users.delete_many({})
    auth.ensure_bootstrap()
    admin = TestClient(app)
    admin.post("/api/auth/login", json={"username": "chief", "passcode": "Admin-passcode-2026"})
    admin.patch("/api/admin/users/chief", json={"clearances": ["Public", "Internal", "Commercially confidential"], "org_wide": True})

    def user(name, groups):
        TestClient(app).post("/api/auth/request-access", json={"username": name, "email": f"{name}@example.com", "department": "Ops",
                                                               "passcode": "Member-passcode-2026"})
        admin.post(f"/api/admin/users/{name}/approve", json={"groups": groups})
        admin.patch(f"/api/admin/users/{name}", json={"clearances": ["Public", "Internal", "Commercially confidential"], "org_wide": True})
        u = TestClient(app)
        u.post("/api/auth/login", json={"username": name, "passcode": "Member-passcode-2026"})
        return u
    return admin, user


def test_with_sign_in_on_only_managers_and_directors_approve_and_groups_approve_stages(signed_in_users):
    admin, user = signed_in_users
    ops = user("ops", ["Data stewards", "Bid team"])
    mgr, dirc, eng = user("mia", ["Managers"]), user("dee", ["Directors"]), user("eve", ["Bid team"])
    d = ops.get("/api/workflow/config").json()["active"]["definition"]
    assert ops.post("/api/workflow/config/setup", json={"user": "ops", "definition": d}).status_code == 200
    d["stages"]["Engineering"]["approver_group"] = "Data stewards"
    v = ops.post("/api/workflow/config/propose", json={"user": "ops", "definition": d, "reason": "engineering sign-off"}).json()["proposal"]["version"]
    assert eng.post("/api/workflow/config/propose", json={"user": "eve", "definition": d, "reason": "r"}).status_code == 403   # no configuration module
    assert eng.post(f"/api/workflow/changes/{v}/approve", json={"user": "eve", "role": "Manager"}).status_code == 403
    assert dirc.post(f"/api/workflow/changes/{v}/approve", json={"user": "dee", "role": "Manager"}).status_code == 403          # wrong group
    assert mgr.post(f"/api/workflow/changes/{v}/approve", json={"user": "typed name", "role": "Manager"}).status_code == 200
    assert dirc.post(f"/api/workflow/changes/{v}/approve", json={"user": "dee", "role": "Director"}).status_code == 200
    a = get_db().workflow_config.find_one({"_id": v})
    assert a["status"] == "active" and [x["by"] for x in a["approvals"]] == ["mia", "dee"]           # the accounts, not typed names
    # the Engineering stage is now approved only by the Data stewards group
    w = eng.get(f"/api/opportunities/{OPP}/workflow").json()
    assert w["step"]["approver_group"] == "Data stewards" and w["may_approve"] is False
    d2 = ops.get("/api/workflow/config").json()["active"]["definition"]
    assert d2["stages"]["Engineering"]["approver_group"] == "Data stewards"
