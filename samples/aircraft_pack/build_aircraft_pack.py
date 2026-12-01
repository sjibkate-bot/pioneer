"""Aircraft test pack: a fictional aircraft-parts bid, as the files a depot really receives.

Federal Logistics Agency (fictional) asks Northfield Precision Works (fictional) to quote a
landing-gear bracket and three other parts for the RX-9 trainer (fictional) flown by Ridgeline Air
Wing (fictional). The depot needs a forging partner and radiographic inspection, so it runs two
sealed sourcing events. Every name, part number, NSN and price here is made up.

The files are numbered in loading order. MANIFEST says, for each file, how to load it (entity,
classification, scope, supplier responses) and what Pioneer should do with it; README.md shows the
same for people, and tests/test_aircraft_pack.py loads every file and checks every expectation.
Some files carry deliberate mistakes so the governance can be seen working.

    python samples/aircraft_pack/build_aircraft_pack.py      # writes samples/aircraft_pack/out/
"""
import csv
import io
import json
from pathlib import Path

from openpyxl import Workbook

OUT = Path(__file__).resolve().parent / "out"
OPP, TENDER, RFQ = "OPP-AC-0412", "T-FLA-26-0412", "FLA-26-Q-0412"
EV_FORGE, EV_NDT = "SE-AC-051", "SE-AC-052"
OPENED = "2026-11-30T15:00:00Z"        # opening time already passed: an opener may open it
LATER = "2027-01-15T15:00:00Z"         # opening time in the future: stays sealed

# file -> how to load it and what should happen (read by the test and the README)
MANIFEST = [
    {"file": "01_Customers_and_Suppliers.csv", "entity": "organisation", "classification": "Public",
     "expect": {"records": 9, "quarantine": 0}},
    {"file": "02_Aircraft_RFQ_Queue.xlsx", "entity": "opportunity", "classification": "Commercially confidential",
     "expect": {"records": 8, "quarantine": 1, "note": "OPP-AC-0418 has bid step 'Pending', not an allowed step: quarantined"}},
    {"file": "03_RFQ_FLA-26-Q-0412_Tender.csv", "entity": "tender", "classification": "Commercially confidential",
     "opportunity_id": OPP, "expect": {"records": 1, "quarantine": 0}},
    {"file": "04_RFQ_FLA-26-Q-0412_CLINs.csv", "entity": "tender_line", "classification": "Commercially confidential",
     "opportunity_id": OPP, "expect": {"records": 4, "quarantine": 0}},
    {"file": "05_RFQ_FLA-26-Q-0412_Letter.pdf", "entity": "tender_line", "classification": "Commercially confidential",
     "opportunity_id": OPP, "expect": {"records": 4, "quarantine": 4,
                                       "note": "the CLIN table is read from the PDF; the letter names no tender id, so the lines wait in quarantine (linking them is Phase 2 document intake)"}},
    {"file": "06_TDP_Requirements_LGB-7720.csv", "entity": "requirement", "classification": "CUI", "opportunity_id": OPP,
     "expect": {"records": 12, "quarantine": 0, "note": "CUI: only users cleared for CUI and CUI-trained see them"}},
    {"file": "07_Drawing_Notes_LGB-7720_RevD.txt", "entity": None, "classification": "CUI", "opportunity_id": OPP,
     "expect": {"records": 0, "note": "CUI drawing notes: kept in the restricted store, never sent to the AI"}},
    {"file": "08_Work_Cards_Aircraft.xlsx", "entity": None, "classification": "Internal",
     "expect": {"sheets": {"Work Cards": "work_card", "Operations": "work_card_operation"}, "records": 23, "quarantine": 0,
                "note": "4 work cards, 19 operations; CNC op 20 is 0.5 h run with 2 operators (1.0 labour-hour per unit)"}},
    {"file": "09_Labour_and_Machine_Rates.json", "entity": "labor_rate", "classification": "Commercially confidential",
     "expect": {"records": 6, "quarantine": 0}},
    {"file": "10_Stock_SAP_Export.xlsx", "entity": None, "classification": "Internal",
     "expect": {"sheets": {"MARD": "material_item"}, "records": 8, "quarantine": 0, "note": "SAP column names (MATNR, LABST ...)"}},
    {"file": "11_Sourcing_Events.csv", "entity": "sourcing_event", "classification": "Commercially confidential",
     "expect": {"records": 2, "quarantine": 0}},
    {"file": "12_Quote_Ironvale_Forgings_USD.csv", "entity": "supplier_bid_line", "classification": "Commercially confidential",
     "sourcing_event_id": EV_FORGE, "supplier_responses": True, "expect": {"records": 2, "quarantine": 0, "sealed": True}},
    {"file": "13_Quote_Kestrel_Forge_EUR.xlsx", "entity": "supplier_bid_line", "classification": "Commercially confidential",
     "sourcing_event_id": EV_FORGE, "supplier_responses": True, "expect": {"records": 2, "quarantine": 0, "sealed": True}},
    {"file": "14_Quote_ClearView_NDT_GBP.xlsx", "entity": "supplier_bid_line", "classification": "Commercially confidential",
     "sourcing_event_id": EV_NDT, "supplier_responses": True, "expect": {"records": 1, "quarantine": 0, "sealed": True}},
    {"file": "15_Quote_with_a_mistake.csv", "entity": "supplier_bid_line", "classification": "Commercially confidential",
     "sourcing_event_id": EV_NDT, "supplier_responses": True,
     "expect": {"records": 1, "quarantine": 1, "sealed": True, "note": "negative price: quarantined; the reason is hidden until the opening"}},
    {"file": "16_Hangar_Canteen_Menu.csv", "entity": None, "classification": "Internal",
     "expect": {"records": 0, "blocked": 3, "note": "not bid data: blocked at Gate 1, kept in Bronze"}},
]


