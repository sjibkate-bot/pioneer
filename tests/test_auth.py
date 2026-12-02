"""Sign-in, access requests, approval, module access, passcode resets, lockout and the admin console
(copied from Maestro-SC, adapted to Pioneer's modules and the need-to-know attributes)."""
import pytest
from fastapi.testclient import TestClient

from app import auth
from app.db import get_db
from app.main import app

from .util import wipe

ADMIN_PW = "Admin-passcode-2026"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("PIONEER_ADMIN_USER", "chief")
    monkeypatch.setenv("PIONEER_ADMIN_PASSWORD", ADMIN_PW)
    wipe()
    auth.ensure_bootstrap()


def client():
    return TestClient(app, follow_redirects=False)


def signed_in(user, pw):
    c = client()
    r = c.post("/api/auth/login", json={"username": user, "passcode": pw})
    assert r.status_code == 200, r.text
    return c


def test_everything_needs_sign_in():
    c = client()
    assert c.get("/api/entities/opportunity/records").status_code == 401
    r = c.get("/governance")
    assert r.status_code in (302, 307) and r.headers["location"].startswith("/login?next=/governance")
    assert c.get("/login").status_code == 200 and c.get("/api/health").status_code == 200


def test_admin_sign_in_logout_and_log():
    c = client()
    assert c.post("/api/auth/login", json={"username": "chief", "passcode": "wrong-one-123"}).status_code == 401
    c = signed_in("chief", ADMIN_PW)
    me = c.get("/api/auth/me").json()
    assert me["role"] == "ADMIN" and "admin" in me["modules"] and "sell" in me["modules"] and "buy" in me["modules"]
    assert me["clearances"] == ["Public", "Internal"] and me["org_wide"] is False
    assert c.get("/api/governance/overview").status_code == 200
    c.post("/api/auth/logout")
    assert c.get("/api/governance/overview").status_code == 401
    events = [(e["event"], e["ok"]) for e in get_db().auth_log.find().sort("at", 1)]
    assert events == [("sign_in", False), ("sign_in", True), ("sign_out", True)]


def test_request_access_approval_and_module_access():
    c = client()
    bad = c.post("/api/auth/request-access", json={"username": "ana", "email": "ana@example.com", "department": "Bids", "passcode": "short"})
    assert bad.status_code == 422 and "10 characters" in bad.json()["detail"]
    r = c.post("/api/auth/request-access", json={"username": "ana", "email": "ana@example.com", "department": "Bids", "passcode": "Bid-manager-2026"})
    assert r.json()["status"] == "PENDING"
    assert c.post("/api/auth/request-access", json={"username": "ana", "email": "x@example.com", "department": "x", "passcode": "Another-pass-22"}).status_code == 422
    r = c.post("/api/auth/login", json={"username": "ana", "passcode": "Bid-manager-2026"})
    assert r.status_code == 401 and "waiting" in r.json()["detail"]
    admin = signed_in("chief", ADMIN_PW)
    assert [u["username"] for u in admin.get("/api/admin/users").json() if u["status"] == "PENDING"] == ["ana"]
    assert admin.post("/api/admin/users/ana/approve", json={"groups": ["Nope"]}).status_code == 422
    assert admin.post("/api/admin/users/ana/approve", json={"groups": ["Bid team"]}).status_code == 200
    ana = signed_in("ana", "Bid-manager-2026")
    assert ana.get("/api/auth/me").json()["modules"] == ["sell", "ai"]
    assert ana.get("/api/entities/opportunity/records").status_code == 200
    assert ana.get("/api/governance/overview").status_code == 403 and ana.get("/api/audit/verify").status_code == 403
    assert ana.get("/api/batches").status_code == 403 and ana.get("/api/admin/users").status_code == 403
    assert ana.get("/api/alerts").status_code == 200        # the alert bar works for everyone
    r = ana.get("/governance")
    assert r.status_code in (302, 307) and "denied=governance" in r.headers["location"]
    # the audit log records the signed-in account next to the typed name
    ana.post("/api/ask", json={"question": "Which bids are due this week?"})
    admin.post("/api/admin/users/ana/approve", json={"groups": ["Bid team", "Data stewards"]})
    ana = signed_in("ana", "Bid-manager-2026")
    ana.post("/api/packs/commercial/enable", json={"user": "typed name"})
    a = get_db().audit.find_one({"action": "pack_enabled", "detail.pack": "commercial"})
    assert a["user"] == "typed name" and a["account"] == "ana"


