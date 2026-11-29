"""Sample files for every way data enters Pioneer: Excel (messy layouts, ERP column names, two
sheets), CSV, JSON (an ERP / OData payload), a PDF with a ruled table, a text email, and a table
no entity matches. All names and numbers are fictional. Used by tests/test_ingestion.py and
tests/test_governance.py; run again to rebuild:  python samples/make_samples.py
"""
import csv
import io
import json
from pathlib import Path

from openpyxl import Workbook

OUT = Path(__file__).resolve().parent


def write_csv(name, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    (OUT / name).write_text(buf.getvalue())


def stock_workbook(factor: float = 1.0) -> bytes:
    """Two sheets of the same entity in two layouts: a hand-built sheet with a title above the
    table, and an ERP export with SAP technical column names."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Stock"
    ws.append(["Northfield Precision Works - stock on hand (fictional)"])
    ws.append(["Exported for the bid team; quantities in unit of issue"])
    ws.append([])
    ws.append(["Part No", "Description", "Unit of Issue", "Unit Cost", "On Hand", "Lead Time (days)"])
    for i in range(1, 11):
        ws.append([f"RM-{i:04d}", f"Aluminium bar 6061-T6, {10 * i} mm", "FT", round(3.5 + i * 1.25, 2), round(40 * i * factor), 14 + i])
    sap = wb.create_sheet("SAP_MARD")
    sap.append(["MATNR", "MAKTX", "MEINS", "STPRS", "LABST", "PLIFZ"])
    for i in range(1, 9):
        sap.append([f"FS-{i:05d}", f"Fastener kit {i}", "EA", round(0.4 + i * 0.1, 2), 500 + 25 * i, 10])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def rfq_queue_workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "RFQ Queue"
    ws.append(["Shared RFQ queue (fictional)"])
    ws.append([])
    ws.append(["Opportunity", "Customer", "Title", "Bid Step", "Due Date", "Owner", "Facility"])
    rows = [("OPP-S-001", "FLA", "Bracket assembly, 24 EA", "Review", "2026-12-18T21:00:00Z", "bid.manager", "NPW-MF"),
            ("OPP-S-002", "FLA", "Housing, 60 EA", "Engineering", "2026-12-22T21:00:00Z", "bid.lead2", "NPW-MF"),
            ("OPP-S-003", "HTL", "Shaft, 12 EA", "Finance", "2027-01-08T17:00:00Z", "bid.lead3", "NPW-MF"),
            ("OPP-S-004", "MRS", "Frame weldment, 6 EA", "New", "2027-01-15T16:00:00Z", "bid.lead2", "NPW-FF")]
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def rfq_letter_pdf() -> bytes:
    """An RFQ letter with a ruled line-item table (read locally with pdfplumber, no AI needed)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    st = getSampleStyleSheet()
    data = [["Line", "Part Number", "Description", "Qty", "UOM", "Delivery"],
            ["0001", "NPW-BRK-4471-A", "Bracket assembly", "24", "EA", "180 days ARO"],
            ["0002", "NPW-BSH-0312", "Bushing, bronze", "48", "EA", "90 days ARO"],
            ["0003", "NPW-PIN-0090", "Pin, clevis", "96", "EA", "90 days ARO"]]
    t = Table(data)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    doc.build([Paragraph("Federal Logistics Agency (fictional) - Request for Quotation FLA-26-Q-0999", st["Title"]),
               Paragraph("Quote the following line items. Response due 18 December 2026, 16:00 Eastern.", st["Normal"]),
               Spacer(1, 12), t])
    return buf.getvalue()


def main():
    (OUT / "stock.xlsx").write_bytes(stock_workbook())
    (OUT / "rfq_queue.xlsx").write_bytes(rfq_queue_workbook())
    write_csv("supplier_quote_ironvale.csv", [
        {"Quote No": "Q-IVC-2001", "Event": "SE-S-031", "Line": "1", "Supplier": "Ironvale Castings", "Qty": 26, "UOM": "EA",
         "Price": 198.5, "Currency": "USD", "Lead Time": 63, "MOQ": 20, "Valid Until": "2027-01-31", "Incoterms": "FCA"},
        {"Quote No": "Q-IVC-2001", "Event": "SE-S-031", "Line": "2", "Supplier": "Ironvale Castings", "Qty": 26, "UOM": "EA",
         "Price": 44.0, "Currency": "USD", "Lead Time": 63, "MOQ": 20, "Valid Until": "2027-01-31", "Incoterms": "FCA"}])
    (OUT / "labour_rates_odata.json").write_text(json.dumps({"d": {"results": [
        {"__metadata": {"type": "ZRATES.Rate"}, "RateClass": c, "Amount": a, "Currency": "USD", "ValidFrom": "2026-01-01",
         "ValidTo": "2026-12-31", "Owner": "Finance"} for c, a in (("LAB-MQ", 94), ("LAB-AS", 78), ("LAB-AJ", 88), ("LAB-DJ", 91))]}},
        indent=1))
    (OUT / "rfq_letter.pdf").write_bytes(rfq_letter_pdf())
    (OUT / "supplier_email.txt").write_text(
        "From: quotes@brightline.example\nSubject: Quote Q-BLF-401 for SE-S-034\n\n"
        "Hello, for line 1 (anodise Type II Class 1, 24 EA) our price is EUR 38.00 each, lead time 9 days, DAP your dock.\n"
        "Valid until 1 March 2027.\nBrightline Finishing (fictional)\n")
    write_csv("canteen_menu.csv", [{"Weekday": d, "Soup": s, "Main course": m, "Vegetarian": v}
                                   for d, s, m, v in (("Mon", "Tomato", "Chilli", "yes"), ("Tue", "Leek", "Curry", "yes"),
                                                      ("Wed", "Pea", "Pasta", "no"))])


if __name__ == "__main__":
    main()
