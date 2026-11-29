"""Builds app/packs/pioneer_core.json, defense.json and commercial.json (DESIGN.md section 3).

The JSON files are what the application reads; this script is how they were written, and it
checks that a field name has one type across every entity (the registry requires it).

    python tools/build_packs.py app/packs
"""
import json
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
T, NUM, DT = "text", "number", "date"
TYPES: dict[str, str] = {}


def f(name, typ=T, desc="", syn=(), req=False, allowed=None, mn=None):
    if TYPES.setdefault(name, typ) != typ:
        raise SystemExit(f"type clash on {name}: {TYPES[name]} vs {typ}")
    d = {"name": name, "type": typ, "description": desc or name.replace("_", " ").capitalize()}
    if syn:
        d["synonyms"] = list(syn)
    if req:
        d["required"] = True
    if allowed:
        d["allowed"] = list(allowed)
    if mn is not None:
        d["min"] = mn
    return d


def ent(name, label, domain, key, fields, module=None, scope=None, sealed=None, desc="", key_mode="snapshot",
        freshness=None):
    e = {"name": name, "label": label, "domain": domain, "description": desc or label, "key": key,
         "key_mode": key_mode, "fields": fields}
    if module:
        e["module"] = module
    if scope:
        e["scope_field"] = scope
    if sealed:
        e["sealed"] = sealed
    if freshness:
        e["freshness_field"], e["freshness_days"] = freshness
    names = {x["name"] for x in fields}
    assert set(key) <= names, (name, key)
    return e


OPP = {"opportunity_id": "opportunity_id"}
EVT = {"sourcing_event_id": "sourcing_event_id"}
YN = ["yes", "no"]

# common field factories
opp_id = lambda req=True: f("opportunity_id", T, "Opportunity this belongs to (need-to-know scope)", ["opportunity", "oppid", "opportunityno"], req)
evt_id = lambda req=True: f("sourcing_event_id", T, "Sourcing event this belongs to (need-to-know scope)", ["sourcingevent", "eventid", "event", "rfqid"], req)
bv_id = lambda req=True: f("bid_version_id", T, "Bid version (revision)", ["bidversion", "revisionid"], req)
version = lambda: f("version", NUM, "Version number; a change writes a new version", ["ver", "rev", "versionno"], mn=1)
facility = lambda req=False: f("facility_id", T, "Own facility (organisation of kind own_facility)", ["facility", "site", "plant", "depot"], req)
part = lambda req=False: f("part_number", T, "Part number", ["partno", "pn", "partnumber", "item", "itemno", "material", "matnr", "itemcode"], req)
desc = lambda: f("description", T, "Description", ["desc", "itemdescription", "nomenclature", "text", "maktx", "itemname"])
qty = lambda req=False: f("quantity", NUM, "Quantity", ["qty", "quantity", "orderqty", "requiredqty"], req, mn=0)
uom = lambda: f("uom", T, "Unit of measure", ["unit", "unitofmeasure", "um", "meins"])
currency = lambda: f("currency", T, "Currency (ISO 4217)", ["curr", "ccy", "currencycode"])
rate_class = lambda: f("rate_class", T, "Rate class used to look up the hourly rate", ["rateclass", "rateclasscode"])
rcc = lambda: f("rcc", T, "Resource control centre (work centre code)", ["rcc", "resourcecontrolcenter", "workcentercode"])

core = []

# ---------------------------------------------------------------- 3.1 shared
core += [
    ent("organisation", "Organisation", "shared", ["organisation_id"], [
        f("organisation_id", T, "Organisation identifier", ["orgid", "organizationid", "customerid", "supplierid", "vendorid"], True),
        f("name", T, "Name", ["organisationname", "organizationname", "companyname", "suppliername", "customername"], True),
        f("kind", T, "customer / supplier / own_facility / agency", ["type", "orgtype", "organisationtype"],
          allowed=["customer", "supplier", "own_facility", "agency"]),
        f("registration_number", T, "Company / tax registration number", ["registrationno", "companyno", "taxid"]),
        f("country", T, "Country (ISO 3166)", ["countrycode", "nation"]),
        f("certifications", T, "Certifications held (AS9100, ISO 9001, ITAR-registered ...)", ["certs", "qualitycertifications"]),
    ], desc="Customer, supplier, agency, or one of our own facilities (kind own_facility)"),
    ent("contact", "Contact", "shared", ["contact_id"], [
        f("contact_id", T, "Contact identifier", ["contactno"], True),
        f("organisation_id", T, "Organisation", ["orgid", "organizationid", "company"]),
        f("name", T), f("role", T, "Role, e.g. buyer, contracting officer", ["title", "jobtitle"]),
        f("email", T, "Email address", ["mail", "emailaddress"]), f("phone", T, "Phone", ["telephone", "tel"]),
    ]),
    ent("document", "Document", "shared", ["sha256"], [
        f("sha256", T, "SHA-256 of the file content (same hash = same document)", ["hash", "filehash"], True),
        f("filename", T, "File name", ["file", "name"]), f("mime", T, "Media type", ["contenttype", "mimetype"]),
        f("size_bytes", NUM, "Size in bytes", ["size", "bytes"]), f("storage_uri", T, "Where the original file is kept"),
        version(), f("supersedes_sha256", T, "Document this one replaces"),
        f("page_count", NUM, "Pages"), f("text_status", T, "Text extraction status", allowed=["pending", "done", "failed", "not needed"]),
    ], desc="Every file lands here first (Bronze)"),
    ent("journal_entry", "Journal entry", "shared", ["journal_entry_id"], [
        f("journal_entry_id", T, "Journal entry identifier", [], True), opp_id(),
        f("author", T, "Who wrote it", ["user", "by"], True), f("entry_at", DT, "When", ["date", "createdat", "timestamp"], True),
        f("entry_text", T, "Entry text", ["text", "note", "comment"], True),
        f("certified_no_classified", T, "Author certified the entry holds no classified information", ["certified"], True, YN),
    ], module="sell", scope=OPP, desc="Append-only journal per opportunity (storyboard Journal)"),
    ent("fx_rate", "FX rate", "shared", ["currency", "base_currency", "effective_from"], [
        currency(), f("base_currency", T, "Base currency (ISO 4217)", ["basecurrency", "tocurrency"], True),
        f("rate", NUM, "Units of base currency per unit of currency", ["fxrate", "exchangerate"], True, mn=0),
        f("effective_from", DT, "Rate valid from", ["validfrom", "from", "startdate"], True),
        f("effective_to", DT, "Rate valid to", ["validto", "to", "enddate"]),
        f("rate_source", T, "Where the rate comes from", ["source"]),
    ], desc="Effective-dated exchange rates used to normalise supplier quotes"),
]
core[4]["fields"][0]["required"] = True