def write_csv(name, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
    w.writeheader()
    w.writerows(rows)
    (OUT / name).write_text(buf.getvalue())


def write_xlsx(name, sheets):
    """sheets: [(title, title_rows, rows)]"""
    wb = Workbook()
    wb.remove(wb.active)
    for title, top, rows in sheets:
        ws = wb.create_sheet(title)
        for t in top:
            ws.append([t])
        if top:
            ws.append([])
        cols = list(dict.fromkeys(k for r in rows for k in r))
        ws.append(cols)
        for r in rows:
            ws.append([r.get(c) for c in cols])
    wb.save(OUT / name)


def pdf_letter() -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    buf = io.BytesIO()
    st = getSampleStyleSheet()
    t = Table([["CLIN", "NSN", "Part Number", "Description", "Qty", "UOM", "Delivery"]] + [
        [c, n, p, d, str(q), "EA", dl] for c, n, p, d, q, dl in CLINS])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    SimpleDocTemplate(buf, pagesize=A4).build([
        Paragraph(f"Federal Logistics Agency (fictional) - Request for Quotation {RFQ}", st["Title"]),
        Paragraph("End item: RX-9 trainer aircraft (fictional), end user Ridgeline Air Wing (fictional). Firm fixed price, "
                  "FOB destination, inspection at origin. Quotes due 18 December 2026, 16:00 Eastern Time.", st["Normal"]),
        Spacer(1, 12), t, Spacer(1, 12),
        Paragraph("Technical data package: drawing LGB-7720 rev D and QAP-FLA-0412 (provided separately, CUI).", st["Normal"])])
    return buf.getvalue()


CLINS = [("0001", "1620-00-555-7720", "LGB-7720-D", "Bracket, main landing gear", 18, "240 days ARO"),
         ("0002", "1650-00-555-3104", "ACH-3104-B", "Housing, actuator", 12, "180 days ARO"),
         ("0003", "2915-00-555-0880", "FVB-0880-A", "Body, fuel valve", 30, "150 days ARO"),
         ("0004", "1560-00-555-4410", "ABP-4410-C", "Panel, avionics bay access", 40, "120 days ARO")]


def main():
    OUT.mkdir(exist_ok=True)
    write_csv("01_Customers_and_Suppliers.csv", [
        {"Org ID": o, "Name": n, "Kind": k, "Country": c, "Certifications": cert} for o, n, k, c, cert in [
            ("FLA", "Federal Logistics Agency", "agency", "US", ""),
            ("RAW", "Ridgeline Air Wing", "customer", "US", ""),
            ("NPW-MF", "Northfield Precision Works - Machining Facility", "own_facility", "US", "AS9100D; ITAR-registered"),
            ("NPW-FF", "Northfield Precision Works - Fabrication Facility", "own_facility", "US", "AS9100D"),
            ("IVF", "Ironvale Forgings", "supplier", "US", "AS9100D; NADCAP forging"),
            ("KSF", "Kestrel Forge", "supplier", "DE", "EN 9100"),
            ("CVN", "ClearView NDT Services", "supplier", "GB", "NADCAP NDT"),
            ("AMS", "Alder Metals Supply", "supplier", "US", ""),
            ("BLF", "Brightline Finishing", "supplier", "DE", "NADCAP chemical processing")]])

    queue = [("OPP-AC-0412", "Landing gear bracket and three parts, RX-9 trainer", "Review", "2026-12-18T21:00:00Z", "on time", 78),
             ("OPP-AC-0413", "Wing root fitting, 8 EA", "Engineering", "2026-12-21T21:00:00Z", "on time", 85),
             ("OPP-AC-0414", "Flap track roller, 120 EA", "Production", "2026-12-09T21:00:00Z", "due soon", 92),
             ("OPP-AC-0415", "Engine mount link, 16 EA", "Finance", "2026-12-04T21:00:00Z", "due soon", 88),
             ("OPP-AC-0416", "Canopy latch housing, 30 EA", "New", "2027-01-12T21:00:00Z", "late start", 64),
             ("OPP-AC-0417", "Rudder hinge bracket, 24 EA", "Bid Approval", "2026-11-28T21:00:00Z", "late", 90),
             ("OPP-AC-0418", "Pitot tube mount, 50 EA", "Pending", "2027-01-20T21:00:00Z", "on time", 71),
             ("OPP-AC-0419", "Seat rail fitting, 64 EA", "Review", "2027-01-06T21:00:00Z", "on time", 59)]
    write_xlsx("02_Aircraft_RFQ_Queue.xlsx", [("RFQ Queue", ["Shared RFQ queue - aircraft parts (fictional data)",
                                                             "Exported for the Machining Facility bid team"],
        [{"Opportunity": o, "Customer": "FLA", "Title": t, "Bid Step": s, "Due Date": d, "Status": st, "Match Score": m,
          "Owner": "bid.manager", "Facility": "NPW-MF"} for o, t, s, d, st, m in queue])])

    write_csv("03_RFQ_FLA-26-Q-0412_Tender.csv", [{
        "tender_id": TENDER, "opportunity_id": OPP, "rfq_number": RFQ, "revision": "0", "issued_by": "Federal Logistics Agency",
        "buyer_contact_id": "C-FLA-07", "issue_date": "2026-11-20", "response_due_at": "2026-12-18T21:00:00Z",
        "delivery_requested": "240 days ARO", "contract_type": "FFP", "fob": "Destination", "inspection_point": "Origin",
        "destination": "Ridgeline Air Wing, Hangar 3"}])
    write_csv("04_RFQ_FLA-26-Q-0412_CLINs.csv", [
        {"Tender Line ID": f"{TENDER}-{c}", "Tender ID": TENDER, "Opportunity": OPP, "CLIN": c, "NSN": n, "Part Number": p,
         "Description": d, "Qty": q, "UOM": "EA", "Delivery": dl, "Drawing": p.rsplit("-", 1)[0], "Drawing Rev": p[-1],
         "End Item": "RX-9 trainer"} for c, n, p, d, q, dl in CLINS])
    (OUT / "05_RFQ_FLA-26-Q-0412_Letter.pdf").write_bytes(pdf_letter())

    reqs = [("3.1", "materials", "The bracket shall be forged from 7075-T7351 aluminium per AMS 4147."),
            ("3.2", "processes", "Forgings shall be ultrasonically inspected per AMS-STD-2154, class A."),
            ("3.3", "processes", "Welds, if any, shall be radiographically inspected per ASTM E1742."),
            ("3.4", "dimensions", "Lug bore A shall be 25.400 +0.021/-0.000 mm."),
            ("3.5", "GD&T", "Lug bore A shall be perpendicular to datum B within 0.02 mm."),
            ("3.6", "specifications", "Parts shall be anodised per MIL-A-8625 Type II Class 1 and primed per MIL-PRF-23377."),
            ("3.7", "processes", "Shot peen lug bores per AMS 2430, intensity 0.008-0.012A."),
            ("4.1", "inspection", "First article inspection shall be performed per AS9102."),
            ("4.2", "QA", "The contractor shall comply with QAP-FLA-0412."),
            ("5.1", "packaging", "Each unit shall be packed per MIL-STD-2073-1, level A."),
            ("5.2", "marking", "Parts shall be marked per MIL-STD-130 with NSN, part number and serial number."),
            ("6.1", "certification", "A certificate of conformance shall accompany each shipment.")]
    write_csv("06_TDP_Requirements_LGB-7720.csv", [
        {"requirement_id": f"{TENDER}-REQ-{i:03d}", "tender_id": TENDER, "opportunity_id": OPP, "ref": f"REQ-{i:03d}", "section": s,
         "category": c, "requirement_text": t, "mandatory": "yes", "source_page": 2 + i // 5, "extraction_method": "manual",
         "reviewed_by": "engineer.one"} for i, (s, c, t) in enumerate(reqs, 1)])
    (OUT / "07_Drawing_Notes_LGB-7720_RevD.txt").write_text(
        "CUI // SP-CTI - CONTROLLED UNCLASSIFIED INFORMATION (fictional test document)\n"
        "DRAWING LGB-7720 REV D - BRACKET, MAIN LANDING GEAR - RX-9 TRAINER\n"
        "NOTES:\n1. MATERIAL: 7075-T7351 ALUMINIUM FORGING PER AMS 4147.\n2. ULTRASONIC INSPECTION PER AMS-STD-2154 CLASS A.\n"
        "3. SHOT PEEN LUG BORES PER AMS 2430.\n4. ANODISE PER MIL-A-8625 TYPE II CLASS 1; PRIME PER MIL-PRF-23377.\n"
        "5. BREAK SHARP EDGES 0.2-0.5 MM.\n6. MARK PER MIL-STD-130.\n")

    cards = [("WC-LGB-01", "Bracket", "LGB-7720-D", "Landing gear bracket from forging"),
             ("WC-ACH-01", "Housing", "ACH-3104-B", "Actuator housing from bar"),
             ("WC-FVB-01", "Valve body", "FVB-0880-A", "Fuel valve body from bar"),
             ("WC-ABP-01", "Panel", "ABP-4410-C", "Avionics bay access panel")]
    ops = []
    for wc, fam, *_ in cards:
        plan = [(10, "58A", "M-CMM-1", "AJ", 0.2, 1, 0.1, 0.1), (20, "51A", "M-CNC5-1", "MQ", 2.0, 2, 0.5, 1.0),
                (30, "53A", "", "AS", 0.0, 1, 0.25, 0.25), (40, "", "", "", 0.0, 0, 0.0, 0.0), (50, "58A", "M-CMM-1", "AJ", 0.3, 1, 0.3, 0.3)]
        if fam == "Panel":
            plan = plan[:3] + plan[4:]
        for seq, rcc, m, sk, su, crew, run, _lab in plan:
            ops.append({"Work Card": wc, "Version": 1, "Op": seq, "RCC": rcc, "Machine": m, "Skill": sk, "Crew": crew,
                        "Setup Hours": su, "Setup Per": "per lot", "Run Hours": run,
                        "Subcontract": "yes" if seq == 40 else "no",
                        "Description": {10: "Receive and inspect", 20: "CNC machine complete", 30: "Deburr", 40: "NDT / finish (subcontract)",
                                        50: "Final inspection"}[seq]})
    write_xlsx("08_Work_Cards_Aircraft.xlsx", [
        ("Work Cards", [], [{"Work Card": w, "Version": 1, "Facility": "NPW-MF", "Part Family": f, "Part No": p, "Description": d}
                            for w, f, p, d in cards]),
        ("Operations", [], ops)])

    rates = [("LAB-MQ", 94.0), ("LAB-AS", 78.0), ("LAB-AJ", 88.0), ("LAB-MQ", 97.3)]
    (OUT / "09_Labour_and_Machine_Rates.json").write_text(json.dumps({"d": {"results": [
        {"__metadata": {"type": "ZFIN_RATES.Rate"}, "RateClass": c, "Amount": a, "Currency": "USD",
         "ValidFrom": "2027-01-01" if i == 3 else "2026-01-01", "ValidTo": "" if i == 3 else "2026-12-31", "Owner": "Finance",
         "ApprovedBy": "Controller"} for i, (c, a) in enumerate(rates)] + [
        {"__metadata": {"type": "ZFIN_RATES.Rate"}, "RateClass": c, "Amount": a, "Currency": "USD", "ValidFrom": "2026-01-01",
         "ValidTo": "2026-12-31", "Owner": "Finance", "ApprovedBy": "Controller"} for c, a in (("LAB-DJ", 91.0), ("LAB-PF", 74.0))]}},
        indent=1))
    write_xlsx("10_Stock_SAP_Export.xlsx", [("MARD", [], [
        {"MATNR": m, "MAKTX": d, "MEINS": u, "STPRS": p, "LABST": q, "PLIFZ": lt} for m, d, u, p, q, lt in [
            ("7075-FORG-7720", "Forging blank, 7075, bracket LGB-7720", "EA", 0, 0, 84),
            ("7075-BAR-060", "Bar 7075-T7351, 60 mm", "FT", 41.2, 120, 28), ("6061-PLT-012", "Plate 6061-T6, 12 mm", "LB", 6.4, 900, 21),
            ("17-4PH-BAR-25", "Bar 17-4PH H1025, 25 mm", "FT", 18.9, 60, 35), ("NAS1149F0432P", "Washer, flat", "EA", 0.12, 8000, 10),
            ("MS21042L4", "Nut, self-locking", "EA", 0.38, 5200, 14), ("NAS6204-8", "Bolt, close tolerance", "EA", 2.85, 640, 30),
            ("BSH-AL-BRZ-25", "Bushing, aluminium bronze, 25 mm", "EA", 9.4, 36, 42)]])])

    write_csv("11_Sourcing_Events.csv", [
        {"sourcing_event_id": EV_FORGE, "kind": "RFQ", "title": "Qualified forging partner: bracket LGB-7720 forgings", "owner": "buyer.one",
         "opens_at": "2026-11-21T15:00:00Z", "opening_at": OPENED, "closes_at": "2026-11-30T14:00:00Z", "state": "closed",
         "bid_version_id": "BID-0412-V1", "sealed": "yes", "two_person_opening": "no", "base_currency": "USD"},
        {"sourcing_event_id": EV_NDT, "kind": "RFQ", "title": "Ultrasonic and radiographic inspection, LGB-7720", "owner": "buyer.one",
         "opens_at": "2026-11-25T15:00:00Z", "opening_at": LATER, "closes_at": "2027-01-15T14:00:00Z", "state": "published",
         "bid_version_id": "BID-0412-V1", "sealed": "yes", "two_person_opening": "yes", "base_currency": "USD"}])
    write_csv("12_Quote_Ironvale_Forgings_USD.csv", [
        {"Quote No": "Q-IVF-3301", "Event": EV_FORGE, "Line": "1", "Supplier": "Ironvale Forgings", "Rev": 1, "Qty": 20, "UOM": "EA",
         "Price": 612.0, "Currency": "USD", "Lead Time": 77, "MOQ": 10, "Valid Until": "2027-02-28", "Incoterms": "FCA",
         "Remarks": "Die cost included"},
        {"Quote No": "Q-IVF-3301", "Event": EV_FORGE, "Line": "2", "Supplier": "Ironvale Forgings", "Rev": 1, "Qty": 1, "UOM": "LOT",
         "Price": 4800.0, "Currency": "USD", "Lead Time": 35, "MOQ": 1, "Valid Until": "2027-02-28", "Incoterms": "FCA",
         "Remarks": "First article and certs"}])
    write_xlsx("13_Quote_Kestrel_Forge_EUR.xlsx", [("Angebot", ["Kestrel Forge - Angebot / quotation (fictional)"], [
        {"quoteid": "Q-KSF-118", "sourcingevent": EV_FORGE, "item": "1", "vendor": "Kestrel Forge", "ver": 1, "quantity": 20,
         "unit": "EA", "unitprice": 548.0, "curr": "EUR", "leadtimedays": 91, "minorder": 20, "validity": "2027-01-31",
         "terms": "EXW", "notes": "Die charge EUR 6,500 extra"},
        {"quoteid": "Q-KSF-118", "sourcingevent": EV_FORGE, "item": "2", "vendor": "Kestrel Forge", "ver": 1, "quantity": 1,
         "unit": "LOT", "unitprice": 3900.0, "curr": "EUR", "leadtimedays": 42, "minorder": 1, "validity": "2027-01-31",
         "terms": "EXW", "notes": ""}])])
    write_xlsx("14_Quote_ClearView_NDT_GBP.xlsx", [("Quote", ["ClearView NDT Services - quotation (fictional)"], [
        {"quoteid": "Q-CVN-2026-140", "eventid": EV_NDT, "lineno": "1", "suppliername": "ClearView NDT Services", "versionno": 1,
         "qty": 18, "uom": "EA", "rate": 72.5, "ccy": "GBP", "deliverydays": 8, "minqty": 6, "expiry": "2027-03-31",
         "deliveryterms": "DAP", "comments": "UT class A and RT, report per part"}])])
    write_csv("15_Quote_with_a_mistake.csv", [
        {"Quote No": "Q-AMS-9001", "Event": EV_NDT, "Line": "1", "Supplier": "Alder Metals Supply", "Rev": 1, "Qty": 18, "UOM": "EA",
         "Price": -65.0, "Currency": "USD", "Lead Time": 12, "MOQ": 1, "Valid Until": "2027-03-31", "Incoterms": "FOB"}])
    write_csv("16_Hangar_Canteen_Menu.csv", [{"Weekday": d, "Soup": s, "Main course": m} for d, s, m in
                                              (("Mon", "Tomato", "Chilli"), ("Tue", "Leek", "Curry"), ("Wed", "Pea", "Pasta"))])
    (OUT / "manifest.json").write_text(json.dumps(MANIFEST, indent=1) + "\n")


if __name__ == "__main__":
    main()
