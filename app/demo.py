"""Demo data set (DESIGN.md section 10). Every name, number and document here is fictional.

* Our side: Northfield Precision Works, with a machining facility and a fabrication facility,
  capability profiles, 40 work cards with their operations, effective-dated labour, machine and
  tool rates, and stock.
* Customers: a fictional government agency (Federal Logistics Agency), a fictional air wing as
  end user (Ridgeline Air Wing) and two commercial customers.
* RFQs: 90 opportunities across the six bid stages, plus one fully worked example modelled on
  the storyboard's bracket assembly (made-up part number, NSN-format but made-up number, made-up
  drawing and QAP): tender, line, requirements (CUI), process plan from work cards, material,
  cost build-up, price and a draft bid version.
* Suppliers: a casting foundry, an NDT / radiography house, a raw-material distributor and a
  finishing / anodise shop, each answering a sealed sourcing event with two or three quotes in
  different spreadsheet layouts and currencies (USD, EUR, GBP), one of them revised.
* Classification spread: Public, Internal, Commercially confidential and CUI.

Everything is loaded through the real ingestion path (file -> object store -> Bronze -> mapping ->
governance), so lineage, classification, scope and seals are exactly what a real load produces.

    python -m app.demo            # load into the configured database
    python -m app.demo --reset    # delete all loaded data first
"""
import csv
import io
import random
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

from openpyxl import Workbook

from . import access, governance, packs
from .ai import gate
from .db import get_db
from .pipeline import LOAD

TODAY = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)   # dates are relative to today
SOURCE = "demo"
FAC_M, FAC_F = "NPW-MF", "NPW-FF"
EX_OPP, EX_TENDER, EX_BID, EX_BV = "OPP-2026-0147", "T-FLA-26-0147", "BID-0147", "BID-0147-V1"
EX_PART, EX_NSN, EX_DWG = "NPW-BRK-4471-A", "1560-00-555-0147", "NPW-DWG-88213"
EVENTS = {
    "SE-2026-031": ("Castings for bracket NPW-BRK-4471-A (qualified foundry partner)", TODAY - timedelta(days=3)),
    "SE-2026-032": ("Radiographic inspection of bracket castings", TODAY + timedelta(days=16)),
    "SE-2026-033": ("Aluminium bar and plate, Q1 2027", TODAY - timedelta(days=1)),
    "SE-2026-034": ("Anodise and seal, bracket NPW-BRK-4471-A", TODAY + timedelta(days=9)),
}


def _iso(d: datetime) -> str:
    return d.isoformat()


def _csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()