# ---------------------------------------------------------------- 3.2 facility capability and capacity
rate_fields = lambda: [
    rate_class(), f("amount", NUM, "Rate per hour", ["rate", "hourlyrate", "price", "cost"], True, mn=0), currency(),
    f("effective_from", DT, "Rate valid from", ["validfrom", "from", "startdate"], True),
    f("effective_to", DT, "Rate valid to", ["validto", "to", "enddate"]),
    f("owner", T, "Rate owner (Finance)", ["rateowner"]), f("approved_by", T, "Approved by", ["approver"]), version(),
]
core += [
    ent("capability", "Capability", "facility", ["capability_id"], [
        f("capability_id", T, "Capability identifier", [], True), facility(True),
        f("category", T, "Machining, Fabrication, Inspection, Heat treatment, Finishing ...", ["capabilitycategory", "processcategory"], True),
        f("process", T, "Process", ["processname", "operation"]), f("specification", T, "Specification / standard", ["spec", "standard"]),
        f("limits", T, "Limits: material, size, tolerance", ["limitations", "envelope"]),
        f("evidence", T, "Evidence (approval, certificate, first article)", ["proof", "certificate"]),
        f("valid_until", DT, "Valid until", ["expiry", "expires", "validto"]),
    ]),
    ent("work_center", "Work centre", "facility", ["work_center_id"], [
        f("work_center_id", T, "Work centre identifier", ["workcenter", "workcentre", "wc"], True), facility(), rcc(),
        f("name", T), rate_class(), f("calendar", T, "Working calendar", ["shiftcalendar", "shifts"]),
    ]),
    ent("machine", "Machine", "facility", ["machine_id"], [
        f("machine_id", T, "Machine identifier", ["machine", "equipment", "equipmentno"], True),
        f("work_center_id", T, "Work centre identifier", ["workcenter", "workcentre", "wc"]), facility(), rcc(), f("name", T), rate_class(),
    ]),
    ent("skill", "Skill", "facility", ["skill_code"], [
        f("skill_code", T, "Skill code (MQ, AS, AJ, DJ ...)", ["skill", "skillcode", "trade", "craft"], True), desc(), rate_class(),
    ]),
    ent("tool", "Tool", "facility", ["tool_code"], [
        f("tool_code", T, "Tool code", ["tool", "toolno", "toolcode"], True), desc(), rate_class(),
    ]),
    ent("work_card", "Work card", "facility", ["work_card_id", "version"], [
        f("work_card_id", T, "Work card identifier", ["workcard", "workcardno", "routing", "routingno"], True), version(), facility(),
        f("part_family", T, "Part or process family", ["family", "processfamily"]), part(), desc(),
    ], desc="Reusable library of operations; copied into a bid, never edited in place"),
    ent("work_card_operation", "Work card operation", "facility", ["work_card_id", "version", "seq"], [
        f("work_card_id", T, "Work card identifier", ["workcard", "workcardno", "routing", "routingno"], True), version(),
        f("seq", NUM, "Operation sequence", ["op", "opno", "operation", "sequence"], True), rcc(),
        f("machine_id", T, "Machine identifier", ["machine", "equipment"]), f("skill_code", T, "Skill code", ["skill", "trade"]),
        f("tool_code", T, "Tool code", ["tool", "toolno"]), f("gate", T, "Gate / inspection point", ["inspectiongate"]),
        f("crew", NUM, "Operators on the operation", ["operators", "crewsize", "men"], mn=0),
        f("setup_hrs", NUM, "Setup hours", ["setup", "setuphours"], mn=0),
        f("setup_basis", T, "per lot / per unit / once", ["setupper"], allowed=["per lot", "per unit", "once"]),
        f("run_hrs_per_unit", NUM, "Run hours per unit", ["run", "runhours", "runtime", "hoursperunit"], mn=0),
        f("inspection_flag", T, "Inspection operation", ["inspection"], allowed=YN),
        f("subcontract_flag", T, "Subcontracted operation", ["subcontract", "outside"], allowed=YN), desc(),
    ]),
    ent("labor_rate", "Labour rate", "facility", ["rate_class", "effective_from"], rate_fields(), desc="Effective-dated labour rate"),
    ent("machine_rate", "Machine rate", "facility", ["rate_class", "effective_from"], rate_fields(), desc="Effective-dated machine rate"),
    ent("tool_rate", "Tool rate", "facility", ["rate_class", "effective_from"], rate_fields(), desc="Effective-dated tool rate"),
    ent("material_item", "Material item", "facility", ["part_number"], [
        part(True), desc(), f("ui", T, "Unit of issue", ["unitofissue", "ui", "meins", "uom"]),
        f("unit_cost", NUM, "Cost per unit", ["unitcost", "cost", "price", "unitprice", "stprs", "verpr", "netpr"], mn=0), currency(),
        f("on_hand", NUM, "Quantity on hand", ["onhand", "stock", "qtyonhand", "labst", "unrestricted"], mn=0),
        f("expected_receipt_qty", NUM, "Quantity on order", ["onorder", "dueinqty"], mn=0),
        f("expected_receipt_date", DT, "Expected receipt date", ["duein", "expecteddate", "eta"]),
        f("lead_time_days", NUM, "Lead time in days", ["leadtime", "leadtimedays", "plifz"], mn=0),
    ]),
    ent("capacity_slot", "Capacity slot", "facility", ["work_center_id", "slot_date"], [
        f("work_center_id", T, "Work centre identifier", ["workcenter", "workcentre", "wc"], True),
        f("slot_date", DT, "Date", ["date", "day"], True),
        f("available_hrs", NUM, "Available hours", ["available", "capacity", "availablehours"], mn=0),
        f("committed_hrs", NUM, "Committed hours", ["committed", "load", "committedhours"], mn=0),
    ], desc="Available and committed hours per work centre and day (source: open decision 1)"),
]