def test_admin_sets_need_to_know_attributes():
    admin = signed_in("chief", ADMIN_PW)
    client().post("/api/auth/request-access", json={"username": "dee", "email": "dee@example.com", "department": "Bids", "passcode": "Bid-member-2026"})
    admin.post("/api/admin/users/dee/approve", json={"groups": ["Bid team"]})
    r = admin.patch("/api/admin/users/dee", json={"clearances": ["cui", "Public", "internal"], "cui_trained": True, "facilities": ["NPW-MF"]})
    assert r.status_code == 200 and r.json()["clearances"] == ["Public", "Internal", "CUI"] and r.json()["cui_trained"]
    assert admin.patch("/api/admin/users/dee", json={"clearances": ["Top Secret"]}).status_code == 422
    assert admin.patch("/api/admin/users/dee", json={"org_wide": "yes"}).status_code == 422
    assert get_db().audit.find_one({"action": "user_updated", "detail.user": "dee"})


def test_reset_passcode_with_admin_issued_code():
    admin = signed_in("chief", ADMIN_PW)
    client().post("/api/auth/request-access", json={"username": "bob", "email": "bob@example.com", "department": "Sourcing", "passcode": "Depot-planner-77"})
    admin.post("/api/admin/users/bob/approve", json={"groups": ["Sourcing team"]})
    bo = signed_in("bob", "Depot-planner-77")
    c = client()
    same = c.post("/api/auth/reset-request", json={"username": "bob", "email": "wrong@example.com"}).json()
    assert same == c.post("/api/auth/reset-request", json={"username": "bob", "email": "bob@example.com"}).json()  # no account discovery
    assert [r["username"] for r in admin.get("/api/admin/reset-requests").json()] == ["bob"]
    code = admin.post("/api/admin/users/bob/reset-code").json()["code"]
    assert c.post("/api/auth/reset", json={"username": "bob", "code": "AAAA-BBBB-CCCC", "passcode": "New-passcode-88"}).status_code == 401
    assert c.post("/api/auth/reset", json={"username": "bob", "code": code.lower(), "passcode": "New-passcode-88"}).status_code == 200
    assert bo.get("/api/entities/sourcing_event/records").status_code == 401   # signed out everywhere
    assert c.post("/api/auth/reset", json={"username": "bob", "code": code, "passcode": "Other-passcode-99"}).status_code == 401  # once
    assert c.post("/api/auth/login", json={"username": "bob", "passcode": "Depot-planner-77"}).status_code == 401
    signed_in("bob", "New-passcode-88")


def test_lockout_disable_and_admin_safeguards():
    c = client()
    for _ in range(5):
        c.post("/api/auth/login", json={"username": "chief", "passcode": "wrong-one-123"})
    r = c.post("/api/auth/login", json={"username": "chief", "passcode": ADMIN_PW})
    assert r.status_code == 401 and "Too many" in r.json()["detail"]
    get_db().users.update_one({"_id": "chief"}, {"$set": {"locked_until": None}})
    admin = signed_in("chief", ADMIN_PW)
    assert "remove your own" in admin.patch("/api/admin/users/chief", json={"role": "USER"}).json()["detail"]
    client().post("/api/auth/request-access", json={"username": "cyd", "email": "cyd@example.com", "department": "IT", "passcode": "Viewer-account-5"})
    admin.post("/api/admin/users/cyd/approve", json={"groups": ["Viewers"]})
    cy = signed_in("cyd", "Viewer-account-5")
    assert admin.patch("/api/admin/users/cyd", json={"status": "DISABLED"}).status_code == 200
    assert cy.get("/api/entities/opportunity/records").status_code == 401
    # groups: create, give a module, delete only when empty
    assert admin.put("/api/admin/groups/Auditors", json={"modules": ["governance"]}).json()["modules"] == ["governance"]
    assert admin.put("/api/admin/groups/Bad", json={"modules": ["nope"]}).status_code == 422
    assert admin.delete("/api/admin/groups/Viewers").status_code == 422
    assert admin.delete("/api/admin/groups/Auditors").status_code == 200


