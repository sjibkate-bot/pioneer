"""Reading files into Bronze (ported from Maestro-SC's test_pipeline / test_governance Bronze
tests, on fictional bid samples): every file type, mapping cache, Gate 1, the AI document path."""
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import storage
from app.db import get_db
from app.main import app
from app.models import DocumentExtraction, ExtractedRecord, FieldValue

from .util import wipe

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
client = TestClient(app)


@pytest.fixture(autouse=True)
def clean():
    wipe()


def upload(name, data=None, **form):
    data = data if data is not None else (SAMPLES / name).read_bytes()
    r = client.post("/api/ingest/file", files={"file": (name, data)}, data={"classification": "Internal", **form})
    assert r.status_code == 200, r.text
    return r.json()["batches"]


def test_excel_two_sheets_two_layouts_one_entity():
    batches = upload("stock.xlsx")
    assert {b["sheet"] for b in batches} == {"Stock", "SAP_MARD"}
    stock = next(b for b in batches if b["sheet"] == "Stock")
    assert stock["record_type"] == "material_item" and stock["records"] == 10
    assert stock["header_row"] == 4, "the title rows above the table are skipped"
    assert stock["mapping"]["Part No"] == "part_number" and stock["mapping"]["On Hand"] == "on_hand"
    sap = next(b for b in batches if b["sheet"] == "SAP_MARD")
    assert sap["mapping"]["MATNR"] == "part_number" and sap["mapping"]["LABST"] == "on_hand" and sap["records"] == 8
    rows = client.get("/api/entities/material_item/records", params={"part_number": "RM-0003"}).json()["rows"]
    assert rows[0]["on_hand"] == 120 and rows[0]["lead_time_days"] == 17


def test_csv_supplier_quote_and_dates_with_time_zones():
    [b] = upload("supplier_quote_ironvale.csv")
    assert b["record_type"] == "supplier_bid_line" and b["records"] == 2
    assert b["mapping"]["Price"] == "unit_price" and b["mapping"]["Valid Until"] == "validity_until"
    [q] = upload("rfq_queue.xlsx")
    assert q["record_type"] == "opportunity" and q["mapping"]["Bid Step"] == "stage"
    r = get_db().records.find_one({"record_type": "opportunity", "opportunity_id": "OPP-S-001"})
    assert r["due_at"].isoformat().startswith("2026-12-18T21:00")


def test_json_odata_payload():
    [b] = upload("labour_rates_odata.json", record_type="labor_rate")
    assert b["records"] == 4 and b["record_type"] == "labor_rate" and "__metadata.type" not in b["mapping"]


def test_pdf_ruled_table_without_ai():
    batches = upload("rfq_letter.pdf", record_type="tender_line")
    assert sum(b["records"] for b in batches) == 3 and batches[0]["page"] == 1
    # the table has no tender id: the lines are read but kept out of Gold until the source says which tender
    q = {x["record_id"] for x in get_db().quarantine.find({"record_type": "tender_line"})}
    assert len(q) == 3


def test_mapping_is_cached_per_layout():
    upload("supplier_quote_ironvale.csv")
    upload("supplier_quote_ironvale.csv", source="second-load")
    assert get_db().mappings.count_documents({}) == 1


def test_bronze_keeps_the_original_file_and_rows():
    data = (SAMPLES / "stock.xlsx").read_bytes()
    upload("stock.xlsx")
    db = get_db()
    f = db.bronze_files.find_one({})
    assert f["filename"] == "stock.xlsx" and len(f["sha256"]) == 64 and "content" not in f    # Bronze holds the hash
    assert storage.get(f["sha256"]) == data                                                     # bytes in the object store
    raw = db.raw.find_one({"meta.sheet": "Stock"})
    assert raw["payload"][2]["Part No"] == "RM-0003" and raw["payload_sha256"] and raw["rows_received"] == 10
    assert all(r.get("trust") and r.get("layer") for r in db.records.find())
    # the same file again: one document, two receipts
    upload("stock.xlsx", source="again")
    assert db.documents.count_documents({}) == 1 and db.bronze_files.count_documents({}) == 2


def test_gate1_blocks_unrecognised_schema_but_keeps_it_in_bronze():
    [b] = upload("canteen_menu.csv")
    assert b["records"] == 0 and b["blocked"] == 3 and "Gate 1" in b["note"]
    assert get_db().raw.find_one({"source_id": "canteen_menu.csv"})["payload"]
    assert client.get("/api/governance/overview").json()["kpis"]["blocked_at_ingest"] == 3


def test_text_document_without_ai_is_kept_in_bronze():
    [b] = upload("supplier_email.txt")
    assert b["records"] == 0 and "kept in Bronze only" in b["note"]
    assert get_db().raw.find_one({"source_id": "supplier_email.txt"})["payload"]["text"].startswith("From: quotes@")


class FakeAI:
    """A model stand-in for the AI document path (the gate still applies: classification Internal)."""
    name, model = "fake", "fake"

    def map_columns(self, columns, sample_rows, context=""):
        raise NotImplementedError

    def extract_document(self, *, text=None, pdf_bytes=None, filename=""):
        from app.ai import gate
        assert gate.check(text)["allowed"]
        assert text and "Q-BLF-401" in text
        v = lambda f, x: FieldValue(field=f, value=x)
        return DocumentExtraction(document_kind="supplier email", records=[ExtractedRecord(record_type="supplier_bid_line", values=[
            v("supplier_bid_id", "Q-BLF-401"), v("sourcing_event_id", "SE-S-034"), v("event_line_id", "1"),
            v("supplier", "Brightline Finishing"), v("unit_price", "38.00"), v("currency", "EUR"), v("lead_time_days", "9"),
            v("validity_until", "2027-03-01"), v("discount_note", "none")])])


def test_unstructured_text_uses_the_ai_and_keeps_lineage(monkeypatch):
    monkeypatch.setattr("app.pipeline.get_provider", lambda: FakeAI())
    [b] = upload("supplier_email.txt", classification="Internal")
    assert b["document_kind"] == "supplier email" and b["records"] == 1
    r = get_db().records.find_one({"record_type": "supplier_bid_line"})
    assert r["unit_price"] == 38.0 and r["validity_until"].year == 2027 and r["attributes"]["discount_note"] == "none"
    assert r["lineage"][1]["entity"] == "document"
    assert r["trust"]["dims"]["provenance"] == 80.0, "values read from a document are scored as interpreted"


def test_a_cover_sheet_is_never_forced_into_an_entity():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Cover"
    for row in (["RFQ number:", "FLA-26-Q-0999"], ["Due:", "18 Dec 2026"], ["Buyer:", "Morgan Avery"]):
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    [b] = upload("cover_sheet.xlsx", data=buf.getvalue())
    assert b["records"] == 0 and ("kept in Bronze only" in b["note"] or "Gate 1" in b["note"])
    assert get_db().raw.find_one({"source_id": "cover_sheet.xlsx"})["payload"]       # still in Bronze