def _xlsx(rows: list[dict], title: Optional[str] = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Quote"
    cols = list(dict.fromkeys(k for r in rows for k in r))
    if title:   # a title row above the table, as suppliers do
        ws.append([title])
        ws.append([])
    ws.append(cols)
    for r in rows:
        ws.append([r.get(c) for c in cols])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _load(filename: str, data: bytes, entity: Optional[str], classification: str, scope: Optional[dict] = None,
          seal: Optional[str] = None) -> list[dict]:
    from .connectors.files import ingest_file
    ctx = {"data_classification": classification, "scope": scope or {}, "seal": seal}
    t = LOAD.set(ctx)
    try:
        with gate.classified(classification, sealed=bool(seal)):
            return ingest_file(filename, data, f"{SOURCE}-{filename.rsplit('.', 1)[0]}"[:80], entity)
    finally:
        LOAD.reset(t)


# ---------------------------------------------------------------- data builders

def organisations() -> list[dict]:
    return [
        {"organisation_id": FAC_M, "name": "Northfield Precision Works - Machining Facility", "kind": "own_facility",
         "country": "US", "certifications": "AS9100D; ISO 9001:2015; ITAR-registered"},
        {"organisation_id": FAC_F, "name": "Northfield Precision Works - Fabrication Facility", "kind": "own_facility",
         "country": "US", "certifications": "AS9100D; AWS D17.1 welding"},
        {"organisation_id": "FLA", "name": "Federal Logistics Agency", "kind": "agency", "country": "US"},
        {"organisation_id": "RAW", "name": "Ridgeline Air Wing", "kind": "customer", "country": "US"},
        {"organisation_id": "HTL", "name": "Harbor Turbines Ltd", "kind": "customer", "country": "GB"},
        {"organisation_id": "MRS", "name": "Meridian Rail Systems", "kind": "customer", "country": "DE"},
        {"organisation_id": "IVC", "name": "Ironvale Castings", "kind": "supplier", "country": "US", "certifications": "AS9100D; NADCAP castings"},
        {"organisation_id": "CVN", "name": "ClearView NDT Services", "kind": "supplier", "country": "GB", "certifications": "NADCAP NDT"},
        {"organisation_id": "AMS", "name": "Alder Metals Supply", "kind": "supplier", "country": "US"},
        {"organisation_id": "BLF", "name": "Brightline Finishing", "kind": "supplier", "country": "DE", "certifications": "NADCAP chemical processing"},
        {"organisation_id": "KST", "name": "Kestrel Foundry Group", "kind": "supplier", "country": "DE"},
    ]


def contacts() -> list[dict]:
    return [
        {"contact_id": "C-FLA-01", "organisation_id": "FLA", "name": "Morgan Avery", "role": "Contracting officer",
         "email": "m.avery@fla.example", "phone": "+1 555 0100"},
        {"contact_id": "C-HTL-01", "organisation_id": "HTL", "name": "Priya Lennox", "role": "Buyer", "email": "p.lennox@harbor.example"},
        {"contact_id": "C-MRS-01", "organisation_id": "MRS", "name": "Jonas Weller", "role": "Category manager", "email": "j.weller@meridian.example"},
    ]


CAPS = [("Machining", "5-axis CNC milling", "AS9100", "Al, Ti, steel; 1200 x 800 mm"),
        ("Machining", "CNC turning", "AS9100", "up to 400 mm dia."), ("Machining", "Jig boring", "", "IT6"),
        ("Fabrication", "TIG welding", "AWS D17.1", "Al, steel"), ("Fabrication", "Sheet metal forming", "", "up to 6 mm"),
        ("Inspection", "CMM inspection", "AS9102 FAI", "1000 x 700 x 600 mm"), ("Inspection", "Penetrant inspection", "ASTM E1417", ""),
        ("Heat treatment", "Solution and age (aluminium)", "AMS 2770", ""), ("Finishing", "Chemical conversion coating", "MIL-DTL-5541", ""),
        ("Finishing", "Painting", "MIL-PRF-85285", ""), ("Assembly", "Mechanical assembly", "", ""),
        ("Inspection", "Hardness testing", "ASTM E18", "")]


def capabilities() -> list[dict]:
    out = []
    for i, (cat, proc, spec, lim) in enumerate(CAPS, 1):
        for fac in (FAC_M, FAC_F):
            if (cat == "Fabrication" and fac == FAC_M) or (cat == "Machining" and fac == FAC_F):
                continue
            out.append({"capability_id": f"CAP-{fac[-2:]}-{i:02d}", "facility_id": fac, "category": cat, "process": proc,
                        "specification": spec, "limits": lim, "evidence": "Quality manual 4.2; approval file",
                        "valid_until": "2027-12-31"})
    return out


WCS = [("MF-CNC5", FAC_M, "51A", "5-axis machining centre", "MACH-A"), ("MF-CNC3", FAC_M, "51B", "3-axis machining centre", "MACH-B"),
       ("MF-LATHE", FAC_M, "52A", "CNC lathe", "MACH-B"), ("MF-DEBURR", FAC_M, "53A", "Deburr bench", "BENCH"),
       ("MF-CMM", FAC_M, "58A", "CMM room", "INSP"), ("MF-ASSY", FAC_M, "55A", "Assembly cell", "BENCH"),
       ("FF-WELD", FAC_F, "61A", "Weld bay", "FAB"), ("FF-FORM", FAC_F, "62A", "Press brake", "FAB"),
       ("FF-PAINT", FAC_F, "64A", "Paint booth", "FIN")]


def work_centers() -> list[dict]:
    return [{"work_center_id": w, "facility_id": f, "rcc": rcc, "name": n, "rate_class": rc, "calendar": "2 shifts, 5 days"}
            for w, f, rcc, n, rc in WCS]


def machines() -> list[dict]:
    return [{"machine_id": f"M-{w[3:]}-{k}", "work_center_id": w, "facility_id": f, "rcc": rcc, "name": f"{n} #{k}", "rate_class": rc}
            for w, f, rcc, n, rc in WCS for k in (1, 2)]


SKILLS = [("MQ", "Machinist, qualified", "LAB-MQ"), ("AS", "Assembler", "LAB-AS"), ("AJ", "Inspector", "LAB-AJ"),
          ("DJ", "Welder", "LAB-DJ"), ("PF", "Painter / finisher", "LAB-PF"), ("SP", "Production planner", "LAB-SP")]


def skills() -> list[dict]:
    return [{"skill_code": c, "description": d, "rate_class": r} for c, d, r in SKILLS]


def tools() -> list[dict]:
    return [{"tool_code": f"T-{i:03d}", "description": d, "rate_class": "TOOL-STD" if i % 3 else "TOOL-SPECIAL"}
            for i, d in enumerate(["Vise set", "Fixture plate", "Ball end mill set", "Boring bar", "Thread gauge set",
                                   "Weld fixture", "Brake tooling", "Masking kit", "Torque wrench set"], 1)]


def rates() -> tuple[list, list, list]:
    labor, mach, tool = [], [], []
    for code, _, rc in SKILLS:
        base = {"MQ": 94, "AS": 78, "AJ": 88, "DJ": 91, "PF": 74, "SP": 82}[code]
        labor.append({"rate_class": rc, "amount": base, "currency": "USD", "effective_from": "2026-01-01",
                      "effective_to": "2026-12-31", "owner": "Finance", "approved_by": "Controller", "version": 1})
        labor.append({"rate_class": rc, "amount": round(base * 1.035, 2), "currency": "USD", "effective_from": "2027-01-01",
                      "owner": "Finance", "approved_by": "Controller", "version": 1})
    for rc, amt in (("MACH-A", 142), ("MACH-B", 96), ("INSP", 85), ("BENCH", 22), ("FAB", 64), ("FIN", 48)):
        mach.append({"rate_class": rc, "amount": amt, "currency": "USD", "effective_from": "2026-01-01", "owner": "Finance",
                     "approved_by": "Controller", "version": 1})
    for rc, amt in (("TOOL-STD", 6), ("TOOL-SPECIAL", 18)):
        tool.append({"rate_class": rc, "amount": amt, "currency": "USD", "effective_from": "2026-01-01", "owner": "Finance",
                     "approved_by": "Controller", "version": 1})
    return labor, mach, tool


FAMILIES = ["Bracket", "Housing", "Fitting", "Shaft", "Bushing", "Panel", "Frame", "Lever"]


def work_cards(rnd: random.Random) -> tuple[list, list]:
    cards, ops = [], []
    for i in range(1, 41):
        fam = FAMILIES[(i - 1) % len(FAMILIES)]
        wc = f"WC-{fam[:3].upper()}-{i:02d}"
        fac = FAC_F if fam in ("Panel", "Frame") else FAC_M
        cards.append({"work_card_id": wc, "version": 1, "facility_id": fac, "part_family": fam,
                      "part_number": EX_PART if i == 1 else "", "description": f"{fam} standard routing {i}"})
        plan = [("Receive and inspect material", "58A", "M-CMM-1", "AJ", "", 0.2, 1, 0.10, "yes", "no")]
        if fac == FAC_M:
            plan += [("CNC machine complete", "51A" if i % 2 else "51B", "M-CNC5-1" if i % 2 else "M-CNC3-1", "MQ", "T-003",
                      rnd.choice([1.5, 2.0, 2.5]), 2, 0.5, "no", "no"),
                     ("Deburr and break edges", "53A", "M-DEBURR-1", "AS", "", 0.0, 1, 0.25, "no", "no")]
        else:
            plan += [("Form", "62A", "M-FORM-1", "DJ", "T-007", 1.0, 1, 0.4, "no", "no"),
                     ("Weld per drawing", "61A", "M-WELD-1", "DJ", "T-006", 0.5, 1, 0.8, "no", "no")]
        if fam == "Bracket":
            plan += [("Radiographic inspection (subcontract)", "", "", "", "", 0.0, 0, 0.0, "yes", "yes"),
                     ("Anodise (subcontract)", "", "", "", "", 0.0, 0, 0.0, "no", "yes")]
        plan += [("Final inspection", "58A", "M-CMM-1", "AJ", "T-005", 0.3, 1, 0.3, "yes", "no")]
        for seq, (d, rcc, m, sk, tl, su, crew, run, insp, sub) in enumerate(plan, 1):
            ops.append({"work_card_id": wc, "version": 1, "seq": seq * 10, "rcc": rcc, "machine_id": m, "skill_code": sk,
                        "tool_code": tl, "gate": "Gate 3" if insp == "yes" else "", "crew": crew, "setup_hrs": su,
                        "setup_basis": "per lot", "run_hrs_per_unit": run, "inspection_flag": insp,
                        "subcontract_flag": sub, "description": d})
    return cards, ops


def material(rnd: random.Random) -> list[dict]:
    out = [{"part_number": "A356-CAST-4471", "description": "Bracket casting, A356-T6 (purchased)", "ui": "EA", "unit_cost": 212.0,
            "currency": "USD", "on_hand": 0, "lead_time_days": 70},
           {"part_number": "MS24693-C274", "description": "Screw, machine", "ui": "EA", "unit_cost": 0.42, "currency": "USD",
            "on_hand": 4800, "lead_time_days": 14},
           {"part_number": "NAS1149F0363P", "description": "Washer, flat", "ui": "EA", "unit_cost": 0.11, "currency": "USD",
            "on_hand": 12000, "lead_time_days": 10},
           {"part_number": "NPW-BSH-0312", "description": "Bushing, bronze", "ui": "EA", "unit_cost": 6.80, "currency": "USD",
            "on_hand": 40, "expected_receipt_qty": 200, "expected_receipt_date": "2027-01-15", "lead_time_days": 35}]
    for i in range(1, 57):
        out.append({"part_number": f"RM-{i:04d}", "description": rnd.choice(["Aluminium bar 6061-T6", "Aluminium plate 7075-T7351",
                                                                           "Steel bar 4340", "Titanium bar 6Al-4V", "Sheet 2024-T3"]),
                    "ui": rnd.choice(["FT", "LB", "EA"]), "unit_cost": round(rnd.uniform(2, 90), 2), "currency": "USD",
                    "on_hand": rnd.randint(0, 600), "lead_time_days": rnd.choice([14, 21, 35, 56, 90])})
    return out


def capacity(rnd: random.Random) -> list[dict]:
    out = []
    for w, *_ in WCS:
        for d in range(0, 28, 7):
            day = (TODAY + timedelta(days=d)).date().isoformat()
            avail = 80.0
            out.append({"work_center_id": w, "slot_date": day, "available_hrs": avail,
                        "committed_hrs": round(rnd.uniform(0.4, 0.97) * avail, 1)})
    return out


STAGES = ["New", "Review", "Engineering", "Production", "Finance", "Bid Approval"]
PARTS = ["Bracket", "Housing", "Fitting", "Shaft", "Bushing", "Panel", "Frame", "Lever", "Cover", "Mount"]


def opportunities(rnd: random.Random) -> tuple[list, list, list]:
    opps, tenders, lines = [], [], []
    for i in range(1, 91):
        oid = f"OPP-2026-{i + 2000:04d}"
        cust = rnd.choice(["FLA", "FLA", "FLA", "HTL", "MRS"])
        due = TODAY + timedelta(days=rnd.randint(-12, 45), hours=rnd.choice([0, 3, 5]))
        stage = STAGES[(i - 1) % 6]
        days_left = (due - TODAY).days
        status = "late" if days_left < 0 else "due soon" if days_left <= 5 else ("late start" if stage == "New" and days_left < 10 else "on time")
        part = rnd.choice(PARTS)
        opps.append({"opportunity_id": oid, "customer_id": cust, "title": f"{part} assembly, {rnd.randint(4, 200)} EA",
                     "source": rnd.choice(["shared queue", "matching", "portal", "manual"]),
                     "facility_id": FAC_F if part in ("Panel", "Frame") else FAC_M, "stage": stage,
                     "owner": rnd.choice(["bid.manager", "bid.lead2", "bid.lead3"]), "due_at": _iso(due),
                     "due_time_zone": "America/New_York", "status": status, "match_score": rnd.randint(42, 98),
                     "match_met": rnd.randint(4, 12), "match_possible": rnd.randint(0, 3), "match_needed": rnd.randint(0, 2)})
        issuer = {"FLA": "Federal Logistics Agency", "HTL": "Harbor Turbines Ltd", "MRS": "Meridian Rail Systems"}[cust]
        tid = f"T-{cust}-{i + 2000:04d}"
        tenders.append({"tender_id": tid, "opportunity_id": oid, "rfq_number": f"{cust}-26-Q-{i + 2000:04d}", "revision": "0",
                        "issued_by": issuer, "issue_date": (due - timedelta(days=30)).date().isoformat(),
                        "response_due_at": _iso(due), "delivery_requested": f"{rnd.choice([90, 120, 180])} days ARO",
                        "contract_type": "FFP", "fob": "Destination", "inspection_point": "Origin", "destination": "Depot 4"})
        lines.append({"tender_line_id": f"{tid}-0001", "tender_id": tid, "opportunity_id": oid, "line_number": "0001",
                      "part_number": f"NPW-{part[:3].upper()}-{rnd.randint(1000, 9999)}", "description": f"{part} assembly",
                      "quantity": rnd.randint(4, 200), "uom": "EA", "delivery_schedule": "180 days ARO"})
    return opps, tenders, lines


def worked_example() -> dict:
    """The bracket assembly, modelled on the storyboard (all identifiers made up)."""
    due = datetime(2026, 12, 18, 16, 0, tzinfo=timezone(timedelta(hours=-5)))
    opp = {"opportunity_id": EX_OPP, "customer_id": "FLA", "title": "Bracket assembly NPW-BRK-4471-A, 24 EA (end user Ridgeline Air Wing)",
           "source": "matching", "facility_id": FAC_M, "stage": "Engineering", "owner": "bid.manager", "due_at": _iso(due),
           "due_time_zone": "America/New_York", "status": "on time", "match_score": 81, "match_met": 9, "match_possible": 2,
           "match_needed": 1}
    tender = {"tender_id": EX_TENDER, "opportunity_id": EX_OPP, "rfq_number": "FLA-26-Q-0147", "revision": "0",
              "issued_by": "Federal Logistics Agency", "buyer_contact_id": "C-FLA-01", "issue_date": "2026-11-12",
              "response_due_at": _iso(due), "delivery_requested": "180 days ARO", "contract_type": "FFP",
              "fob": "Destination", "inspection_point": "Origin", "destination": "Ridgeline Air Wing, Building 7"}
    line = {"tender_line_id": f"{EX_TENDER}-0001", "tender_id": EX_TENDER, "opportunity_id": EX_OPP, "line_number": "0001",
            "part_number": EX_PART, "description": "Bracket assembly, cast and machined", "quantity": 24, "uom": "EA",
            "delivery_schedule": "180 days ARO", "drawing_number": EX_DWG, "drawing_revision": "C",
            "source_control": "Northfield Precision Works or approved source", "end_item": "RX-9 trainer aircraft",
            "nsn": EX_NSN, "niin": EX_NSN[-11:].replace("-", ""), "cage_code": "0NPW1"}
    reqs = [
        ("REQ-001", "3.1", "materials", "The bracket shall be cast from A356-T6 aluminium per AMS 4218.", "yes"),
        ("REQ-002", "3.2", "processes", "Castings shall be radiographically inspected per ASTM E1742, grade B.", "yes"),
        ("REQ-003", "3.3", "dimensions", "Bore A shall be 12.700 +0.018/-0.000 mm.", "yes"),
        ("REQ-004", "3.4", "GD&T", "Datum B surface shall be flat within 0.05 mm.", "yes"),
        ("REQ-005", "3.5", "specifications", "The part shall be anodised per MIL-A-8625 Type II Class 1.", "yes"),
        ("REQ-006", "4.1", "inspection", "First article inspection shall be performed per AS9102.", "yes"),
        ("REQ-007", "4.2", "QA", "The contractor shall comply with quality assurance provisions QAP-FLA-0147.", "yes"),
        ("REQ-008", "5.1", "packaging", "Each unit shall be packed per ASTM D3951.", "yes"),
        ("REQ-009", "5.2", "marking", "Parts shall be marked with part number and serial number per MIL-STD-130.", "yes"),
        ("REQ-010", "6.1", "certification", "A certificate of conformance shall accompany each shipment.", "yes"),
        ("REQ-011", "3.6", "features", "Edges should be broken 0.2 to 0.5 mm.", "no"),
    ]
    requirements = [{"requirement_id": f"{EX_TENDER}-{r}", "tender_id": EX_TENDER, "opportunity_id": EX_OPP, "ref": r, "section": s,
                     "category": c, "requirement_text": t, "mandatory": m, "source_page": 2 + i // 4,
                     "source_paragraph": s, "extraction_method": "manual", "extraction_confidence": 100,
                     "reviewed_by": "engineer.one"} for i, (r, s, c, t, m) in enumerate(reqs)]
    disp = [{"requirement_id": f"{EX_TENDER}-{r}", "bid_version_id": EX_BV, "opportunity_id": EX_OPP,
             "disposition": d, "evidence": e, "decided_by": "engineer.one", "reason": why}
            for r, d, e, why in [
                ("REQ-001", "qualified subcontract", "SE-2026-031", "No foundry in house: qualified foundry partner (sourcing event)"),
                ("REQ-002", "qualified subcontract", "SE-2026-032", "Radiography subcontracted"),
                ("REQ-003", "in-house", "CAP-MF-01", "5-axis machining"), ("REQ-004", "in-house", "CAP-MF-06", "CMM"),
                ("REQ-005", "qualified subcontract", "SE-2026-034", "Anodise subcontracted"),
                ("REQ-006", "in-house", "CAP-MF-06", ""), ("REQ-007", "clarification", "", "QAP revision not in the package"),
                ("REQ-008", "in-house", "", ""), ("REQ-009", "in-house", "", ""), ("REQ-010", "in-house", "", ""),
                ("REQ-011", "in-house", "", "")]]
    bid = {"bid_id": EX_BID, "opportunity_id": EX_OPP, "facility_id": FAC_M, "current_version": 1, "decision": "bid"}
    plan = [  # from work card WC-BRA-01; labour = run x crew, machine = run (acceptance check 3: 0.5 h x 2 = 1.0 / 0.5)
        (10, "58A", "M-CMM-1", "AJ", "", 0.2, 1, 0.10, "Receive and inspect casting"),
        (20, "51A", "M-CNC5-1", "MQ", "T-003", 2.0, 2, 0.5, "CNC machine complete"),
        (30, "53A", "M-DEBURR-1", "AS", "", 0.0, 1, 0.25, "Deburr and break edges"),
        (40, "", "", "", "", 0.0, 0, 0.0, "Radiographic inspection (subcontract)"),
        (50, "", "", "", "", 0.0, 0, 0.0, "Anodise (subcontract)"),
        (60, "58A", "M-CMM-1", "AJ", "T-005", 0.3, 1, 0.3, "Final inspection")]
    plan_lines = [{"bid_version_id": EX_BV, "opportunity_id": EX_OPP, "seq": s, "work_card_id": "WC-BRA-01", "work_card_version": 1,
                   "work_card_op": s, "rcc": rcc, "machine_id": m, "skill_code": sk, "tool_code": tl, "crew": crew,
                   "setup_hrs": su, "setup_basis": "per lot", "run_hrs_per_unit": run, "labor_hrs": round(run * crew, 3),
                   "machine_hrs": run if m else 0, "description": d, "internal_only": "yes" if m else "no"}
                  for s, rcc, m, sk, tl, su, crew, run, d in plan]
    mat = [{"bid_version_id": EX_BV, "opportunity_id": EX_OPP, "line_number": "M1", "part_number": "A356-CAST-4471", "quantity": 24,
            "ui": "EA", "usage_factor_pct": 104, "unit_cost": 212.0, "material_source": "purchase", "availability_date": "2027-02-10"},
           {"bid_version_id": EX_BV, "opportunity_id": EX_OPP, "line_number": "M2", "part_number": "NPW-BSH-0312", "quantity": 48,
            "ui": "EA", "usage_factor_pct": 100, "unit_cost": 6.80, "material_source": "receipt", "availability_date": "2027-01-15"},
           {"bid_version_id": EX_BV, "opportunity_id": EX_OPP, "line_number": "M3", "part_number": "MS24693-C274", "quantity": 96,
            "ui": "EA", "usage_factor_pct": 100, "unit_cost": 0.42, "material_source": "stock", "availability_date": "2026-11-29"}]
    hrs = sum(p["labor_hrs"] for p in plan_lines) * 24
    costs = [  # supplier-quoted costs join through link.py in Phase 3; until the openings these are estimates
        ("CE-0147-01", "raw material", "recurring", "qty x unit cost", round(24 * 1.04 * 212.0, 2), "material_item A356-CAST-4471 (estimate)"),
        ("CE-0147-02", "purchased part", "recurring", "qty x unit cost", round(48 * 6.80 + 96 * 0.42, 2), "material_item NPW-BSH-0312, MS24693-C274"),
        ("CE-0147-03", "direct labor", "recurring", "hours x rate", round(hrs * 92.0, 2), "labor_rate LAB-MQ/LAB-AS/LAB-AJ 2026-01-01"),
        ("CE-0147-04", "machining/forming", "recurring", "hours x rate", round(24 * 0.5 * 142.0, 2), "machine_rate MACH-A 2026-01-01"),
        ("CE-0147-05", "subcontract", "recurring", "quote", 2160.0, "estimate pending SE-2026-032 opening"),
        ("CE-0147-06", "subcontract", "recurring", "quote", 1440.0, "estimate pending SE-2026-034 opening"),
        ("CE-0147-07", "tooling & fixtures", "non-recurring", "qty x unit cost", 3800.0, "fixture plate T-002, first article"),
    ]
    cost_rows = [{"cost_element_id": c, "bid_version_id": EX_BV, "opportunity_id": EX_OPP, "category": cat, "recurring": rec,
                  "basis": b, "amount": amt, "currency": "USD", "lineage_ref": ref} for c, cat, rec, b, amt, ref in costs]
    recurring = sum(c[4] for c in costs if c[2] == "recurring")
    total = round((recurring + 3800.0) * 1.18, 2)
    first = round((recurring / 24 + 3800.0) * 1.18, 2)
    add = round(recurring / 24 * 1.18, 2)
    price = {"bid_version_id": EX_BV, "opportunity_id": EX_OPP, "tender_line_id": f"{EX_TENDER}-0001", "quantity_break": 24,
             "first_unit_price": first, "additional_unit_price": add, "total_price": total, "margin_pct": 18}
    bv = {"bid_version_id": EX_BV, "bid_id": EX_BID, "opportunity_id": EX_OPP, "version": 1, "kind": "draft", "state": "Engineering",
          "total_first_unit": first, "total_additional_unit": add, "total_price": total, "total_hours": round(hrs, 2),
          "total_material": round(costs[0][4] + costs[1][4], 2), "delivery_commitment_date": "2027-05-28",
          "driving_constraint": "casting lead time (70 days) + radiography"}
    journal = [{"journal_entry_id": "J-0147-1", "opportunity_id": EX_OPP, "author": "bid.manager", "entry_at": "2026-11-20",
                "entry_text": "Match analysis: establish a qualified foundry partner; verify subcontracted radiographic inspection.",
                "certified_no_classified": "yes"}]
    drawing = (f"DRAWING {EX_DWG} REV C - BRACKET ASSEMBLY {EX_PART}\n"
               "CUI // SP-CTI - Controlled Unclassified Information (fictional demo document)\n"
               "NOTES:\n1. MATERIAL: A356-T6 ALUMINIUM CASTING PER AMS 4218.\n"
               "2. RADIOGRAPHIC INSPECTION PER ASTM E1742, GRADE B.\n3. ANODISE PER MIL-A-8625 TYPE II CLASS 1.\n"
               "4. BREAK SHARP EDGES 0.2-0.5 MM.\n5. MARK PART NUMBER AND SERIAL NUMBER PER MIL-STD-130.\n")
    qap = "QAP-FLA-0147 (fictional): first article per AS9102; certificate of conformance with each shipment.\n"
    return {"opp": opp, "tender": tender, "line": line, "requirements": requirements, "dispositions": disp, "bid": bid, "bv": bv,
            "plan": plan_lines, "material": mat, "costs": cost_rows, "price": price, "journal": journal,
            "drawing": drawing, "qap": qap}


def sourcing() -> dict:
    events = [{"sourcing_event_id": e, "kind": "RFQ", "title": t, "owner": "buyer.one",
               "opens_at": _iso(TODAY - timedelta(days=20)), "opening_at": _iso(at), "closes_at": _iso(at - timedelta(hours=1)),
               "state": "closed" if at < TODAY else "published", "bid_version_id": EX_BV if e != "SE-2026-033" else "",
               "sealed": "yes", "two_person_opening": "no", "base_currency": "USD"} for e, (t, at) in EVENTS.items()]
    lines = [{"sourcing_event_id": "SE-2026-031", "event_line_id": "1", "item": "Bracket casting A356-T6 per NPW-DWG-88213-C",
              "quantity": 26, "uom": "EA", "need_date": "2027-02-10", "spec_reference": "AMS 4218", "material_line_ref": f"{EX_BV}/M1"},
             {"sourcing_event_id": "SE-2026-032", "event_line_id": "1", "item": "Radiographic inspection, ASTM E1742 grade B",
              "quantity": 24, "uom": "EA", "need_date": "2027-03-01", "process_plan_line_ref": f"{EX_BV}/40"},
             {"sourcing_event_id": "SE-2026-033", "event_line_id": "1", "item": "Aluminium bar 6061-T6, 50 mm", "quantity": 400,
              "uom": "FT", "need_date": "2027-01-20"},
             {"sourcing_event_id": "SE-2026-033", "event_line_id": "2", "item": "Aluminium plate 7075-T7351, 25 mm", "quantity": 1200,
              "uom": "LB", "need_date": "2027-01-20"},
             {"sourcing_event_id": "SE-2026-034", "event_line_id": "1", "item": "Anodise Type II Class 1 and seal", "quantity": 24,
              "uom": "EA", "need_date": "2027-03-15", "process_plan_line_ref": f"{EX_BV}/50"}]
    invited = [{"sourcing_event_id": e, "organisation_id": o, "invited_at": _iso(TODAY - timedelta(days=20)), "acknowledged": "yes",
                "declined": "no"} for e, orgs in {"SE-2026-031": ["IVC", "KST"], "SE-2026-032": ["CVN"], "SE-2026-033": ["AMS"],
                                                  "SE-2026-034": ["BLF"]}.items() for o in orgs]
    bids = [("Q-IVC-1187", "SE-2026-031", "Ironvale Castings", 1), ("Q-IVC-1187", "SE-2026-031", "Ironvale Castings", 2),
            ("Q-KST-55", "SE-2026-031", "Kestrel Foundry Group", 1), ("Q-CVN-2026-88", "SE-2026-032", "ClearView NDT Services", 1),
            ("Q-CVN-2026-91", "SE-2026-032", "ClearView NDT Services", 1), ("Q-AMS-7781", "SE-2026-033", "Alder Metals Supply", 1),
            ("Q-AMS-7790", "SE-2026-033", "Alder Metals Supply", 1), ("Q-BLF-301", "SE-2026-034", "Brightline Finishing", 1),
            ("Q-BLF-302", "SE-2026-034", "Brightline Finishing", 1)]
    sbids = [{"supplier_bid_id": q, "sourcing_event_id": e, "supplier": s, "version": v,
              "received_at": _iso(TODAY - timedelta(days=8 - v)), "state": "superseded" if (q == "Q-IVC-1187" and v == 1) else "received",
              "late": "no"} for q, e, s, v in bids]
    # each supplier's own spreadsheet layout and currency
    files = {
        "SE-2026-031": [
            ("Ironvale_Castings_Quote_Q-IVC-1187.csv", "csv", None,
             [{"Quote No": "Q-IVC-1187", "Event": "SE-2026-031", "Line": "1", "Supplier": "Ironvale Castings", "Rev": 1,
               "Qty": 26, "UOM": "EA", "Price": 198.50, "Currency": "USD", "Lead Time": 63, "MOQ": 20,
               "Valid Until": "2027-01-31", "Incoterms": "FCA", "Remarks": "Pattern charge included"}]),
            ("Ironvale_Castings_Quote_Q-IVC-1187_rev2.csv", "csv", None,
             [{"Quote No": "Q-IVC-1187", "Event": "SE-2026-031", "Line": "1", "Supplier": "Ironvale Castings", "Rev": 2,
               "Qty": 26, "UOM": "EA", "Price": 214.00, "Currency": "USD", "Lead Time": 56, "MOQ": 20,
               "Valid Until": "2027-02-28", "Incoterms": "FCA", "Remarks": "Revised: alloy surcharge"}]),
            ("Kestrel_Angebot_55.xlsx", "xlsx", "Kestrel Foundry Group - Angebot",
             [{"quoteid": "Q-KST-55", "sourcingevent": "SE-2026-031", "item": "1", "vendor": "Kestrel Foundry Group", "ver": 1,
               "quantity": 26, "unit": "EA", "unitprice": 171.20, "curr": "EUR", "leadtimedays": 77, "minorder": 26,
               "validity": "2027-01-15", "terms": "EXW", "notes": "Tooling extra"}]),
        ],
        "SE-2026-032": [
            ("ClearView_NDT_88.xlsx", "xlsx", "ClearView NDT Services - quotation",
             [{"quoteid": "Q-CVN-2026-88", "eventid": "SE-2026-032", "lineno": "1", "suppliername": "ClearView NDT Services",
               "versionno": 1, "qty": 24, "uom": "EA", "rate": 61.00, "ccy": "GBP", "deliverydays": 10, "minqty": 12,
               "expiry": "2027-02-01", "deliveryterms": "DAP", "comments": "Film and report per part"}]),
            ("ClearView_NDT_91.xlsx", "xlsx", "ClearView NDT Services - quotation (alternative: digital RT)",
             [{"quoteid": "Q-CVN-2026-91", "eventid": "SE-2026-032", "lineno": "1", "suppliername": "ClearView NDT Services",
               "versionno": 1, "qty": 24, "uom": "EA", "rate": 54.50, "ccy": "GBP", "deliverydays": 7, "minqty": 12,
               "expiry": "2027-02-01", "deliveryterms": "DAP", "comments": "Digital radiography"}]),
        ],
        "SE-2026-033": [
            ("Alder_Metals_7781.csv", "csv", None,
             [{"bidid": "Q-AMS-7781", "rfqid": "SE-2026-033", "itemno": "1", "vendorname": "Alder Metals Supply", "version": 1,
               "orderqty": 400, "um": "FT", "unitcost": 11.40, "currencycode": "USD", "leadtimedays": 12, "minimumorder": 100,
               "quotevalidity": "2026-12-31", "incoterm": "FOB", "remarks": "Mill certs included"}]),
            ("Alder_Metals_7790.csv", "csv", None,
             [{"bidid": "Q-AMS-7790", "rfqid": "SE-2026-033", "itemno": "2", "vendorname": "Alder Metals Supply", "version": 1,
               "orderqty": 1200, "um": "LB", "unitcost": 7.95, "currencycode": "USD", "leadtimedays": 21, "minimumorder": 500,
               "quotevalidity": "2026-12-31", "incoterm": "FOB", "remarks": ""}]),
        ],
        "SE-2026-034": [
            ("Brightline_301.xlsx", "xlsx", "Brightline Finishing GmbH",
             [{"quoteno": "Q-BLF-301", "event": "SE-2026-034", "line": "1", "vendor": "Brightline Finishing", "rev": 1, "qty": 24,
               "uom": "EA", "price": 38.00, "currency": "EUR", "leadtime": 9, "moq": 24, "validuntil": "2027-03-01",
               "incoterms": "DAP", "remarks": "Type II Class 1, dichromate seal"}]),
            ("Brightline_302.xlsx", "xlsx", "Brightline Finishing GmbH",
             [{"quoteno": "Q-BLF-302", "event": "SE-2026-034", "line": "1", "vendor": "Brightline Finishing", "rev": 1, "qty": 24,
               "uom": "EA", "price": 41.50, "currency": "EUR", "leadtime": 6, "moq": 24, "validuntil": "2027-03-01",
               "incoterms": "DAP", "remarks": "Express"}]),
        ],
    }
    fx = [{"currency": c, "base_currency": "USD", "rate": r, "effective_from": "2026-11-01", "rate_source": "demo (fictional rates)"}
          for c, r in (("EUR", 1.08), ("GBP", 1.27), ("USD", 1.0))]
    return {"events": events, "lines": lines, "invited": invited, "bids": sbids, "files": files, "fx": fx}


# ---------------------------------------------------------------- the loader

def load(user: str = "demo loader", reset: bool = False) -> dict:
    if not (user or "").strip():
        raise ValueError("Say who is loading the demo data")
    if reset and get_db().records.count_documents({}, limit=1):
        governance.delete_data(None, governance.DELETE_ALL_PHRASE, user, "demo reset")
    packs.ensure_core()
    packs.enable("defense", user)
    rnd = random.Random(7)
    loaded = []

    def put(name, rows, entity, cls, scope=None, seal=None, fmt="csv", title=None):
        data = _xlsx(rows, title) if fmt == "xlsx" else _csv(rows)
        res = _load(name, data, entity, cls, scope, seal)
        loaded.append({"file": name, "entity": entity, "classification": cls,
                       "records": sum(r.get("records", 0) for r in res), "sealed": bool(seal)})

    # shared and facility reference data
    put("organisations.csv", organisations(), "organisation", "Public")
    put("contacts.csv", contacts(), "contact", "Internal")
    put("capabilities.csv", capabilities(), "capability", "Internal")
    put("work_centres.csv", work_centers(), "work_center", "Internal")
    put("machines.csv", machines(), "machine", "Internal")
    put("skills.csv", skills(), "skill", "Internal")
    put("tools.csv", tools(), "tool", "Internal")
    labor, mach, tool = rates()
    put("labour_rates.csv", labor, "labor_rate", "Commercially confidential")
    put("machine_rates.csv", mach, "machine_rate", "Commercially confidential")
    put("tool_rates.csv", tool, "tool_rate", "Commercially confidential")
    cards, ops = work_cards(rnd)
    put("work_cards.csv", cards, "work_card", "Internal")
    put("work_card_operations.csv", ops, "work_card_operation", "Internal")
    put("stock.csv", material(rnd), "material_item", "Internal")
    put("capacity.csv", capacity(rnd), "capacity_slot", "Internal")

    # the pipeline: 90 RFQs across the six stages
    opps, tenders, lines = opportunities(rnd)
    put("rfq_queue.csv", opps, "opportunity", "Commercially confidential")
    put("rfq_tenders.csv", tenders, "tender", "Commercially confidential")
    put("rfq_lines.csv", lines, "tender_line", "Commercially confidential")

    # the worked example (bracket assembly)
    ex = worked_example()
    scope = {"opportunity_id": EX_OPP}
    put("example_opportunity.csv", [ex["opp"]], "opportunity", "Commercially confidential", scope)
    put("example_tender.csv", [ex["tender"]], "tender", "Commercially confidential", scope)
    put("example_tender_line.csv", [ex["line"]], "tender_line", "CUI", scope)
    put("example_requirements.csv", ex["requirements"], "requirement", "CUI", scope)
    put("example_dispositions.csv", ex["dispositions"], "requirement_disposition", "Commercially confidential", scope)
    put("example_bid.csv", [ex["bid"]], "bid", "Commercially confidential", scope)
    put("example_bid_version.csv", [ex["bv"]], "bid_version", "Commercially confidential", scope)
    put("example_process_plan.csv", ex["plan"], "process_plan_line", "Commercially confidential", scope)
    put("example_material.csv", ex["material"], "material_line", "Commercially confidential", scope)
    put("example_costs.csv", ex["costs"], "cost_element", "Commercially confidential", scope)
    put("example_price.csv", [ex["price"]], "price_line", "Commercially confidential", scope)
    put("example_journal.csv", ex["journal"], "journal_entry", "Internal", scope)
    for name, text in ((f"{EX_DWG}-C_drawing_notes.txt", ex["drawing"]), ("QAP-FLA-0147.txt", ex["qap"])):
        res = _load(name, text.encode(), None, "CUI", scope)
        loaded.append({"file": name, "entity": "document", "classification": "CUI", "records": 0,
                       "note": "; ".join(r.get("note", "") for r in res if r.get("note"))})

    # buy side: four sealed sourcing events and the suppliers' responses
    s = sourcing()
    put("fx_rates.csv", s["fx"], "fx_rate", "Public")
    put("sourcing_events.csv", s["events"], "sourcing_event", "Commercially confidential")
    put("event_lines.csv", s["lines"], "event_line", "Commercially confidential")
    put("invited_suppliers.csv", s["invited"], "invited_supplier", "Commercially confidential")
    put("supplier_bids.csv", s["bids"], "supplier_bid", "Commercially confidential")
    for ev, quotes in s["files"].items():
        for name, fmt, title, rows in quotes:
            put(name, rows, "supplier_bid_line", "Commercially confidential", {"sourcing_event_id": ev}, seal=ev, fmt=fmt, title=title)

    # need-to-know teams (usernames only; the people are created in the admin console)
    access.set_team("opportunity", EX_OPP, [{"username": "bid.manager", "role": "owner"},
                                            {"username": "engineer.one", "role": "engineering"},
                                            {"username": "finance.one", "role": "pricing"}], user)
    for ev in EVENTS:
        access.set_team("sourcing_event", ev, [{"username": "buyer.one", "role": "owner"},
                                               {"username": "opener.one", "role": "opener"}], user)
    governance.audit("demo_data_loaded", user, {"files": len(loaded), "records": sum(x["records"] for x in loaded)})
    return {"loaded": loaded, "files": len(loaded), "records": sum(x["records"] for x in loaded),
            "worked_example": {"opportunity_id": EX_OPP, "bid_version_id": EX_BV, "part_number": EX_PART},
            "sourcing_events": {e: {"opening_at": _iso(at), "can_open_now": at <= datetime.now(timezone.utc)}
                                for e, (_, at) in EVENTS.items()}}


if __name__ == "__main__":
    import json
    print(json.dumps(load("demo loader (command line)", reset="--reset" in sys.argv), indent=1, default=str)[:4000])