# ---------------------------------------------------------------- 3.3 sell side
STAGES = ["New", "Review", "Engineering", "Production", "Finance", "Bid Approval", "Submitted", "No Bid", "Closed", "Won", "Lost"]
core += [
    ent("opportunity", "Opportunity", "sell", ["opportunity_id"], [
        opp_id(), f("customer_id", T, "Customer organisation", ["customer", "buyerorg", "agency"]),
        f("title", T, "Title", ["name", "subject"], True),
        f("source", T, "Where it came from", ["channel", "origin"], allowed=["shared queue", "matching", "portal", "manual", "email"]),
        facility(), f("stage", T, "Bid step", ["bidstep", "step", "phase"], True, STAGES),
        f("owner", T, "Bid owner", ["bidowner", "manager", "assignedto"]),
        f("due_at", DT, "Response due date and time", ["duedate", "responsedue", "closingdate", "due"], True),
        f("due_time_zone", T, "Time zone of the due time (IANA)", ["timezone", "tz"]),
        f("status", T, "on time / due soon / late / late start", ["rfqstatus"], allowed=["on time", "due soon", "late", "late start"]),
        f("match_score", NUM, "Capability match score, percent", ["matchscore", "match"], mn=0),
        f("match_met", NUM, "Capabilities met", ["met"], mn=0), f("match_possible", NUM, "Capabilities possible", ["possible"], mn=0),
        f("match_needed", NUM, "Capabilities needed", ["needed"], mn=0),
    ], module="sell", scope=OPP, desc="One per facility per RFQ (storyboard dashboard row)", freshness=("due_at", 365)),
    ent("tender", "Tender (RFQ)", "sell", ["issued_by", "rfq_number", "revision"], [
        f("tender_id", T, "Tender identifier", ["tenderid"], True), opp_id(),
        f("rfq_number", T, "RFQ / solicitation number", ["rfq", "rfqno", "solicitation", "solicitationnumber", "rfpnumber"], True),
        f("revision", T, "RFQ revision / amendment", ["rev", "amendment", "amendmentno"], True),
        f("issued_by", T, "Issuing organisation", ["issuer", "agency", "buyer"], True),
        f("buyer_contact_id", T, "Buyer contact", ["buyercontact", "contractingofficer"]),
        f("issue_date", DT, "Issue date", ["issued", "dateissued"]),
        f("response_due_at", DT, "Response due date and time", ["responsedue", "closingdate", "quotedue"]),
        f("delivery_requested", T, "Requested delivery: a date or 'N days ARO'", ["delivery", "requireddelivery"]),
        f("contract_type", T, "Contract type (FFP ...)", ["contracttype", "pricingtype"]),
        f("fob", T, "FOB point", ["fobpoint"]), f("inspection_point", T, "Inspection / acceptance point", ["acceptance", "inspection"]),
        f("destination", T, "Ship-to destination", ["shipto"]),
    ], module="sell", scope=OPP),
    ent("tender_line", "Tender line", "sell", ["tender_id", "line_number"], [
        f("tender_line_id", T, "Tender line identifier", [], True), f("tender_id", T, "Tender", ["tender", "rfq"], True), opp_id(),
        f("line_number", T, "Line / CLIN number", ["line", "lineno", "clin", "item"], True), part(), desc(), qty(True), uom(),
        f("delivery_schedule", T, "Delivery schedule, e.g. 180 days ARO", ["delivery", "deliverydays", "aro"]),
        f("drawing_number", T, "Drawing number", ["drawing", "dwg", "dwgno"]), f("drawing_revision", T, "Drawing revision", ["dwgrev", "drawingrev"]),
        f("source_control", T, "Source control / approved sources", ["approvedsource"]), f("end_item", T, "End item", ["enditem", "weaponsystem", "platform"]),
    ], module="sell", scope=OPP),
    ent("tender_document", "Tender document", "sell", ["tender_id", "sha256"], [
        f("tender_id", T, "Tender", ["tender", "rfq"], True), opp_id(), f("sha256", T, "Document hash", ["hash"], True),
        f("role", T, "RFQ, TDP drawing, QAP, spec, amendment", ["documentrole", "doctype"], allowed=["RFQ", "TDP drawing", "QAP", "spec", "amendment", "other"]),
        version(),
    ], module="sell", scope=OPP),
    ent("requirement", "Requirement", "sell", ["tender_id", "ref"], [
        f("requirement_id", T, "Requirement identifier", [], True), f("tender_id", T, "Tender", ["tender", "rfq"], True), opp_id(),
        f("ref", T, "Requirement reference (REQ-...)", ["reqid", "reference", "requirementno"], True), f("section", T, "Section", ["para", "paragraph"]),
        f("category", T, "Requirement category", ["reqcategory", "type"], allowed=[
            "materials", "dimensions", "processes", "standards", "GD&T", "specifications", "features", "inspection", "QA",
            "packaging", "marking", "certification", "delivery", "commercial", "other"]),
        f("requirement_text", T, "The requirement as written", ["text", "requirement", "shall"], True),
        f("mandatory", T, "shall / must", ["shall", "must"], allowed=YN),
        f("value", T, "Value", ["requiredvalue"]), f("unit", T, "Unit", ["uom"]),
        f("source_sha256", T, "Source document"), f("source_page", NUM, "Page", ["page"], mn=0),
        f("source_paragraph", T, "Paragraph / box on the page", ["paragraph"]),
        f("extraction_method", T, "rule / OCR / AI / manual", ["method"], allowed=["rule", "OCR", "AI", "manual"]),
        f("extraction_confidence", NUM, "Extraction confidence 0-100", ["confidence"], mn=0),
        f("reviewed_by", T, "Person who accepted the extraction", ["reviewer"]),
    ], module="sell", scope=OPP, desc="One row per 'shall'; drives the compliance matrix"),
    ent("requirement_disposition", "Requirement disposition", "sell", ["requirement_id", "bid_version_id"], [
        f("requirement_id", T, "Requirement", ["requirement"], True), bv_id(), opp_id(),
        f("disposition", T, "in-house / qualified subcontract / clarification / unavailable", ["status"], True,
          ["in-house", "qualified subcontract", "clarification", "unavailable"]),
        f("evidence", T, "Evidence (capability id, document)", ["proof"]), f("decided_by", T, "Decided by", ["by"]),
        f("reason", T, "Reason", ["why", "rationale"]),
    ], module="sell", scope=OPP),
    ent("bid", "Bid", "sell", ["bid_id"], [
        f("bid_id", T, "Bid identifier", ["bid"], True), opp_id(), facility(),
        f("current_version", NUM, "Current bid version number", ["currentrevision"], mn=1),
        f("decision", T, "bid / no-bid", ["bidnobid"], allowed=["bid", "no-bid"]),
        f("no_bid_reason", T, "No-bid reason", ["nobidreason"]), f("no_bid_by", T, "No-bid decided by"),
    ], module="sell", scope=OPP),
    ent("bid_version", "Bid version", "sell", ["bid_version_id"], [
        bv_id(), f("bid_id", T, "Bid", ["bid"], True), opp_id(), version(),
        f("kind", T, "draft / review / submitted / clarification response / BAFO", ["versiontype"],
          allowed=["draft", "review", "submitted", "clarification response", "BAFO"]),
        f("state", T, "Workflow state", ["status"]), f("frozen_at", DT, "Frozen (approved) at"),
        f("total_first_unit", NUM, "First unit price"), f("total_additional_unit", NUM, "Additional unit price"),
        f("total_price", NUM, "Total price", ["total", "totalprice", "extendedprice"]), f("total_hours", NUM, "Total hours"),
        f("total_material", NUM, "Total material cost"), f("delivery_commitment_date", DT, "Committed delivery date"),
        f("driving_constraint", T, "What drives the delivery date"),
    ], module="sell", scope=OPP, desc="Frozen when approved; any change after that is a new version"),
    ent("process_plan_line", "Process plan line", "sell", ["bid_version_id", "seq"], [
        bv_id(), opp_id(), f("seq", NUM, "Operation sequence", ["op", "opno", "operation", "sequence"], True),
        f("work_card_id", T, "Copied from work card", ["workcard"]), f("work_card_version", NUM, "Work card version"),
        f("work_card_op", NUM, "Work card operation"), rcc(), f("machine_id", T, "Machine identifier", ["machine"]),
        f("skill_code", T, "Skill code", ["skill"]), f("tool_code", T, "Tool code", ["tool"]), f("gate", T, "Gate / inspection point"),
        f("crew", NUM, "Operators on the operation", ["operators", "crewsize"], mn=0), f("setup_hrs", NUM, "Setup hours", ["setup"], mn=0),
        f("setup_basis", T, "per lot / per unit / once", allowed=["per lot", "per unit", "once"]),
        f("run_hrs_per_unit", NUM, "Run hours per unit", ["run", "runhours"], mn=0),
        f("labor_hrs", NUM, "Labour hours per unit (run x crew)", ["laborhours", "labourhours"], mn=0),
        f("machine_hrs", NUM, "Machine hours per unit", ["machinehours"], mn=0), desc(),
        f("internal_only", T, "Internal only (not shown to the customer)", allowed=YN),
    ], module="sell", scope=OPP),
    ent("material_line", "Material line", "sell", ["bid_version_id", "line_number"], [
        bv_id(), opp_id(), f("line_number", T, "Line / CLIN number", ["line", "lineno"], True), part(True), qty(True),
        f("ui", T, "Unit of issue", ["unitofissue"]), f("usage_factor_pct", NUM, "Usage factor, percent", ["uf", "usagefactor"], mn=0),
        f("unit_cost", NUM, "Cost per unit", ["unitcost", "cost"], mn=0),
        f("material_source", T, "stock / receipt / purchase / supplier quote", ["source"], allowed=["stock", "receipt", "purchase", "supplier quote"]),
        f("availability_date", DT, "Available on", ["available"]), f("substitute_proposed", T, "Proposed substitute part"),
        f("substitute_decision", T, "Customer decision on the substitute", allowed=["pending", "accepted", "rejected"]),
        f("substitute_decided_at", DT, "Customer decided at"),
    ], module="sell", scope=OPP),
    ent("cost_element", "Cost element", "sell", ["cost_element_id"], [
        f("cost_element_id", T, "Cost element identifier", [], True), bv_id(), opp_id(),
        f("category", T, "Cost category", ["costcategory"], True, [
            "raw material", "sub-component", "purchased part", "consumable", "direct labor", "indirect labor", "machining/forming",
            "heat treat/finish", "tooling & fixtures", "machine depreciation", "subcontract", "other"]),
        f("recurring", T, "recurring / non-recurring", allowed=["recurring", "non-recurring"]),
        f("basis", T, "hours x rate / qty x unit cost / quote", allowed=["hours x rate", "qty x unit cost", "quote"]),
        f("amount", NUM, "Amount", ["cost", "value"], True), currency(), f("rate_ref", T, "Rate version used"),
        f("lineage_ref", T, "Source of the cost (supplier bid line, material item, rate)", ["source"]),
    ], module="sell", scope=OPP, desc="Every cost traceable to its source"),
    ent("price_line", "Price line", "sell", ["bid_version_id", "tender_line_id", "quantity_break"], [
        bv_id(), opp_id(), f("tender_line_id", T, "Tender line", ["line"], True),
        f("quantity_break", NUM, "Quantity break", ["qtybreak", "breakqty"], mn=0),
        f("first_unit_price", NUM, "First unit price"), f("additional_unit_price", NUM, "Additional unit price"),
        f("total_price", NUM, "Total price", ["total", "totalprice", "extendedprice"]), f("margin_pct", NUM, "Margin, percent", ["margin"]),
    ], module="sell", scope=OPP),
    ent("approval", "Approval", "sell", ["approval_id"], [
        f("approval_id", T, "Approval identifier", [], True), bv_id(), opp_id(),
        f("gate", T, "bid-no-bid / review / pricing / final", ["approvalgate"], True, ["bid-no-bid", "review", "pricing", "final"]),
        f("approver", T, "Approver", ["approvedby"], True), f("decision", T, "approved / returned / rejected", [], True, ["approved", "returned", "rejected"]),
        f("comments", T, "Comments", ["comment", "notes"]), f("decided_at", DT, "Decided at", ["date"]),
        f("return_to_stage", T, "Stage the version goes back to", allowed=STAGES),
    ], module="sell", scope=OPP),
    ent("answer", "Answer", "sell", ["answer_id"], [
        f("answer_id", T, "Answer identifier", [], True), f("requirement_id", T, "Requirement", ["requirement"]), opp_id(),
        f("answer_text", T, "Answer text", ["response", "answer"], True), f("content_library_item_id", T, "Library item used"),
        version(), f("approved_by", T, "Approved by", ["approver"]),
    ], module="sell", scope=OPP),
    ent("content_library_item", "Content library item", "sell", ["content_library_item_id", "version"], [
        f("content_library_item_id", T, "Library item identifier", [], True), f("title", T, "Title", ["name", "subject"], True),
        f("body", T, "Text", ["content", "text"], True), version(), f("approved_by", T, "Approved by", ["approver"]), f("tags", T, "Tags"),
    ], module="sell"),
    ent("bid_template", "Bid template", "sell", ["bid_template_id"], [
        f("bid_template_id", T, "Template identifier", [], True), f("name", T, "Name", [], True), f("kind", T, "Kind"),
        f("sections", T, "Sections"), f("layout", T, "Layout"),
    ], module="sell"),
    ent("submission", "Submission", "sell", ["submission_id"], [
        f("submission_id", T, "Submission identifier", [], True), bv_id(), opp_id(),
        f("channel", T, "portal / email / manual", [], allowed=["portal", "email", "manual"]),
        f("submitted_by", T, "Submitted by"), f("submitted_at", DT, "Submitted at"),
        f("receipt_reference", T, "Receipt / portal reference", ["receipt", "reference"]),
        f("status", T, "pending / confirmed / failed", ["rfqstatus"], allowed=["pending", "confirmed", "failed"]),
        f("idempotency_key", T, "Idempotency key (one submission per version)"),
    ], module="sell", scope=OPP),
    ent("clarification", "Clarification", "sell", ["clarification_id"], [
        f("clarification_id", T, "Clarification identifier", [], True), f("tender_id", T, "Tender", ["tender", "rfq"]), opp_id(),
        f("direction", T, "asked / received", [], True, ["asked", "received"]), f("question", T, "Question", [], True),
        f("answer_text", T, "Answer text", ["response", "answer"]), f("affects", T, "Requirements affected"),
        f("asked_at", DT, "Asked / received at", ["date"]),
    ], module="sell", scope=OPP),
    ent("competitor", "Competitor", "sell", ["competitor_id"], [
        f("competitor_id", T, "Competitor identifier", [], True), f("name", T, "Name", [], True), f("notes", T, "Notes", ["remarks", "comments"]),
    ], module="sell"),
    ent("outcome", "Outcome", "sell", ["opportunity_id"], [
        opp_id(), f("result", T, "won / lost / no award / cancelled", ["outcome"], True, ["won", "lost", "no award", "cancelled"]),
        f("reason", T, "Reason", ["why", "rationale"]), f("winning_price", NUM, "Winning price, if known"),
        f("winner", T, "Winner, if known"), f("lessons", T, "Lessons learned", ["lessonslearned"]),
    ], module="sell", scope=OPP),
    ent("past_performance", "Past performance", "sell", ["past_performance_id"], [
        f("past_performance_id", T, "Identifier", [], True), f("customer_id", T, "Customer organisation", ["customer"]),
        f("contract_number", T, "Contract number", ["contract", "contractno"]), f("title", T, "Title", ["name", "subject"]),
        f("period_end", DT, "Period of performance end"), f("rating", T, "Rating"), f("notes", T, "Notes", ["remarks", "comments"]),
    ], module="sell"),
]