def test_change_passcode_and_generated_first_admin(monkeypatch):
    admin = signed_in("chief", ADMIN_PW)
    assert admin.post("/api/auth/change-passcode", json={"current": "nope", "passcode": "Brand-new-pass-1"}).status_code == 401
    assert admin.post("/api/auth/change-passcode", json={"current": ADMIN_PW, "passcode": "Brand-new-pass-1"}).status_code == 200
    signed_in("chief", "Brand-new-pass-1")
    # without a configured passcode the first admin gets a random one and must change it
    get_db().users.delete_many({})
    monkeypatch.delenv("PIONEER_ADMIN_PASSWORD")
    auth.ensure_bootstrap()
    u = get_db().users.find_one({"_id": "chief"})
    assert u["must_change"] and u["role"] == "ADMIN"


def test_first_run_setup_creates_the_administrator_once(monkeypatch):
    get_db().users.delete_many({})
    monkeypatch.delenv("PIONEER_ADMIN_PASSWORD")
    # not allowed unless the deployment says so: a server keeps the configured / generated administrator
    assert client().get("/api/auth/setup").json()["needed"] is False
    assert client().post("/api/auth/setup", json={"username": "boss", "passcode": "Strong-pass-123"}).status_code == 401
    monkeypatch.setenv("PIONEER_FIRST_RUN_SETUP", "true")
    auth.ensure_bootstrap()
    assert not get_db().users.find_one({}), "with first-run setup on, no random administrator is made"
    assert client().get("/api/auth/setup").json()["needed"] is True
    c = client()
    assert c.post("/api/auth/setup", json={"username": "boss", "passcode": "short"}).status_code == 422
    r = c.post("/api/auth/setup", json={"username": "boss", "display_name": "Jordan Reyes", "email": "boss@example.com", "passcode": "Strong-pass-123"})
    assert r.status_code == 200 and r.json()["role"] == "ADMIN" and "admin" in r.json()["modules"]
    assert c.get("/api/admin/users").status_code == 200                       # signed in straight away
    assert client().get("/api/auth/setup").json()["needed"] is False
    again = client().post("/api/auth/setup", json={"username": "mallory", "passcode": "Strong-pass-456"})
    assert again.status_code == 401 and not get_db().users.find_one({"_id": "mallory"})
    assert get_db().auth_log.find_one({"event": "first_run_setup", "username": "boss"})


def test_admin_adds_a_user_with_a_temporary_password(monkeypatch):
    admin = signed_in("chief", ADMIN_PW)
    body = {"username": "j.reyes", "display_name": "Jordan Reyes", "email": "j.reyes@example.com", "department": "Contracts",
            "role": "USER", "groups": ["Bid team"], "clearances": ["Public", "Internal", "Commercially confidential"]}
    assert admin.post("/api/admin/users", json={**body, "groups": []}).status_code == 422          # needs a group
    assert admin.post("/api/admin/users", json={**body, "email": "nope"}).status_code == 422
    r = admin.post("/api/admin/users", json=body)
    assert r.status_code == 200, r.text
    tmp = r.json()["temporary_password"]
    assert r.json()["must_change"] and r.json()["clearances"] == ["Public", "Internal", "Commercially confidential"]
    assert admin.post("/api/admin/users", json=body).status_code == 422                            # taken
    assert "temporary_password" not in str(admin.get("/api/admin/users").json())
    # with the temporary password: nothing but changing it
    u = signed_in("j.reyes", tmp)
    assert u.get("/api/auth/me").json()["must_change"] is True
    r = u.get("/api/opportunities/OPP-1/workflow")
    assert r.status_code == 403 and "temporary password" in r.json()["detail"]
    assert u.post("/api/auth/change-passcode", json={"current": tmp, "passcode": "Jordans-own-pass-9"}).status_code == 200
    assert u.get("/api/auth/me").json()["must_change"] is False
    assert u.get("/api/opportunities/OPP-1/workflow").status_code == 404                           # now an ordinary bid-team user
    signed_in("j.reyes", "Jordans-own-pass-9")
    # only administrators add users
    assert u.post("/api/admin/users", json={**body, "username": "x.y"}).status_code == 403
    assert get_db().audit.find_one({"action": "user_created", "detail.user": "j.reyes"})


