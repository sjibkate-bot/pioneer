"""AI classification gate and call log (DESIGN.md 6.5, Phase 1 "done when"): CUI text is refused,
CUI / ITAR never reaches an external model, and every call is logged."""
import pytest
from fastapi.testclient import TestClient

from app.ai import gate
from app.ai import provider as provider_mod
from app.ai.claude import ClaudeProvider
from app.db import get_db
from app.main import app

from .util import csv_bytes, wipe

c = TestClient(app)


class FakeClient:
    """Stands in for the Anthropic client; records every call that would have left the building."""

    def __init__(self, text='{"record_type": "other", "mappings": [], "notes": "fake"}'):
        self.sent, self.text = [], text
        outer = self

        class Stream:
            def __init__(self, kw):
                outer.sent.append(kw)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get_final_message(self):
                block = type("B", (), {"type": "text", "text": outer.text})()
                return type("M", (), {"stop_reason": "end_turn", "content": [block]})()

        class Messages:
            def stream(self, **kw):
                return Stream(kw)

        self.beta = type("Beta", (), {"messages": Messages()})()


@pytest.fixture
def claude(monkeypatch):
    wipe()
    p = ClaudeProvider.__new__(ClaudeProvider)
    p.model, p.client = "claude-test", FakeClient()
    monkeypatch.setattr(provider_mod, "get_provider", lambda: p)
    import app.pipeline, app.connectors.files, app.connectors.sheets, app.main
    for m in (app.pipeline, app.connectors.files, app.connectors.sheets, app.main):
        monkeypatch.setattr(m, "get_provider", lambda: p, raising=False)
    return p


CUI_TEXT = "CUI // SP-CTI\nBracket NPW-BRK-4471-A: bore A 12.700 mm; anodise per MIL-A-8625."


def test_gate_refuses_cui_text_whatever_the_label():
    assert gate.check(CUI_TEXT, "Internal")["allowed"] is False
    assert gate.check(CUI_TEXT, "Public")["allowed"] is False
    assert "CUI" in gate.check(CUI_TEXT, "Internal")["reason"]
    assert gate.check("Controlled Unclassified Information: see attached drawing", "Internal")["allowed"] is False
    assert gate.check("Technical data subject to ITAR (22 CFR 120-130)", "Internal")["allowed"] is False
    assert gate.check("This document is export-controlled", "Public")["allowed"] is False


def test_gate_refuses_cui_and_itar_labels_and_unknowns():
    clean = "Bracket, 24 each, anodised."
    assert gate.check(clean, "CUI")["allowed"] is False
    assert gate.check(clean, "ITAR")["allowed"] is False
    assert gate.check(clean, None)["allowed"] is False                       # unknown classification: fail closed
    assert gate.check(clean, "Commercially confidential")["allowed"] is False  # not allowed by default (decision 7)
    assert gate.check(clean, "Internal", sealed=True)["allowed"] is False     # sealed bid content
    assert gate.check(clean, "Internal")["allowed"] and gate.check(clean, "Public")["allowed"]
    assert gate.external_allowed() == ["Public", "Internal"]


def test_refused_call_never_reaches_the_model_and_is_logged_without_payload(claude):
    with gate.classified("Internal"):
        with pytest.raises(gate.AIRefused):
            claude.map_columns(["Note"], [{"Note": CUI_TEXT}])
    with gate.classified("CUI"):
        with pytest.raises(gate.AIRefused):
            claude.map_columns(["Part"], [{"Part": "NPW-BRK-4471-A"}])
    assert claude.client.sent == []
    log = list(get_db().ai_calls.find({}))
    assert len(log) == 2 and all(x["status"] == "REFUSED" for x in log)
    assert all("payload" not in x and x["payload_sha256"] for x in log)
    assert {x["classification"] for x in log} == {"CUI"}
    assert get_db().audit.count_documents({"action": "ai_call_refused"}) == 2


def test_allowed_call_is_logged_with_payload_and_response(claude):
    with gate.classified("Internal"):
        res = claude.map_columns(["Part", "Qty"], [{"Part": "NPW-SHA-1001", "Qty": 4}])
    assert res.record_type == "other" and len(claude.client.sent) == 1
    x = get_db().ai_calls.find_one({})
    assert x["status"] == "SENT" and x["purpose"] == "map_columns" and x["model"] == "claude-test"
    assert "NPW-SHA-1001" in str(x["payload"]) and x["response"]["text"]
    calls = c.get("/api/ai/calls").json()
    assert calls[0]["status"] == "SENT" and "payload" in calls[0]


def test_cui_upload_loads_on_the_rules_path_without_calling_the_model(claude):
    rows = [{"requirement_id": "R1", "tender_id": "T1", "opportunity_id": "O1", "ref": "REQ-1",
             "requirement_text": "The bracket shall be cast from A356-T6.", "category": "materials"}]
    r = c.post("/api/batches", files=[("files", ("tdp_requirements.csv", csv_bytes(rows)))],
               data={"user": "tester", "mode": "review", "classification": "CUI", "opportunity_id": "O1"})
    assert r.status_code == 200, r.text
    assert claude.client.sent == [], "CUI rows must never be sent to an external model"
    assert get_db().ai_calls.count_documents({"status": "REFUSED"}) >= 1
    assert get_db().source_objects.count_documents({}) == 1     # staged for Mapping Studio by the rules


def test_cui_document_is_kept_in_bronze_and_never_sent(claude):
    r = c.post("/api/ingest/file", files={"file": ("drawing_notes.txt", CUI_TEXT.encode())}, data={"classification": "Internal"})
    assert r.status_code == 200, r.text
    assert claude.client.sent == []
    assert "kept in Bronze only" in r.json()["batches"][0]["note"]
    refused = get_db().ai_calls.find_one({"status": "REFUSED", "purpose": "extract_document"})
    assert refused and "CUI marking" in refused["reason"]


def test_ask_is_refused_when_its_context_is_cui(claude):
    c.post("/api/ingest/file", files={"file": ("reqs.csv", csv_bytes([{"requirement_id": "R1", "tender_id": "T1", "opportunity_id": "O1",
                                                                       "ref": "REQ-1", "requirement_text": "Bore A 12.7 mm"}]))},
           data={"classification": "CUI", "record_type": "requirement"})
    claude.client.sent.clear()
    r = c.post("/api/ask", json={"question": "Summarise the requirements"})
    assert r.status_code == 200 and claude.client.sent == []
    assert any("AI not used" in f for f in r.json()["key_findings"])