# ---------------------------------------------------------------- 3.4 buy side
SEALED_FIELDS = ["unit_price", "unit_price_original", "currency", "converted_price", "fx_rate_ref", "lead_time_days", "moq",
                 "validity_until", "incoterm", "incoterm_place", "uom_factor", "notes"]
core += [
    ent("sourcing_event", "Sourcing event", "buy", ["sourcing_event_id"], [
        evt_id(), f("kind", T, "RFQ / RFP / tender", ["eventtype", "type"], allowed=["RFQ", "RFP", "tender"]),
        f("title", T, "Title", ["name", "subject"], True), f("owner", T, "Event owner", ["buyer"]),
        f("opens_at", DT, "Opens for responses at"), f("opening_at", DT, "Sealed opening date and time", ["opening", "bidopening"], True),
        f("closes_at", DT, "Closes for responses at", ["closing", "deadline"]),
        f("state", T, "draft / published / closed / opened / evaluating / awarded", ["status"],
          allowed=["draft", "published", "closed", "opened", "evaluating", "awarded"]),
        bv_id(False), f("sealed", T, "Sealed bids (yes by default)", [], allowed=YN),
        f("two_person_opening", T, "Opening needs two people", [], allowed=YN),
        f("base_currency", T, "Base currency (ISO 4217)", ["basecurrency"]),
    ], module="buy", scope=EVT),
    ent("event_line", "Event line", "buy", ["sourcing_event_id", "event_line_id"], [
        evt_id(), f("event_line_id", T, "Event line identifier", ["line", "lineno", "item"], True),
        f("item", T, "Item or service", ["service", "itemdescription"], True), qty(), uom(),
        f("need_date", DT, "Needed by", ["needby", "requireddate"]), f("spec_reference", T, "Specification reference", ["spec"]),
        f("material_line_ref", T, "Linked material line of our bid"), f("process_plan_line_ref", T, "Linked subcontract operation of our bid"),
    ], module="buy", scope=EVT),
    ent("invited_supplier", "Invited supplier", "buy", ["sourcing_event_id", "organisation_id"], [
        evt_id(), f("organisation_id", T, "Supplier organisation", ["supplierid", "supplier", "vendor"], True),
        f("invited_at", DT, "Invited at"), f("acknowledged", T, "Acknowledged", allowed=YN), f("declined", T, "Declined", allowed=YN),
    ], module="buy", scope=EVT),
    ent("supplier_bid", "Supplier bid", "buy", ["supplier_bid_id", "version"], [
        f("supplier_bid_id", T, "Supplier bid identifier", ["quoteid", "quoteno", "bidid"], True), evt_id(),
        f("supplier", T, "Supplier name", ["vendor", "suppliername", "vendorname"], True), version(),
        f("received_at", DT, "Received at", ["received", "submitted"]), f("sha256", T, "Document hash", ["hash"]),
        f("mapping_profile", T, "Mapping profile used"),
        f("state", T, "received / withdrawn / superseded", ["status"], allowed=["received", "withdrawn", "superseded"]),
        f("late", T, "Received after the closing time", allowed=YN),
    ], module="buy", scope=EVT, desc="A supplier's response: who and when are visible; prices are in the sealed lines"),
    ent("supplier_bid_line", "Supplier bid line", "buy", ["supplier_bid_id", "event_line_id", "version"], [
        f("supplier_bid_id", T, "Supplier bid identifier", ["quoteid", "quoteno", "bidid"], True), evt_id(),
        f("event_line_id", T, "Event line identifier", ["line", "lineno", "item", "itemno"], True),
        f("supplier", T, "Supplier name", ["vendor", "suppliername", "vendorname"], True), version(), qty(), uom(),
        f("unit_price", NUM, "Unit price in the bid currency", ["price", "unitprice", "rate", "unitcost"], True, mn=0),
        f("unit_price_original", T, "Unit price as written by the supplier", ["originalprice"]), currency(),
        f("converted_price", NUM, "Unit price in the base currency", ["basecurrencyprice"], mn=0),
        f("fx_rate_ref", T, "FX rate used (source and date)"),
        f("lead_time_days", NUM, "Lead time in days", ["leadtime", "leadtimedays", "delivery", "deliverydays"], mn=0),
        f("moq", NUM, "Minimum order quantity", ["minorder", "minimumorder", "minqty"], mn=0),
        f("validity_until", DT, "Quote valid until", ["validuntil", "validity", "expiry", "quotevalidity"]),
        f("incoterm", T, "Incoterm", ["incoterms", "terms", "deliveryterms"]), f("incoterm_place", T, "Incoterm named place"),
        f("uom_normalised", T, "Normalised unit"), f("uom_factor", NUM, "Factor to the normalised unit"),
        f("notes", T, "Notes", ["remarks", "comments"]),
    ], module="buy", scope=EVT, sealed={"by": "sourcing_event_id", "fields": SEALED_FIELDS},
        desc="Price, lead time and terms are sealed until the event's opening"),
    ent("evaluation_criterion", "Evaluation criterion", "buy", ["sourcing_event_id", "criterion_id"], [
        evt_id(), f("criterion_id", T, "Criterion identifier", [], True), f("name", T, "Name", [], True),
        f("weight", NUM, "Weight", ["weighting"], mn=0), f("scale", T, "Scale"), f("mandatory", T, "shall / must", ["shall", "must"], allowed=YN),
    ], module="buy", scope=EVT),
    ent("score", "Score", "buy", ["sourcing_event_id", "criterion_id", "supplier_bid_id", "evaluator"], [
        evt_id(), f("criterion_id", T, "Criterion identifier", [], True),
        f("supplier_bid_id", T, "Supplier bid identifier", ["quoteid", "bidid"], True), f("evaluator", T, "Evaluator", [], True),
        f("score_value", NUM, "Score", ["score", "points"], True), f("rationale", T, "Rationale"),
    ], module="buy", scope=EVT),
    ent("coi_declaration", "Conflict-of-interest declaration", "buy", ["sourcing_event_id", "evaluator"], [
        evt_id(), f("evaluator", T, "Evaluator", [], True), f("declared_at", DT, "Declared at", [], True),
        f("conflicts", T, "none / described conflict", [], True), f("accepted_by", T, "Accepted by"),
    ], module="buy", scope=EVT),
    ent("award", "Award", "buy", ["award_id"], [
        f("award_id", T, "Award identifier", [], True), evt_id(), f("event_line_id", T, "Event line identifier", ["line"]),
        f("supplier_bid_line_ref", T, "Awarded supplier bid line"), qty(), f("approved_by", T, "Approved by", ["approver"]),
        f("awarded_at", DT, "Awarded at"), f("rationale", T, "Rationale"),
    ], module="buy", scope=EVT),
]

