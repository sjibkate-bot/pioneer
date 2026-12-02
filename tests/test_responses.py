"""Response and Quotation with approval (responses.py): made only once the RFQ is set to BID and priced,
from a configurable template; preview, PDF / HTML download, approval by someone else, email (idempotent,
failed sends retryable), submissions recorded, CUI never emailed, nothing above the preparer's clearance
silently left out."""
import io

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app import access, responses
from app.db import get_db
from app.main import app

from .util import iso, upload, wipe

c = TestClient(app)
OPP = "OPP-R-1"
CC = "Commercially confidential"


def load(stage="Bid Approval", req_cls=CC):
    upload(c, "org.csv", [{"organisation_id": "ORG-EX", "name": "Example Aerostructures Ltd", "kind": "customer"}], "organisation", "Internal")
    upload(c, "contact.csv", [{"contact_id": "CT-EX-1", "organisation_id": "ORG-EX", "name": "Alex Morgan", "role": "buyer",
                               "email": "alex.morgan@example.com"}], "contact", "Internal")
    upload(c, "opp.csv", [{"opportunity_id": OPP, "customer_id": "ORG-EX", "title": "Bracket, mounting, 250 EA", "stage": stage,
                           "due_at": iso(20), "status": "on time"}], "opportunity", CC)
    upload(c, "tender.csv", [{"tender_id": "T-R-1", "opportunity_id": OPP, "rfq_number": "EX-RFQ-26-114", "buyer_contact_id": "CT-EX-1"}],
           "tender", CC, opportunity_id=OPP)
    upload(c, "lines.csv", [{"tender_line_id": "TL-R-1", "tender_id": "T-R-1", "opportunity_id": OPP, "line_number": "1", "part_number": "EX-1001-03",
                             "description": "Bracket, mounting, 7075-T6", "quantity": 250, "uom": "EA", "delivery_schedule": "120 days ARO"}],
           "tender_line", CC, opportunity_id=OPP)
    upload(c, "reqs.csv", [{"requirement_id": "RQ1", "tender_id": "T-R-1", "opportunity_id": OPP, "ref": "3.1",
                            "requirement_text": "Material per AMS-QQ-A-250/12", "mandatory": "yes"}], "requirement", req_cls, opportunity_id=OPP)
    upload(c, "disp.csv", [{"requirement_id": "RQ1", "opportunity_id": OPP, "disposition": "in-house", "evidence": "certified stock"}],
           "requirement_disposition", req_cls, opportunity_id=OPP)
    upload(c, "bv.csv", [{"bid_version_id": "BV-R", "bid_id": "B-R", "opportunity_id": OPP, "version": 1, "delivery_commitment_date": "2027-04-30",
                          "driving_constraint": "material lead time 60 days"}], "bid_version", CC, opportunity_id=OPP)
    upload(c, "price.csv", [{"bid_version_id": "BV-R", "opportunity_id": OPP, "tender_line_id": "TL-R-1", "quantity_break": 250,
                             "first_unit_price": 212.5, "additional_unit_price": 148, "total_price": 37064.5}], "price_line", CC, opportunity_id=OPP)
    c.put("/api/branding/profile", json={"user": "admin", "company_name": "Northfield Precision Works", "address": "1 Mill Road\nNorthfield",
                                         "contact_name": "Jordan Reyes", "contact_title": "Bid Manager", "contact_email": "bids@northfield.example"})


@pytest.fixture(autouse=True)
def clean():
    wipe()


def gen(user="bid.writer", **kw):
    return c.post(f"/api/opportunities/{OPP}/responses", json={"user": user, **kw})


def pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)


class FakeSMTP:
    sent, fail = [], False

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, u, p):
        pass

    def send_message(self, msg):
        if FakeSMTP.fail:
            raise OSError("relay refused")
        FakeSMTP.sent.append(msg)


def test_only_once_the_rfq_is_set_to_bid_and_priced():
    load(stage="Finance")
    r = c.get(f"/api/opportunities/{OPP}/responses").json()
    assert r["ready"] is False and "now at" in r["why_not"]
    assert gen().status_code == 409
    get_db().workflows.delete_many({})
    get_db().records.update_many({"record_type": "opportunity"}, {"$set": {"stage": "Bid Approval"}})
    assert c.get(f"/api/opportunities/{OPP}/responses").json()["ready"] is True
    assert c.post(f"/api/opportunities/{OPP}/no-bid", json={"user": "bm", "reason_code": "Capacity", "reason": "full"}).status_code == 200
    r = gen()
    assert r.status_code == 409 and "No Bid" in r.json()["detail"]