def test_access_request_keeps_the_name_given():
    c = client()
    assert c.post("/api/auth/request-access", json={"username": "sam.lee", "display_name": "Sam Lee", "email": "sam@example.com",
                                                    "department": "Sourcing", "passcode": "Sams-pass-1234"}).status_code == 200
    assert get_db().users.find_one({"_id": "sam.lee"})["display_name"] == "Sam Lee"


def test_first_run_setup_replaces_a_generated_admin_nobody_used(monkeypatch):
    """Earlier starts generated an administrator with a random password written only to the server log;
    locally the setup page takes over from it, but never from one that has been used."""
    get_db().users.delete_many({})
    monkeypatch.delenv("PIONEER_ADMIN_PASSWORD")
    monkeypatch.setenv("PIONEER_ADMIN_USER", "admin")
    auth.ensure_bootstrap()                                                 # the old behaviour: generated admin
    assert get_db().users.find_one({"_id": "admin"})["approved_by"] == "bootstrap"
    assert client().get("/api/auth/setup").json()["needed"] is False        # no first-run setting: unchanged
    monkeypatch.setenv("PIONEER_FIRST_RUN_SETUP", "true")
    assert client().get("/api/auth/setup").json()["needed"] is True
    r = client().post("/api/auth/setup", json={"username": "admin", "passcode": "My-own-pass-2026"})
    assert r.status_code == 200 and r.json()["must_change"] is False
    assert get_db().users.count_documents({}) == 1 and get_db().users.find_one({"_id": "admin"})["approved_by"] == "first-run setup"
    signed_in("admin", "My-own-pass-2026")
    # a generated admin that has signed in is never replaced
    get_db().users.delete_many({}); get_db().settings.delete_many({})
    monkeypatch.delenv("PIONEER_FIRST_RUN_SETUP")
    auth.ensure_bootstrap()
    get_db().users.update_one({"_id": "admin"}, {"$set": {"last_login": auth.now()}})
    monkeypatch.setenv("PIONEER_FIRST_RUN_SETUP", "true")
    assert client().get("/api/auth/setup").json()["needed"] is False
    assert client().post("/api/auth/setup", json={"username": "x.y.z", "passcode": "Another-pass-99"}).status_code == 401


def test_only_administrators_learn_how_much_is_hidden_from_them():
    from tests.util import upload
    admin = signed_in("chief", ADMIN_PW)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("AUTH_ENABLED", "false")
        upload(TestClient(app), "opp.csv", [{"opportunity_id": "OPP-H-1", "title": "Hidden", "stage": "New"}], "opportunity", "Commercially confidential")
    s = admin.get("/api/access/summary").json()
    assert s["clearances"] == ["Public", "Internal"] and s["hidden"]["clearance"] == {"Commercially confidential": 1}
    # granting themselves access is the ordinary, audited user update
    assert admin.patch("/api/admin/users/chief", json={"clearances": ["Public", "Internal", "Commercially confidential"], "org_wide": True}).status_code == 200
    assert admin.get("/api/access/summary").json()["hidden"]["total"] == 0
    assert get_db().audit.find_one({"action": "user_updated", "detail.user": "chief"})
    # an ordinary user sees only their own access, never whether anything is hidden
    body = {"username": "plain.user", "email": "p@example.com", "role": "USER", "groups": ["Bid team"]}
    tmp = admin.post("/api/admin/users", json=body).json()["temporary_password"]
    u = signed_in("plain.user", tmp)
    u.post("/api/auth/change-passcode", json={"current": tmp, "passcode": "Plain-user-pass-1"})
    s = u.get("/api/access/summary").json()
    assert "hidden" not in s and s["clearances"] == ["Public", "Internal"]