core_pack = {
    "id": "pioneer_core", "name": "Pioneer core",
    "description": "The Pioneer data model (DESIGN.md section 3): shared, facility capability and capacity, "
                   "sell side and buy side. Always enabled.",
    "always_on": True,
    "entities": core,
    "ai": {"external_allowed": ["Public", "Internal"]},
}

# ---------------------------------------------------------------- defense
defense = {
    "id": "defense", "name": "Defense and government",
    "description": "Government and defense bidding: NSN / NIIN / CAGE, FAR / DFARS clauses, ITAR and export control, "
                   "government retention rules.",
    "requires": ["pioneer_core"],
    "entities": [],
    "extends": [
        {"name": "organisation", "fields": [
            {"name": "cage_code", "type": "text", "description": "CAGE code", "synonyms": ["cage", "cagecode"]},
            {"name": "uei", "type": "text", "description": "Unique Entity ID (SAM.gov) / DUNS", "synonyms": ["duns", "dunsuei", "samuei"]}]},
        {"name": "tender", "fields": [
            {"name": "solicitation_form", "type": "text", "description": "Solicitation form (e.g. SF 18, SF 1449, DD 1155)", "synonyms": ["form"]},
            {"name": "set_aside", "type": "text", "description": "Set-aside", "synonyms": ["setaside"]},
            {"name": "dpas_rating", "type": "text", "description": "DPAS priority rating (DO / DX)", "synonyms": ["dpas", "priorityrating"]},
            {"name": "far_clauses", "type": "text", "description": "FAR clauses incorporated", "synonyms": ["far"]},
            {"name": "dfars_clauses", "type": "text", "description": "DFARS clauses incorporated", "synonyms": ["dfars"]},
            {"name": "export_controlled", "type": "text", "description": "Technical data is ITAR / export-controlled", "allowed": ["yes", "no"],
             "synonyms": ["itar", "exportcontrol"]}]},
        {"name": "tender_line", "fields": [
            {"name": "nsn", "type": "text", "description": "National Stock Number", "synonyms": ["nsn", "stocknumber"]},
            {"name": "niin", "type": "text", "description": "National Item Identification Number", "synonyms": ["niin"]},
            {"name": "fsc", "type": "text", "description": "Federal Supply Class", "synonyms": ["fsc"]},
            {"name": "cage_code", "type": "text", "description": "CAGE code", "synonyms": ["cage", "cagecode"]}]},
        {"name": "material_item", "fields": [
            {"name": "nsn", "type": "text", "description": "National Stock Number", "synonyms": ["nsn", "stocknumber"]},
            {"name": "niin", "type": "text", "description": "National Item Identification Number", "synonyms": ["niin"]}]},
        {"name": "material_line", "fields": [
            {"name": "nsn", "type": "text", "description": "National Stock Number", "synonyms": ["nsn", "stocknumber"]}]},
        {"name": "requirement", "fields": [
            {"name": "clause_ref", "type": "text", "description": "FAR / DFARS / MIL-STD reference", "synonyms": ["clause", "far", "dfars"]}]},
    ],
    "labels": {
        "entities": {"tender": "Solicitation (RFQ)", "tender_line": "CLIN / line item", "opportunity": "Solicitation",
                     "organisation": "Organisation / agency"},
        "fields": {"tender.rfq_number": "Solicitation number", "tender.revision": "Amendment",
                   "tender_line.line_number": "CLIN", "tender.fob": "FOB", "material_item.ui": "Unit of issue (UI)"},
    },
    "retention": [
        {"id": "far_4_703", "name": "FAR 4.703: 3 years after final payment", "years_after": 3, "from": "final payment"}],
    "governance": {
        "domains": {"sell": {"owner": "Contracts Manager", "steward": "Bid Data Steward", "sensitivity": "CUI"},
                    "buy": {"owner": "Procurement Manager", "steward": "Sourcing Data Steward", "sensitivity": "Commercially confidential"}},
        "products": {"sell_pipeline": {"name": "Solicitations & Requirements",
                                       "description": "Solicitations, CLINs, technical data packages and requirements."}},
    },
    "ai": {"external_allowed": ["Public", "Internal"]},
}