def test_generate_preview_download_approve_and_email(monkeypatch):
    load()
    r = gen()
    assert r.status_code == 200, r.text
    d = r.json()
    rid = d["response_id"]
    assert d["status"] == "draft" and d["classification"] == CC and d["revision"] == 1 and d["total_price"] == 37064.5
    assert d["snapshot"]["buyer"]["email"] == "alex.morgan@example.com" and d["snapshot"]["customer"]["name"] == "Example Aerostructures Ltd"
    # preview: cover, table of contents, compliance matrix, pricing, placeholders filled, DRAFT until approved
    h = c.get(f"/api/responses/{rid}/preview").text
    for s in ("Northfield Precision Works", "EX-RFQ-26-114", "Contents", "Compliance matrix", "Comply (in-house)", "37,064.50",
              "Dear Alex Morgan", "Jordan Reyes", responses.DRAFT_MARK, CC):
        assert s in h, s
    assert "{{" not in h
    q = c.get(f"/api/responses/{rid}/preview", params={"doc": "quotation"}).text
    assert f"Quotation Q-{OPP}-01" in q and "Net 30" in q
    pdf = c.get(f"/api/responses/{rid}/download", params={"user": "bid.writer"})
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content[:4] == b"%PDF" and "-DRAFT.pdf" in pdf.headers["content-disposition"]
    t = pdf_text(pdf.content)
    assert "Contents" in t and "Compliance matrix" in t and "Response to EX-RFQ-26-114" in t and "COMMERCIALLY CONFIDENTIAL" in t
    assert get_db().audit.find_one({"action": "response_downloaded"})
    # approval: submit, then someone else approves
    assert c.post(f"/api/responses/{rid}/send", json={"user": "bid.writer", "to": "alex.morgan@example.com"}).status_code == 409
    assert c.post(f"/api/responses/{rid}/approve", json={"user": "director"}).status_code == 409       # not submitted yet
    assert c.post(f"/api/responses/{rid}/submit", json={"user": "bid.writer"}).json()["status"] == "awaiting approval"
    r = c.post(f"/api/responses/{rid}/approve", json={"user": "bid.writer"})
    assert r.status_code == 409 and "can't approve" in r.json()["detail"]
    assert c.post(f"/api/responses/{rid}/approve", json={"user": "director", "comment": "ok to send"}).json()["status"] == "approved"
    assert responses.DRAFT_MARK not in c.get(f"/api/responses/{rid}/preview").text
    chk = {x["id"]: x for x in c.get(f"/api/opportunities/{OPP}/workflow").json()["checks"]}
    assert chk["response_approved"]["ok"] and "director" in chk["response_approved"]["detail"]
    # email: not set up -> refused with what to do instead
    monkeypatch.delenv("SMTP_HOST", raising=False)
    r = c.post(f"/api/responses/{rid}/send", json={"user": "bid.writer", "to": "alex.morgan@example.com"})
    assert r.status_code == 409 and "record the submission" in r.json()["detail"]
    # set up: sends both PDFs to the buyer; the same key never sends twice
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(responses.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent, FakeSMTP.fail = [], False
    em = c.get(f"/api/responses/{rid}/email").json()
    assert em["to"] == "alex.morgan@example.com" and "EX-RFQ-26-114" in em["subject"] and em["email_configured"] and not em["blocked"]
    assert c.post(f"/api/responses/{rid}/send", json={"user": "bid.writer", "to": "not-an-address"}).status_code == 409
    body = {"user": "bid.writer", "to": em["to"], "subject": em["subject"], "message": em["body"], "idempotency_key": "send-1"}
    r = c.post(f"/api/responses/{rid}/send", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["response"]["status"] == "sent" and r.json()["duplicate"] is False
    msg = FakeSMTP.sent[0]
    names = [p.get_filename() for p in msg.iter_attachments()]
    assert msg["To"] == "alex.morgan@example.com" and names == [f"{rid}.pdf", f"Q-{OPP}-01.pdf"]
    assert "DRAFT" not in pdf_text(next(msg.iter_attachments()).get_content())
    again = c.post(f"/api/responses/{rid}/send", json=body).json()
    assert again["duplicate"] is True and len(FakeSMTP.sent) == 1
    sub = get_db().records.find_one({"record_type": "submission", "opportunity_id": OPP})
    assert sub["status"] == "sent" and sub["channel"] == "email" and sub["idempotency_key"] == "send-1" and sub["classification"] == CC
    files = r.json()["submission"]["files"]
    assert len(files) == 2 and all(f["sha256"] for f in files)                       # what went out is kept
    acts = {a["action"] for a in get_db().audit.find({})}
    assert {"response_generated", "response_submitted", "response_approved", "response_sent"} <= acts
    hist = [h["action"] for h in c.get(f"/api/opportunities/{OPP}/workflow").json()["history"]]
    assert "response_sent" in hist and "response_approved" in hist


def test_a_failed_send_is_recorded_and_can_be_retried(monkeypatch):
    load()
    rid = gen().json()["response_id"]
    c.post(f"/api/responses/{rid}/submit", json={"user": "a"})
    c.post(f"/api/responses/{rid}/approve", json={"user": "b"})
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(responses.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent, FakeSMTP.fail = [], True
    body = {"user": "a", "to": "alex.morgan@example.com", "idempotency_key": "k1"}
    r = c.post(f"/api/responses/{rid}/send", json=body)
    assert r.status_code == 409 and "could not be sent" in r.json()["detail"]
    d = c.get(f"/api/responses/{rid}").json()
    assert d["status"] == "approved" and d["sends"][0]["status"] == "failed"
    FakeSMTP.fail = False
    assert c.post(f"/api/responses/{rid}/send", json=body).json()["response"]["status"] == "sent" and len(FakeSMTP.sent) == 1


def test_regenerating_supersedes_and_needs_a_new_approval():
    load()
    r1 = gen().json()["response_id"]
    c.post(f"/api/responses/{r1}/submit", json={"user": "a"})
    assert c.post(f"/api/responses/{r1}/return", json={"user": "b", "reason": ""}).status_code == 409
    assert c.post(f"/api/responses/{r1}/return", json={"user": "b", "reason": "update the price"}).json()["status"] == "returned"
    r2 = gen().json()
    assert r2["revision"] == 2 and r2["status"] == "draft"
    lst = c.get(f"/api/opportunities/{OPP}/responses").json()["responses"]
    assert [(x["revision"], x["status"]) for x in lst] == [(2, "draft"), (1, "superseded")]
    assert c.post(f"/api/responses/{r1}/submit", json={"user": "a"}).status_code == 409
    chk = {x["id"]: x for x in c.get(f"/api/opportunities/{OPP}/workflow").json()["checks"]}
    assert chk["response_approved"]["ok"] is False and chk["response_approved"]["mode"] == "advisory"


def test_cui_is_marked_never_emailed_and_can_be_recorded_as_submitted(monkeypatch):
    load(req_cls="CUI")
    d = gen().json()
    rid = d["response_id"]
    assert d["classification"] == "CUI"
    assert "CUI" in pdf_text(c.get(f"/api/responses/{rid}/download").content)
    c.post(f"/api/responses/{rid}/submit", json={"user": "a"})
    c.post(f"/api/responses/{rid}/approve", json={"user": "b"})
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(responses.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent, FakeSMTP.fail = [], False
    assert c.get(f"/api/responses/{rid}/email").json()["blocked"]
    r = c.post(f"/api/responses/{rid}/send", json={"user": "a", "to": "alex.morgan@example.com"})
    assert r.status_code == 409 and "CUI" in r.json()["detail"] and not FakeSMTP.sent
    assert c.post(f"/api/responses/{rid}/record-submission", json={"user": "a", "channel": "portal", "receipt_reference": ""}).status_code == 409
    r = c.post(f"/api/responses/{rid}/record-submission", json={"user": "a", "channel": "portal", "receipt_reference": "PIEE-778812"})
    assert r.status_code == 200 and r.json()["response"]["status"] == "sent"
    sub = get_db().records.find_one({"record_type": "submission", "opportunity_id": OPP})
    assert sub["receipt_reference"] == "PIEE-778812" and sub["classification"] == "CUI"


def test_nothing_above_the_preparers_clearance_is_silently_left_out(monkeypatch):
    load(req_cls="CUI")
    no_cui = access.Principal("bid.writer", ["sell"], ["Public", "Internal", CC], org_wide=True, facilities=["*"])
    monkeypatch.setattr(access, "principal", lambda: no_cui)
    r = gen()
    assert r.status_code == 403 and "clearance" in r.json()["detail"]
    assert not get_db().responses.find_one({})


def test_templates_are_configurable_validated_and_previewed(monkeypatch):
    t = c.get("/api/response-templates").json()
    base = t["templates"][0]
    assert base["is_default"] and base["include_toc"] and "{{" in base["sections"][0]["body"] and "rfq_number" in t["placeholders"]
    mine = {**{k: base[k] for k in ("cover", "quotation", "email", "include_toc")}, "name": "Short quote letter",
            "sections": [{"title": "Letter", "kind": "text", "body": "Hello {{buyer_name}} from {{company_name}}"},
                         {"title": "Prices", "kind": "pricing"}, {"title": "Who to call", "kind": "contact"}]}
    bad = c.post("/api/response-templates", json={"user": "admin", "template": {**mine, "sections": [{"title": "X", "kind": "text", "body": "{{nope}}"}]}})
    assert bad.status_code == 409 and "{{nope}}" in bad.json()["detail"]
    assert c.post("/api/response-templates", json={"user": "admin", "template": {**mine, "name": ""}}).status_code == 409
    r = c.post("/api/response-templates", json={"user": "admin", "template": {**mine, "include_toc": False,
                                                                                "cover": {**mine["cover"], "contact_override": {"name": "Sam Lee"}}}})
    assert r.status_code == 200, r.text
    tid = r.json()["template_id"]
    v2 = c.put(f"/api/response-templates/{tid}", json={"user": "admin", "template": {**r.json(), "name": "Short quote"}}).json()
    assert v2["version"] == 2 and v2["name"] == "Short quote"
    prev = c.post(f"/api/response-templates/{tid}/preview", json={}).text
    assert "Hello Alex Morgan" in prev and "Sam Lee" in prev and "Contents" not in prev and responses.DRAFT_MARK in prev
    unsaved = c.post(f"/api/response-templates/{tid}/preview", json={"template": {**mine, "name": "Try", "include_toc": True}}).text
    assert "Contents" in unsaved
    assert c.post(f"/api/response-templates/{base['template_id']}/archive", json={"user": "admin"}).status_code == 409   # the default
    assert c.post(f"/api/response-templates/{tid}/default", json={"user": "admin"}).json()["is_default"]
    assert c.post(f"/api/response-templates/{base['template_id']}/archive", json={"user": "admin"}).status_code == 200
    assert [x["template_id"] for x in c.get("/api/response-templates").json()["templates"]] == [tid]
    # the template chosen shapes the response
    load()
    d = gen(template_id=tid).json()
    assert d["template_name"] == "Short quote" and "Hello Alex Morgan from Northfield Precision Works" in c.get(f"/api/responses/{d['response_id']}/preview").text
    # only the configuration module changes templates
    seller = access.Principal("seller", ["sell"], list(access.LEVELS), True, True, True, ["*"])
    monkeypatch.setattr(access, "principal", lambda: seller)
    assert c.put(f"/api/response-templates/{tid}", json={"user": "s", "template": mine}).status_code == 403
    assert get_db().audit.find_one({"action": "response_template", "detail.template_id": tid})


def test_placeholders_left_empty_leave_no_stray_punctuation():
    v = {"contact_name": "Jordan Reyes", "contact_email": "bids@x.example", "contact_phone": "", "buyer_name": "Alex Morgan"}
    assert responses.fill("Dear {{buyer_name}},\n\nCall {{contact_name}} ({{contact_email}}, {{contact_phone}}).", v) == \
        "Dear Alex Morgan,\n\nCall Jordan Reyes (bids@x.example)."
    assert responses.fill("{{contact_name}}, {{contact_phone}}", v) == "Jordan Reyes"