# ---------------------------------------------------------------- commercial
commercial = {
    "id": "commercial", "name": "Commercial",
    "description": "Commercial RFQs and RFPs: commercial names for the same model, VAT numbers, evaluation basis.",
    "requires": ["pioneer_core"],
    "entities": [],
    "extends": [
        {"name": "organisation", "fields": [
            {"name": "vat_number", "type": "text", "description": "VAT / sales-tax number", "synonyms": ["vat", "vatno", "taxnumber"]}]},
        {"name": "tender", "fields": [
            {"name": "evaluation_basis", "type": "text", "description": "How the customer will evaluate (lowest price, best value ...)",
             "synonyms": ["evaluation", "awardcriteria"]},
            {"name": "payment_terms", "type": "text", "description": "Payment terms", "synonyms": ["terms", "paymentterms"]}]},
    ],
    "labels": {
        "entities": {"tender": "RFP / RFQ", "tender_line": "Line item", "opportunity": "Opportunity", "sourcing_event": "Sourcing event",
                     "requirement": "Requirement"},
        "fields": {"tender.rfq_number": "RFP / RFQ reference", "tender.revision": "Revision", "tender_line.line_number": "Line"},
    },
    "governance": {
        "domains": {"sell": {"owner": "Sales Director", "steward": "Proposal Data Steward", "sensitivity": "Commercially confidential"}},
        "products": {"sell_pipeline": {"name": "RFPs & Requirements", "description": "RFPs, RFQs, line items and requirements."}},
    },
}

# extension fields must keep one type per name too
for p in (defense, commercial):
    for x in p["extends"]:
        for fd in x["fields"]:
            if TYPES.setdefault(fd["name"], fd["type"]) != fd["type"]:
                raise SystemExit(f"type clash on {fd['name']}")

for name, p in (("pioneer_core", core_pack), ("defense", defense), ("commercial", commercial)):
    (OUT / f"{name}.json").write_text(json.dumps(p, indent=1, ensure_ascii=False) + "\n")
print(len(core), "core entities")
