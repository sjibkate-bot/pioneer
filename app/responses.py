"""RFQ Response and Quotation, with approval (Phase 2: build the bid package; Phase 3: submit it).

Once an RFQ is set to BID and its price is set (workflow stage "Bid Approval" or later, not No Bid),
a Response and a Quotation are generated from a configurable template:

  template   Setup & Configuration -> Response templates: name, table of contents on/off, the cover
             (company logo, address, contact person, from the company profile, overridable), the
             sections in order (free text with {{placeholders}}, or data sections: line items,
             compliance matrix, delivery, pricing, point of contact), quotation terms and the email.
  generate   a *snapshot* of the RFQ, the customer, the buyer, the line items, the requirements with
             their dispositions, the delivery commitment, the price lines and the company profile.
             A new generation is a new revision; earlier unsent revisions are superseded.
             The person generating must see every record of the RFQ it draws on (so nothing CUI is
             silently left out); the response is marked with the highest classification it contains,
             and never lower than Commercially confidential (it carries prices).
  approve    draft -> awaiting approval -> approved (or returned with a reason). The approver is not
             the person who prepared or submitted it; with sign-in on, they must be in the approver
             group of the "Bid Approval" stage when one is configured. Changing the bid means
             generating a new revision, which needs a new approval.
  preview    HTML in the browser; download as PDF (with the table of contents) or HTML. Anything not
             approved carries a DRAFT watermark.
  send       only once approved: emailed (SMTP_* settings) with both PDFs to the buyer, or recorded
             as submitted another way (portal, hand delivery) with its receipt reference. Each send
             is a submission record (idempotent by key; a failed send can be retried). The PDFs sent
             are kept in the object store with their classification, so what went out is provable.
             CUI / ITAR responses are not emailed unless RESPONSE_EMAIL_ALLOW_CUI=true says the mail
             relay is approved for it.

Everything is in the hash-chained audit log and in the RFQ's workflow history.
"""
import base64
import html
import io
import os
import re
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Optional

from . import access, audit, storage
from .db import get_db
from .models import now

STATUSES = ["draft", "awaiting approval", "approved", "returned", "sent", "superseded"]
READY_STAGES = ("Bid Approval", "Submitted")
KINDS = {
    "text": "Free text (with placeholders)",
    "line_items": "Line items requested",
    "requirements": "Compliance matrix (requirements and how each is met)",
    "delivery": "Delivery schedule and commitment",
    "pricing": "Pricing summary",
    "contact": "Point of contact",
}
PLACEHOLDERS = {
    "company_name": "Your company name", "company_address": "Your address", "contact_name": "Your contact person",
    "contact_title": "Their title", "contact_email": "Their email", "contact_phone": "Their phone", "cage_code": "CAGE code",
    "uei": "UEI / DUNS", "website": "Website", "customer_name": "The customer", "buyer_name": "The buyer at the customer",
    "rfq_number": "The customer's RFQ number", "rfq_title": "The RFQ title", "opportunity_id": "Pioneer's RFQ id",
    "due_date": "Response due date", "today": "Today's date", "delivery_date": "Committed delivery date",
    "delivery_constraint": "What drives the delivery date", "total_price": "Total price", "currency": "Currency",
    "quotation_number": "Quotation number", "valid_until": "Quotation valid until", "payment_terms": "Payment terms",
    "delivery_terms": "Delivery terms (FOB / Incoterms)", "line_count": "Number of line items",
}
DRAFT_MARK = "DRAFT - NOT APPROVED"

DEFAULT_TEMPLATE = {
    "name": "Standard RFQ response",
    "description": "Cover letter, scope, compliance matrix, approach, delivery, pricing, quality, terms and contact.",
    "include_toc": True,
    "cover": {"show_logo": True, "show_address": True, "show_contact": True,
              "contact_override": {"name": "", "title": "", "email": "", "phone": ""}},
    "sections": [
        {"key": "letter", "title": "Cover letter", "kind": "text", "enabled": True, "body":
            "Dear {{buyer_name}},\n\n{{company_name}} is pleased to submit this response to {{rfq_number}}, {{rfq_title}}.\n\n"
            "We have reviewed the request, its line items and technical requirements, and confirm that we can supply them as "
            "described in this response, with delivery by {{delivery_date}}. Our quotation {{quotation_number}} is enclosed and "
            "is valid until {{valid_until}}.\n\nPlease contact {{contact_name}} ({{contact_email}}, {{contact_phone}}) with any questions."
            "\n\nYours sincerely,\n\n{{contact_name}}\n{{contact_title}}, {{company_name}}"},
        {"key": "summary", "title": "Executive summary", "kind": "text", "enabled": True, "body":
            "{{company_name}} offers to manufacture and deliver the {{line_count}} line item(s) of {{rfq_number}} for a total of "
            "{{total_price}} {{currency}}, delivered by {{delivery_date}}.\n\n- Every mandatory requirement is addressed in the compliance matrix.\n"
            "- Delivery is driven by: {{delivery_constraint}}.\n- Manufactured under our quality management system."},
        {"key": "scope", "title": "Scope and line items", "kind": "line_items", "enabled": True, "body": ""},
        {"key": "compliance", "title": "Compliance matrix", "kind": "requirements", "enabled": True, "body": ""},
        {"key": "approach", "title": "Technical and manufacturing approach", "kind": "text", "enabled": True, "body":
            "Each part is produced to the drawing and revision listed in the scope, using the process plan approved by our engineering "
            "team. Inspection is performed at each critical operation and at final inspection, with records retained for the life of the contract."},
        {"key": "delivery", "title": "Delivery schedule", "kind": "delivery", "enabled": True, "body": ""},
        {"key": "pricing", "title": "Pricing summary", "kind": "pricing", "enabled": True, "body":
            "Prices are in {{currency}} and valid until {{valid_until}}. Payment terms: {{payment_terms}}. Delivery terms: {{delivery_terms}}."},
        {"key": "quality", "title": "Quality and certifications", "kind": "text", "enabled": True, "body":
            "{{company_name}} maintains a documented quality management system. Certificates of conformance accompany every shipment."},
        {"key": "terms", "title": "Terms and conditions", "kind": "text", "enabled": True, "body":
            "This response is subject to the terms of the RFQ. Any exception is stated in the compliance matrix."},
        {"key": "contact", "title": "Point of contact", "kind": "contact", "enabled": True, "body": ""},
    ],
    "quotation": {"validity_days": 30, "payment_terms": "Net 30", "delivery_terms": "FOB Origin",
                  "notes": "Prices exclude taxes unless stated. Quantities other than those quoted are subject to re-quotation."},
    "email": {"subject": "{{company_name}} response to {{rfq_number}}",
              "body": "Dear {{buyer_name}},\n\nPlease find attached our response to {{rfq_number}} ({{rfq_title}}) and quotation "
                      "{{quotation_number}}.\n\nKind regards,\n{{contact_name}}\n{{company_name}}"},
}


def _utc(d):
    if not isinstance(d, datetime):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _fmt_date(d) -> str:
    d = _utc(d)
    return f"{d:%d %b %Y}" if d else "to be confirmed"


def _money(v) -> str:
    return "—" if v is None else f"{float(v):,.2f}"


# ================================================================ templates

def _clean_template(t: dict) -> dict:
    """A clean, complete template, or ValueError listing every problem."""
    errs = []
    name = str(t.get("name") or "").strip()[:120]
    if not name:
        errs.append("Give the template a name")
    cover_in = t.get("cover") or {}
    co = cover_in.get("contact_override") or {}
    cover = {"show_logo": bool(cover_in.get("show_logo", True)), "show_address": bool(cover_in.get("show_address", True)),
             "show_contact": bool(cover_in.get("show_contact", True)),
             "contact_override": {k: str(co.get(k) or "").strip()[:200] for k in ("name", "title", "email", "phone")}}
    if cover["contact_override"]["email"] and "@" not in cover["contact_override"]["email"]:
        errs.append("The contact email doesn't look like an email address")
    sections, keys = [], set()
    for i, s in enumerate(t.get("sections") or []):
        title = str(s.get("title") or "").strip()[:160]
        kind = s.get("kind") or "text"
        if not title:
            errs.append(f"Section {i + 1}: give it a title")
        if kind not in KINDS:
            errs.append(f"{title or f'Section {i + 1}'}: unknown kind {kind!r}")
        key = re.sub(r"[^a-z0-9_]+", "_", str(s.get("key") or title).lower()).strip("_")[:40] or f"s{i + 1}"
        while key in keys:
            key += "_"
        keys.add(key)
        body = str(s.get("body") or "")[:20000]
        bad = sorted({m for m in re.findall(r"\{\{\s*([a-z_]+)\s*\}\}", body) if m not in PLACEHOLDERS})
        if bad:
            errs.append(f"{title or f'Section {i + 1}'}: unknown placeholder(s) " + ", ".join("{{" + b + "}}" for b in bad))
        sections.append({"key": key, "title": title, "kind": kind, "enabled": bool(s.get("enabled", True)), "body": body})
    if not any(s["enabled"] for s in sections):
        errs.append("Switch on at least one section")
    q = t.get("quotation") or {}
    try:
        days = int(q.get("validity_days", 30))
        if not 1 <= days <= 365:
            raise ValueError
    except (TypeError, ValueError):
        errs.append("Quotation validity: a number of days from 1 to 365")
        days = 30
    quotation = {"validity_days": days, **{k: str(q.get(k) or "").strip()[:2000] for k in ("payment_terms", "delivery_terms", "notes")}}
    em = t.get("email") or {}
    email = {"subject": str(em.get("subject") or "").strip()[:300], "body": str(em.get("body") or "")[:20000]}
    for label, txt in (("Email subject", email["subject"]), ("Email message", email["body"]), ("Quotation notes", quotation["notes"])):
        bad = sorted({m for m in re.findall(r"\{\{\s*([a-z_]+)\s*\}\}", txt) if m not in PLACEHOLDERS})
        if bad:
            errs.append(f"{label}: unknown placeholder(s) " + ", ".join("{{" + b + "}}" for b in bad))
    if errs:
        raise ValueError("; ".join(errs))
    return {"name": name, "description": str(t.get("description") or "").strip()[:500], "include_toc": bool(t.get("include_toc", True)),
            "cover": cover, "sections": sections, "quotation": quotation, "email": email}


def _ensure_default() -> None:
    db = get_db()
    if not db.response_templates.find_one({}):
        db.response_templates.insert_one({"_id": "TPL-001", **_clean_template(DEFAULT_TEMPLATE), "is_default": True, "archived": False,
                                          "version": 1, "updated_by": "built-in", "updated_at": now()})


def _tview(d: dict) -> dict:
    return {**{k: v for k, v in d.items() if k != "_id"}, "template_id": d["_id"]}


def templates(include_archived: bool = False) -> dict:
    _ensure_default()
    q = {} if include_archived else {"archived": {"$ne": True}}
    rows = sorted(get_db().response_templates.find(q), key=lambda d: (not d.get("is_default"), d.get("name") or ""))
    return {"templates": [_tview(d) for d in rows], "kinds": KINDS, "placeholders": PLACEHOLDERS}


def template(template_id: str) -> dict:
    _ensure_default()
    d = get_db().response_templates.find_one({"_id": template_id})
    if not d:
        raise KeyError(template_id)
    return _tview(d)


def _need_config(user: str) -> str:
    if not (user or "").strip():
        raise ValueError("Say who is changing the template")
    if "configuration" not in access.principal().modules:
        raise PermissionError("Templates are changed by someone with the configuration module")
    return user.strip()


def save_template(template_id: Optional[str], body: dict, user: str) -> dict:
    """Create (template_id None) or update a template. Each save bumps its version; audited with what changed."""
    user = _need_config(user)
    _ensure_default()
    db = get_db()
    clean = _clean_template(body)
    if template_id:
        old = db.response_templates.find_one({"_id": template_id})
        if not old:
            raise KeyError(template_id)
        changed = sorted(k for k in clean if old.get(k) != clean[k])
        version = int(old.get("version") or 1) + 1
        db.response_templates.update_one({"_id": template_id}, {"$set": {**clean, "version": version, "updated_by": user, "updated_at": now()}})
    else:
        n = db.response_templates.count_documents({}) + 1
        template_id = f"TPL-{n:03d}"
        while db.response_templates.find_one({"_id": template_id}):
            n += 1
            template_id = f"TPL-{n:03d}"
        changed, version = ["created"], 1
        db.response_templates.insert_one({"_id": template_id, **clean, "is_default": False, "archived": False, "version": 1,
                                          "updated_by": user, "updated_at": now()})
    audit.record("response_template", user, {"template_id": template_id, "version": version, "changed": changed})
    if body.get("is_default"):
        set_default(template_id, user)
    return template(template_id)


def set_default(template_id: str, user: str) -> dict:
    user = _need_config(user)
    db = get_db()
    if not db.response_templates.find_one({"_id": template_id, "archived": {"$ne": True}}):
        raise KeyError(template_id)
    db.response_templates.update_many({}, {"$set": {"is_default": False}})
    db.response_templates.update_one({"_id": template_id}, {"$set": {"is_default": True}})
    audit.record("response_template_default", user, {"template_id": template_id})
    return template(template_id)


def archive_template(template_id: str, user: str) -> dict:
    """Templates are never deleted (responses name the template they came from); archived ones are hidden."""
    user = _need_config(user)
    db = get_db()
    d = db.response_templates.find_one({"_id": template_id})
    if not d:
        raise KeyError(template_id)
    if d.get("is_default"):
        raise ValueError("Choose another default template before archiving this one")
    db.response_templates.update_one({"_id": template_id}, {"$set": {"archived": True, "updated_by": user, "updated_at": now()}})
    audit.record("response_template_archived", user, {"template_id": template_id})
    return templates()


# ================================================================ the snapshot

def _all(entity: str, opp_id: str) -> list[dict]:
    return list(get_db().records.find({"record_type": entity, "opportunity_id": opp_id, "layer": {"$nin": ["history", "duplicate"]}}))


def _latest(rows: list[dict]) -> Optional[dict]:
    return max(rows, key=lambda r: _utc(r.get("ingested_at")) or datetime.min.replace(tzinfo=timezone.utc)) if rows else None


def _clean_rec(r: Optional[dict], fields) -> dict:
    return {k: (r or {}).get(k) for k in fields}


def _company(tpl: dict) -> dict:
    from . import branding
    p = branding.profile()
    co = (tpl.get("cover") or {}).get("contact_override") or {}
    return {"company_name": p["company_name"] or "Your company (set it in Setup & Configuration → Company & branding)",
            "address": p["address"], "website": p["website"], "cage_code": p["cage_code"], "uei": p["uei"],
            "contact_name": co.get("name") or p["contact_name"], "contact_title": co.get("title") or p["contact_title"],
            "contact_email": co.get("email") or p["contact_email"], "contact_phone": co.get("phone") or p["contact_phone"],
            "logo_sha256": p["logo_sha256"], "accent": p["theme"]["accent"]}


def _snapshot(opp_id: str, tpl: dict, p: access.Principal) -> dict:
    from . import workflow
    opp = workflow._opportunity(opp_id, p)
    used = {}
    for entity in ("tender", "tender_line", "requirement", "requirement_disposition", "bid_version", "price_line"):
        everything = _all(entity, opp_id)
        seen = workflow._records(entity, opp_id, p)
        if len(seen) < len(everything) or any(access.is_sealed(r) for r in seen):
            raise PermissionError(f"Some of this RFQ's {entity.replace('_', ' ')} records are above your clearance or outside your team: "
                                  "the response must be generated by someone who can see all of them, so nothing is left out")
        used[entity] = seen
    tender = _latest(used["tender"])
    db = get_db()
    cust = _latest(access.visible(db.records.find({"record_type": "organisation", "organisation_id": opp.get("customer_id"),
                                                   "layer": {"$nin": ["history", "duplicate"]}}), p)) if opp.get("customer_id") else None
    buyer = _latest(access.visible(db.records.find({"record_type": "contact", "contact_id": (tender or {}).get("buyer_contact_id"),
                                                    "layer": {"$nin": ["history", "duplicate"]}}), p)) if (tender or {}).get("buyer_contact_id") else None
    bv = _latest([b for b in used["bid_version"]])
    delivery = _latest([b for b in used["bid_version"] if b.get("delivery_commitment_date")])
    # the latest price per line and quantity break
    prices: dict = {}
    for r in sorted(used["price_line"], key=lambda x: _utc(x.get("ingested_at")) or now()):
        prices[(r.get("tender_line_id"), r.get("quantity_break"))] = r
    if not prices:
        raise ValueError("There is no price yet: Finance sets it before a response can be made")
    lines = sorted(used["tender_line"], key=lambda l: (str(l.get("line_number") or ""), str(l.get("tender_line_id") or "")))
    cls_all = [opp.get("classification"), "Commercially confidential"] + [r.get("classification") for rows in used.values() for r in rows]
    if cust:
        cls_all.append(cust.get("classification"))
    if buyer:
        cls_all.append(buyer.get("classification"))
    reqs = workflow.requirements_view(opp_id, p)
    return {
        "classification": access.highest(*[c for c in cls_all if c]),
        "opportunity": {"opportunity_id": opp_id, "title": opp.get("title"), "due_at": _utc(opp.get("due_at")),
                        "due_time_zone": opp.get("due_time_zone"), "facility_id": opp.get("facility_id")},
        "tender": _clean_rec(tender, ("tender_id", "rfq_number", "revision", "issue_date", "contract_type", "fob", "inspection_point", "destination")),
        "customer": {"name": (cust or {}).get("name") or opp.get("customer_id") or "the customer", "organisation_id": opp.get("customer_id")},
        "buyer": {"name": (buyer or {}).get("name") or "Sir or Madam", "email": (buyer or {}).get("email"), "role": (buyer or {}).get("role"),
                  "phone": (buyer or {}).get("phone")},
        "lines": [_clean_rec(l, ("tender_line_id", "line_number", "part_number", "description", "quantity", "uom", "delivery_schedule",
                                 "drawing_number", "drawing_revision")) for l in lines],
        "requirements": [{k: r.get(k) for k in ("ref", "category", "text", "mandatory", "disposition", "reason", "evidence")} for r in reqs],
        "bid_version": _clean_rec(bv, ("bid_version_id", "version")),
        "delivery": {"date": _utc((delivery or {}).get("delivery_commitment_date")), "constraint": (delivery or {}).get("driving_constraint")},
        "prices": [_clean_rec(r, ("tender_line_id", "quantity_break", "first_unit_price", "additional_unit_price", "total_price")) for r in prices.values()],
        "currency": "USD",
        "company": _company(tpl),
    }


# ================================================================ generate, approve, send

def _need_sell(user: str) -> str:
    if not (user or "").strip():
        raise ValueError("Say who is acting (your name or role)")
    if "sell" not in access.principal().modules:
        raise PermissionError("Your account has no access to the sell side")
    return user.strip()


def _wf_event(opp_id: str, action: str, user: str, **detail) -> None:
    from . import workflow
    p = access.principal()
    opp = workflow._opportunity(opp_id, p)
    workflow._logged(opp, user, action, **detail)


def _rview(d: dict, full: bool = False) -> dict:
    out = {k: v for k, v in d.items() if k not in ("_id", "snapshot", "template")}
    out["response_id"] = d["_id"]
    s = d.get("snapshot") or {}
    out["total_price"] = sum(float(x.get("total_price") or 0) for x in s.get("prices") or [])
    out["buyer_email"] = (s.get("buyer") or {}).get("email")
    if full:
        out["snapshot"] = s
        out["template"] = d.get("template")
    return out


def _get(response_id: str, p: Optional[access.Principal] = None) -> dict:
    """The response, if the caller may read its RFQ and is cleared for its classification."""
    from . import workflow
    p = p or access.principal()
    d = get_db().responses.find_one({"_id": response_id})
    if not d:
        raise KeyError(response_id)
    workflow._opportunity(d["opportunity_id"], p)          # KeyError if not readable
    if not p.sees(d.get("classification")):
        raise KeyError(response_id)
    return d


def for_opportunity(opp_id: str) -> dict:
    """The responses of one RFQ (newest first), whether one can be made now, and the templates to choose from."""
    from . import workflow
    p = access.principal()
    opp = workflow._opportunity(opp_id, p)
    st = workflow._state(opp)
    ready, why = True, ""
    if st.get("no_bid"):
        ready, why = False, "This RFQ was closed as No Bid"
    elif st["stage"] not in READY_STAGES:
        ready, why = False, f"A response is made once the bid is set to BID and priced: at {workflow.label('Bid Approval')} (now at {workflow.label(st['stage'])})"
    rows = [d for d in get_db().responses.find({"opportunity_id": opp_id}) if p.sees(d.get("classification"))]
    rows.sort(key=lambda d: d.get("revision") or 0, reverse=True)
    return {"opportunity_id": opp_id, "ready": ready, "why_not": why, "responses": [_rview(d) for d in rows],
            "templates": [{"template_id": t["template_id"], "name": t["name"], "is_default": t.get("is_default")} for t in templates()["templates"]],
            "email_configured": bool(os.getenv("SMTP_HOST")), "approver_group": workflow.settings()["approver_groups"].get("Bid Approval") or None}


def get_response(response_id: str) -> dict:
    return _rview(_get(response_id), full=True)


def generate(opp_id: str, template_id: Optional[str], user: str) -> dict:
    user = _need_sell(user)
    p = access.principal()
    info = for_opportunity(opp_id)
    if not info["ready"]:
        raise ValueError(info["why_not"])
    _ensure_default()
    db = get_db()
    tpl_doc = db.response_templates.find_one({"_id": template_id, "archived": {"$ne": True}}) if template_id else \
        db.response_templates.find_one({"is_default": True, "archived": {"$ne": True}})
    if not tpl_doc:
        raise ValueError("Choose a template")
    tpl = {k: v for k, v in tpl_doc.items() if k != "_id"}
    snap = _snapshot(opp_id, tpl, p)
    prev = list(db.responses.find({"opportunity_id": opp_id}))
    rev = max([d.get("revision") or 0 for d in prev] or [0]) + 1
    for d in prev:
        if d.get("status") in ("draft", "awaiting approval", "approved", "returned"):
            db.responses.update_one({"_id": d["_id"]}, {"$set": {"status": "superseded", "superseded_by_revision": rev}})
    rid = f"RESP-{opp_id}-R{rev}"
    at = now()
    valid = at + timedelta(days=int(tpl["quotation"]["validity_days"]))
    doc = {"_id": rid, "opportunity_id": opp_id, "revision": rev, "quotation_number": f"Q-{opp_id}-{rev:02d}",
           "template_id": tpl_doc["_id"], "template_name": tpl["name"], "template_version": tpl.get("version"), "template": tpl,
           "snapshot": snap, "classification": snap["classification"], "status": "draft", "valid_until": valid,
           "created_by": user, "created_account": p.username, "created_at": at, "approvals": [], "sends": []}
    db.responses.insert_one(doc)
    audit.record("response_generated", user, {"response_id": rid, "opportunity_id": opp_id, "template_id": tpl_doc["_id"],
                                              "classification": snap["classification"], "bid_version_id": snap["bid_version"].get("bid_version_id")})
    _wf_event(opp_id, "response_generated", user, response_id=rid, template=tpl["name"])
    return get_response(rid)


def submit(response_id: str, user: str, comment: str = "") -> dict:
    user = _need_sell(user)
    d = _get(response_id)
    if d["status"] not in ("draft", "returned"):
        raise ValueError(f"It is {d['status']}: only a draft or a returned response goes for approval")
    get_db().responses.update_one({"_id": response_id}, {"$set": {"status": "awaiting approval", "submitted_by": user, "submitted_account": access.principal().username,
                                                                  "submitted_at": now(), "submit_comment": comment}})
    audit.record("response_submitted", user, {"response_id": response_id})
    _wf_event(d["opportunity_id"], "response_submitted", user, response_id=response_id, comment=comment)
    return get_response(response_id)


def _may_approve_response() -> bool:
    from . import auth, workflow
    grp = workflow.settings()["approver_groups"].get("Bid Approval")
    if not grp or not auth.enabled():
        return True
    u = auth.CURRENT_USER.get()
    return bool(u and grp in (u.get("groups") or []))


def approve(response_id: str, user: str, comment: str = "") -> dict:
    from . import auth
    user = _need_sell(user)
    d = _get(response_id)
    if d["status"] != "awaiting approval":
        raise ValueError(f"It is {d['status']}: submit it for approval first")
    names = {(d.get("created_by") or "").lower(), (d.get("submitted_by") or "").lower()}
    if user.lower() in names:
        raise ValueError("The person who prepared or submitted the response can't approve it")
    if auth.enabled() and access.principal().username in {d.get("created_account"), d.get("submitted_account")}:
        raise ValueError("The account that prepared or submitted the response can't approve it")
    if not _may_approve_response():
        from . import workflow
        raise PermissionError(f"Responses are approved by the {workflow.settings()['approver_groups']['Bid Approval']} group")
    a = {"by": user, "account": access.principal().username, "at": now(), "decision": "approved", "comment": comment}
    get_db().responses.update_one({"_id": response_id}, {"$set": {"status": "approved", "approved_by": user, "approved_at": a["at"]},
                                                         "$push": {"approvals": a}})
    audit.record("response_approved", user, {"response_id": response_id, "comment": comment})
    _wf_event(d["opportunity_id"], "response_approved", user, response_id=response_id, comment=comment)
    return get_response(response_id)


def return_response(response_id: str, user: str, reason: str) -> dict:
    user = _need_sell(user)
    if not (reason or "").strip():
        raise ValueError("Say what needs to change")
    d = _get(response_id)
    if d["status"] not in ("awaiting approval", "approved"):
        raise ValueError(f"It is {d['status']}: only a response awaiting approval or approved (not yet sent) can be returned")
    if not _may_approve_response():
        raise PermissionError("Only an approver can return a response")
    a = {"by": user, "account": access.principal().username, "at": now(), "decision": "returned", "comment": reason.strip()}
    get_db().responses.update_one({"_id": response_id}, {"$set": {"status": "returned"}, "$push": {"approvals": a}})
    audit.record("response_returned", user, {"response_id": response_id, "reason": reason.strip()})
    _wf_event(d["opportunity_id"], "response_returned", user, response_id=response_id, reason=reason.strip())
    return get_response(response_id)


def approved_for(opp_id: str) -> Optional[dict]:
    """The latest approved or sent response of an RFQ (the workflow's 'response approved' check)."""
    rows = [d for d in get_db().responses.find({"opportunity_id": opp_id, "status": {"$in": ["approved", "sent"]}})]
    return max(rows, key=lambda d: d.get("revision") or 0) if rows else None


# ================================================================ placeholders and text

def values(d: dict) -> dict:
    s, c = d["snapshot"], d["snapshot"]["company"]
    q = d["template"]["quotation"]
    total = sum(float(x.get("total_price") or 0) for x in s["prices"])
    return {"company_name": c["company_name"], "company_address": (c.get("address") or "").replace("\n", ", "),
            "contact_name": c.get("contact_name") or "", "contact_title": c.get("contact_title") or "", "contact_email": c.get("contact_email") or "",
            "contact_phone": c.get("contact_phone") or "", "cage_code": c.get("cage_code") or "", "uei": c.get("uei") or "", "website": c.get("website") or "",
            "customer_name": s["customer"]["name"], "buyer_name": s["buyer"]["name"],
            "rfq_number": s["tender"].get("rfq_number") or s["opportunity"]["opportunity_id"], "rfq_title": s["opportunity"].get("title") or "",
            "opportunity_id": s["opportunity"]["opportunity_id"], "due_date": _fmt_date(s["opportunity"].get("due_at")),
            "today": _fmt_date(d.get("created_at")), "delivery_date": _fmt_date(s["delivery"].get("date")),
            "delivery_constraint": s["delivery"].get("constraint") or "not stated", "total_price": _money(total), "currency": s.get("currency") or "USD",
            "quotation_number": d["quotation_number"], "valid_until": _fmt_date(d.get("valid_until")),
            "payment_terms": q.get("payment_terms") or "", "delivery_terms": q.get("delivery_terms") or "", "line_count": str(len(s["lines"]))}


def fill(text: str, vals: dict) -> str:
    """Replace {{placeholders}}; an empty value doesn't leave stray punctuation ("(a@b.c, )" -> "(a@b.c)")."""
    out = re.sub(r"\{\{\s*([a-z_]+)\s*\}\}", lambda m: str(vals.get(m.group(1), m.group(0))), text or "")
    out = re.sub(r"[ \t]*,[ \t]*(?=[),])", "", out)
    out = re.sub(r"\([ \t]*,[ \t]*", "(", out)
    out = re.sub(r"[ \t]*\([ \t]*\)", "", out)
    return re.sub(r"(?m)^[ \t]*,[ \t]+|[ \t]*,[ \t]+$", "", out)


def _blocks(text: str) -> list[tuple[str, object]]:
    """Plain text as paragraphs and bullet lists: blank lines separate paragraphs; lines starting '- ' are bullets."""
    out = []
    for para in re.split(r"\n\s*\n", (text or "").strip()):
        lines = para.split("\n")
        if all(l.strip().startswith("- ") for l in lines if l.strip()):
            out.append(("ul", [l.strip()[2:] for l in lines if l.strip()]))
        elif para.strip():
            out.append(("p", lines))
    return out


def _tables(d: dict, kind: str) -> list[tuple[list[str], list[list[str]], list[bool]]]:
    """The data sections as tables: (headings, rows, numeric columns)."""
    s = d["snapshot"]
    if kind == "line_items":
        return [(["Line", "Part number", "Description", "Qty", "Drawing / rev", "Requested delivery"],
                 [[str(l.get("line_number") or ""), str(l.get("part_number") or ""), str(l.get("description") or ""),
                   f"{float(l['quantity']):,.0f} {l.get('uom') or ''}".strip() if l.get("quantity") is not None else "",
                   " / ".join(x for x in (str(l.get("drawing_number") or ""), str(l.get("drawing_revision") or "")) if x),
                   str(l.get("delivery_schedule") or "")] for l in s["lines"]], [False, False, False, True, False, False])]
    if kind == "requirements":
        word = {"in-house": "Comply (in-house)", "qualified subcontract": "Comply (qualified subcontractor)",
                "clarification": "Clarification requested", "unavailable": "Exception"}
        return [(["Ref", "Requirement", "Response", "Notes"],
                 [[str(r.get("ref") or ""), str(r.get("text") or ""), word.get(r.get("disposition"), "To be confirmed"),
                   str(r.get("reason") or r.get("evidence") or "")] for r in s["requirements"]], [False] * 4)]
    if kind == "delivery":
        rows = [[str(l.get("line_number") or ""), str(l.get("part_number") or ""), str(l.get("delivery_schedule") or "as requested"),
                 _fmt_date(s["delivery"].get("date"))] for l in s["lines"]]
        return [(["Line", "Part number", "Requested", "Committed"], rows, [False] * 4)]
    if kind == "pricing":
        by_line = {l.get("tender_line_id"): l for l in s["lines"]}
        rows = []
        for pr in s["prices"]:
            l = by_line.get(pr.get("tender_line_id")) or {}
            rows.append([str(l.get("line_number") or pr.get("tender_line_id") or ""), str(l.get("part_number") or ""),
                         f"{float(pr['quantity_break']):,.0f}" if pr.get("quantity_break") is not None else "",
                         _money(pr.get("first_unit_price")), _money(pr.get("additional_unit_price")), _money(pr.get("total_price"))])
        total = sum(float(x.get("total_price") or 0) for x in s["prices"])
        rows.append(["", "", "", "", f"Total ({s.get('currency') or 'USD'})", _money(total)])
        return [(["Line", "Part number", "Quantity", "First unit", "Additional units", "Line total"], rows, [False, False, True, True, True, True])]
    return []


def _contact_lines(d: dict) -> list[str]:
    c = d["snapshot"]["company"]
    return [x for x in (c.get("contact_name"), c.get("contact_title"), c["company_name"], *(c.get("address") or "").split("\n"),
                        c.get("contact_email"), c.get("contact_phone"), c.get("website"),
                        f"CAGE {c['cage_code']}" if c.get("cage_code") else "", f"UEI {c['uei']}" if c.get("uei") else "") if x]


def _sections(d: dict) -> list[dict]:
    return [s for s in d["template"]["sections"] if s.get("enabled")]


def _logo_bytes(d: dict) -> Optional[bytes]:
    sha = d["snapshot"]["company"].get("logo_sha256")
    if not sha or not d["template"]["cover"].get("show_logo"):
        return None
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(storage.get(sha)))
        buf = io.BytesIO()
        img.convert("RGBA").save(buf, "PNG")
        return buf.getvalue()
    except Exception:
        return None


def is_draft(d: dict) -> bool:
    return d.get("status") not in ("approved", "sent")


# ================================================================ HTML (preview and download)

def render_html(d: dict, which: str = "response") -> str:
    e = html.escape
    vals = values(d)
    s, c, tpl = d["snapshot"], d["snapshot"]["company"], d["template"]
    accent = c.get("accent") or "#1f5fa8"
    logo = _logo_bytes(d)
    logo_tag = f'<img class="logo" alt="{e(c["company_name"])}" src="data:image/png;base64,{base64.b64encode(logo).decode()}">' if logo else ""
    mark = e(d["classification"])
    draft = is_draft(d)

    def table(heads, rows, nums):
        th = "".join(f'<th class="{"n" if n else ""}">{e(h)}</th>' for h, n in zip(heads, nums))
        trs = "".join("<tr>" + "".join(f'<td class="{"n" if n else ""}">{e(v)}</td>' for v, n in zip(r, nums)) + "</tr>" for r in rows)
        return f"<table><thead><tr>{th}</tr></thead><tbody>{trs or '<tr><td colspan=9>None</td></tr>'}</tbody></table>"

    def text(t):
        out = []
        for kind, body in _blocks(fill(t, vals)):
            if kind == "ul":
                out.append("<ul>" + "".join(f"<li>{e(x)}</li>" for x in body) + "</ul>")
            else:
                out.append("<p>" + "<br>".join(e(x) for x in body) + "</p>")
        return "".join(out)

    addr = "<br>".join(e(x) for x in (c.get("address") or "").split("\n") if x) if tpl["cover"].get("show_address") else ""
    contact = "<br>".join(e(x) for x in (c.get("contact_name"), c.get("contact_title"), c.get("contact_email"), c.get("contact_phone")) if x) \
        if tpl["cover"].get("show_contact") else ""
    if which == "quotation":
        q = tpl["quotation"]
        tbl = "".join(table(*t) for t in _tables(d, "pricing"))
        body = f"""<section class="cover q">{logo_tag}<div class="from"><b>{e(c['company_name'])}</b><br>{addr}</div>
          <h1>Quotation {e(d['quotation_number'])}</h1>
          <dl><dt>To</dt><dd>{e(s['buyer']['name'])}, {e(s['customer']['name'])}</dd><dt>Your reference</dt><dd>{e(vals['rfq_number'])} · {e(vals['rfq_title'])}</dd>
          <dt>Date</dt><dd>{e(vals['today'])}</dd><dt>Valid until</dt><dd>{e(vals['valid_until'])}</dd><dt>Delivery</dt><dd>{e(vals['delivery_date'])}</dd>
          <dt>Payment terms</dt><dd>{e(q.get('payment_terms') or '')}</dd><dt>Delivery terms</dt><dd>{e(q.get('delivery_terms') or '')}</dd></dl></section>
          <h2>Prices</h2>{tbl}{text(q.get('notes') or '')}
          <h2>Contact</h2><p>{'<br>'.join(e(x) for x in _contact_lines(d))}</p>"""
        title = f"Quotation {d['quotation_number']}"
    else:
        secs = _sections(d)
        toc = ("<section class='toc'><h2>Contents</h2><ol>" + "".join(f"<li><a href='#{e(x['key'])}'>{e(x['title'])}</a></li>" for x in secs) +
               "</ol></section>") if tpl.get("include_toc") else ""
        parts = []
        for i, x in enumerate(secs, 1):
            inner = text(x.get("body") or "") if x["kind"] != "contact" else ""
            if x["kind"] in ("line_items", "requirements", "delivery", "pricing"):
                inner += "".join(table(*t) for t in _tables(d, x["kind"]))
                if x["kind"] == "delivery":
                    inner += f"<p><b>Committed delivery:</b> {e(vals['delivery_date'])}. <b>Driven by:</b> {e(vals['delivery_constraint'])}.</p>"
            if x["kind"] == "contact":
                inner += text(x.get("body") or "") + "<p>" + "<br>".join(e(l) for l in _contact_lines(d)) + "</p>"
            parts.append(f"<section id='{e(x['key'])}'><h2>{i}. {e(x['title'])}</h2>{inner}</section>")
        body = f"""<section class="cover">{logo_tag}<div class="from"><b>{e(c['company_name'])}</b><br>{addr}</div>
          <h1>Response to {e(vals['rfq_number'])}</h1><p class="sub">{e(vals['rfq_title'])}</p>
          <dl><dt>Prepared for</dt><dd>{e(s['customer']['name'])}<br>Attn: {e(s['buyer']['name'])}</dd><dt>Date</dt><dd>{e(vals['today'])}</dd>
          <dt>Quotation</dt><dd>{e(d['quotation_number'])}, valid until {e(vals['valid_until'])}</dd>
          {f"<dt>Contact</dt><dd>{contact}</dd>" if contact else ""}
          <dt>Revision</dt><dd>{d['revision']}</dd></dl></section>{toc}{''.join(parts)}"""
        title = f"Response to {vals['rfq_number']}"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{e(title)}</title><style>
  body {{ font:14px/1.55 Georgia, "Times New Roman", serif; color:#1b2430; margin:0; background:#eef1f4 }}
  .page {{ max-width:820px; margin:24px auto; background:#fff; padding:56px 64px; box-shadow:0 2px 12px rgba(0,0,0,.12); position:relative }}
  .mark {{ font:600 11px/1 system-ui, sans-serif; letter-spacing:.12em; text-align:center; color:#fff; background:{'#a51d24' if d['classification'] in ('CUI', 'ITAR') else '#4a5563'}; padding:6px; text-transform:uppercase }}
  .draft {{ position:fixed; top:40%; left:0; right:0; text-align:center; font:700 64px system-ui, sans-serif; color:rgba(165,29,36,.13); transform:rotate(-24deg); pointer-events:none; z-index:2 }}
  h1 {{ font:600 30px/1.2 system-ui, sans-serif; color:{accent}; margin:28px 0 4px }} .sub {{ font-size:17px; color:#4a5563; margin:0 0 24px }}
  h2 {{ font:600 18px system-ui, sans-serif; color:{accent}; border-bottom:2px solid {accent}; padding-bottom:4px; margin:34px 0 12px }}
  .cover {{ min-height:520px; border-bottom:1px solid #e3e7ec; margin-bottom:16px }} .cover.q {{ min-height:0 }} .logo {{ max-height:80px; max-width:260px }}
  .from {{ float:right; text-align:right; font-size:13px; color:#4a5563 }}
  dl {{ display:grid; grid-template-columns:150px 1fr; gap:6px 14px; font-size:14px }} dt {{ color:#7b8594 }} dd {{ margin:0 }}
  .toc ol {{ line-height:2 }} .toc a {{ color:#1b2430; text-decoration:none }}
  table {{ border-collapse:collapse; width:100%; font:13px/1.4 system-ui, sans-serif; margin:8px 0 14px }}
  th {{ background:{accent}; color:#fff; text-align:left; padding:7px 8px }} td {{ border-bottom:1px solid #e3e7ec; padding:7px 8px; vertical-align:top }}
  .n {{ text-align:right; font-variant-numeric:tabular-nums }} tr:last-child td {{ font-weight:600 }}
  @media print {{ body {{ background:#fff }} .page {{ box-shadow:none; margin:0; max-width:none }} section {{ break-inside:avoid-page }} }}
</style></head><body><div class="mark">{mark}</div>{f'<div class="draft">{DRAFT_MARK}</div>' if draft else ''}
<div class="page">{body}</div><div class="mark">{mark}</div></body></html>"""


# ================================================================ PDF (reportlab, with a table of contents)

def render_pdf(d: dict, which: str = "response") -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import (BaseDocTemplate, Frame, Image, KeepTogether, ListFlowable, ListItem, PageBreak, PageTemplate,
                                    Paragraph, Spacer, Table, TableStyle)
    from reportlab.platypus.tableofcontents import TableOfContents

    e = html.escape
    vals = values(d)
    s, c, tpl = d["snapshot"], d["snapshot"]["company"], d["template"]
    accent = colors.HexColor(c.get("accent") or "#1f5fa8")
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontName="Times-Roman", fontSize=10.5, leading=14.5, spaceAfter=6)
    small = ParagraphStyle("s", parent=body, fontName="Helvetica", fontSize=8.5, leading=11)
    cell = ParagraphStyle("c", parent=small, fontSize=8.5, leading=10.5, spaceAfter=0)
    cellh = ParagraphStyle("ch", parent=cell, fontName="Helvetica-Bold", textColor=colors.white)
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontName="Helvetica-Bold", fontSize=24, leading=29, textColor=accent, alignment=0, spaceAfter=4)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontName="Helvetica-Bold", fontSize=14, leading=18, textColor=accent, spaceBefore=12, spaceAfter=8)
    right = ParagraphStyle("r", parent=small, alignment=TA_RIGHT)
    mark = d["classification"]
    draft = is_draft(d)

    class Doc(BaseDocTemplate):
        def afterFlowable(self, f):
            if isinstance(f, Paragraph) and f.style.name == "h2" and getattr(f, "_toc", False):
                key = f"sec{self.seq.nextf('sec')}"
                self.canv.bookmarkPage(key)
                self.notify("TOCEntry", (0, f.getPlainText(), self.page, key))

    def decorate(canv, doc):
        w, h = LETTER
        canv.saveState()
        band = colors.HexColor("#a51d24") if mark in ("CUI", "ITAR") else colors.HexColor("#4a5563")
        for y in (h - 0.42 * inch, 0.2 * inch):
            canv.setFillColor(band)
            canv.rect(0, y, w, 0.22 * inch, stroke=0, fill=1)
            canv.setFillColor(colors.white)
            canv.setFont("Helvetica-Bold", 8)
            canv.drawCentredString(w / 2, y + 0.075 * inch, mark.upper())
        canv.setFillColor(colors.HexColor("#7b8594"))
        canv.setFont("Helvetica", 8)
        canv.drawString(0.8 * inch, 0.55 * inch, f"{c['company_name']} · {d['quotation_number'] if which == 'quotation' else d['_id']}")
        canv.drawRightString(w - 0.8 * inch, 0.55 * inch, f"Page {doc.page}")
        if draft:
            canv.setFillColor(colors.Color(0.65, 0.11, 0.14, alpha=0.12))
            canv.setFont("Helvetica-Bold", 54)
            canv.translate(w / 2, h / 2)
            canv.rotate(30)
            canv.drawCentredString(0, 0, DRAFT_MARK)
        canv.restoreState()

    buf = io.BytesIO()
    doc = Doc(buf, pagesize=LETTER, leftMargin=0.8 * inch, rightMargin=0.8 * inch, topMargin=0.85 * inch, bottomMargin=0.85 * inch,
              title=(f"Quotation {d['quotation_number']}" if which == "quotation" else f"Response to {vals['rfq_number']}"),
              author=c["company_name"], subject=mark)
    from reportlab.lib.sequencer import Sequencer
    doc.seq = Sequencer()
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="f")
    doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPage=decorate)])

    def para_blocks(t):
        out = []
        for kind, b in _blocks(fill(t, vals)):
            if kind == "ul":
                out.append(ListFlowable([ListItem(Paragraph(e(x), body), leftIndent=12) for x in b], bulletType="bullet", start="•", leftIndent=12))
            else:
                out.append(Paragraph("<br/>".join(e(x) for x in b), body))
        return out

    def table(heads, rows, nums):
        data = [[Paragraph(e(h), cellh) for h in heads]] + [[Paragraph(e(v), ParagraphStyle("x", parent=cell, alignment=TA_RIGHT if n else 0))
                                                             for v, n in zip(r, nums)] for r in rows]
        if len(data) == 1:
            data.append([Paragraph("None", cell)] + [""] * (len(heads) - 1))
        t = Table(data, repeatRows=1, hAlign="LEFT", colWidths=_widths(heads, doc.width))
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), accent), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LINEBELOW", (0, 1), (-1, -1), 0.4, colors.HexColor("#d5dbe2")),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        return t

    story = []
    logo = _logo_bytes(d)
    addr = "<br/>".join(e(x) for x in (c.get("address") or "").split("\n") if x) if tpl["cover"].get("show_address") else ""
    head_right = Paragraph(f"<b>{e(c['company_name'])}</b><br/>{addr}", right)
    if logo:
        ir = ImageReader(io.BytesIO(logo))
        iw, ih = ir.getSize()
        sc = min(2.6 * inch / iw, 0.9 * inch / ih)
        head_left = Image(io.BytesIO(logo), width=iw * sc, height=ih * sc, hAlign="LEFT")
    else:
        head_left = Paragraph("", small)
    top = Table([[head_left, head_right]], colWidths=[doc.width * 0.5, doc.width * 0.5])
    top.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story.append(top)

    def kv(rows):
        t = Table([[Paragraph(e(k), ParagraphStyle("k", parent=small, textColor=colors.HexColor("#7b8594"))), Paragraph(v, body)] for k, v in rows],
                  colWidths=[1.5 * inch, doc.width - 1.5 * inch], hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        return t

    if which == "quotation":
        q = tpl["quotation"]
        story += [Spacer(1, 0.4 * inch), Paragraph(f"Quotation {e(d['quotation_number'])}", h1), Spacer(1, 0.15 * inch),
                  kv([("To", f"{e(s['buyer']['name'])}, {e(s['customer']['name'])}"), ("Your reference", f"{e(vals['rfq_number'])} · {e(vals['rfq_title'])}"),
                      ("Date", e(vals["today"])), ("Valid until", e(vals["valid_until"])), ("Delivery", e(vals["delivery_date"])),
                      ("Payment terms", e(q.get("payment_terms") or "")), ("Delivery terms", e(q.get("delivery_terms") or ""))]),
                  Paragraph("Prices", h2)]
        story += [table(*t) for t in _tables(d, "pricing")]
        story += para_blocks(q.get("notes") or "")
        story += [Paragraph("Contact", h2), Paragraph("<br/>".join(e(x) for x in _contact_lines(d)), body)]
        doc.build(story)
        return buf.getvalue()

    contact = "<br/>".join(e(x) for x in (c.get("contact_name"), c.get("contact_title"), c.get("contact_email"), c.get("contact_phone")) if x)
    story += [Spacer(1, 1.3 * inch), Paragraph(f"Response to {e(vals['rfq_number'])}", h1),
              Paragraph(e(vals["rfq_title"]), ParagraphStyle("st", parent=body, fontName="Helvetica", fontSize=14, leading=18, textColor=colors.HexColor("#4a5563"))),
              Spacer(1, 0.4 * inch),
              kv([("Prepared for", f"{e(s['customer']['name'])}<br/>Attn: {e(s['buyer']['name'])}"), ("Date", e(vals["today"])),
                  ("Quotation", f"{e(d['quotation_number'])}, valid until {e(vals['valid_until'])}")] +
                 ([("Contact", contact)] if tpl["cover"].get("show_contact") and contact else []) + [("Revision", str(d["revision"]))]),
              PageBreak()]
    if tpl.get("include_toc"):
        toc = TableOfContents()
        toc.levelStyles = [ParagraphStyle("t0", parent=body, fontName="Helvetica", fontSize=11, leading=20, leftIndent=0)]
        story += [Paragraph("Contents", ParagraphStyle("h2n", parent=h2)), toc, PageBreak()]
    for i, x in enumerate(_sections(d), 1):
        hp = Paragraph(f"{i}. {e(x['title'])}", h2)
        hp._toc = True
        blk = [hp]
        if x["kind"] != "contact":
            blk += para_blocks(x.get("body") or "")
        if x["kind"] in ("line_items", "requirements", "delivery", "pricing"):
            blk += [table(*t) for t in _tables(d, x["kind"])]
            if x["kind"] == "delivery":
                blk.append(Paragraph(f"<b>Committed delivery:</b> {e(vals['delivery_date'])}. <b>Driven by:</b> {e(vals['delivery_constraint'])}.", body))
        if x["kind"] == "contact":
            blk += para_blocks(x.get("body") or "") + [Paragraph("<br/>".join(e(l) for l in _contact_lines(d)), body)]
        story.append(KeepTogether(blk[:2]))
        story += blk[2:]
    doc.multiBuild(story)
    return buf.getvalue()


def _widths(heads: list[str], total: float) -> list[float]:
    weight = {"Description": 3, "Requirement": 4, "Notes": 2.4, "Response": 1.8, "Part number": 1.5, "Requested delivery": 1.5,
              "Drawing / rev": 1.3, "Requested": 1.6, "Committed": 1.3, "Additional units": 1.3, "Line total": 1.3, "First unit": 1.1}
    w = [weight.get(h, 1) for h in heads]
    return [total * x / sum(w) for x in w]


# ================================================================ sending and submissions

def email_draft(response_id: str) -> dict:
    """The email as the template words it, addressed to the buyer: the screen shows it to edit before sending."""
    d = _get(response_id)
    vals = values(d)
    em = d["template"].get("email") or {}
    return {"to": (d["snapshot"]["buyer"] or {}).get("email") or "", "cc": d["snapshot"]["company"].get("contact_email") or "",
            "subject": fill(em.get("subject") or "Response to {{rfq_number}}", vals), "body": fill(em.get("body") or "", vals),
            "attachments": [f"{d['_id']}.pdf", f"{d['quotation_number']}.pdf"], "email_configured": bool(os.getenv("SMTP_HOST")),
            "blocked": _email_blocked(d)}


def _email_blocked(d: dict) -> Optional[str]:
    if d["classification"] in ("CUI", "ITAR") and os.getenv("RESPONSE_EMAIL_ALLOW_CUI", "false").lower() != "true":
        return (f"This response is {d['classification']}: it is not emailed from Pioneer unless the mail relay is approved for "
                f"{d['classification']} (RESPONSE_EMAIL_ALLOW_CUI). Download it and submit it through the approved channel, then record the submission.")
    return None


def _addresses(v: str) -> list[str]:
    out = [a.strip() for a in re.split(r"[,;\s]+", v or "") if a.strip()]
    bad = [a for a in out if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", a)]
    if bad:
        raise ValueError("Not an email address: " + ", ".join(bad))
    return out


def _submission(d: dict, user: str, channel: str, status: str, key: str, receipt: str = "", **extra) -> dict:
    from . import workflow
    p = access.principal()
    opp = workflow._opportunity(d["opportunity_id"], p)
    n = len(d.get("sends") or []) + 1
    sub = {"submission_id": f"SUB-{d['_id']}-{n}", "bid_version_id": d["snapshot"]["bid_version"].get("bid_version_id"),
           "opportunity_id": d["opportunity_id"], "channel": channel, "submitted_by": user, "submitted_at": now(),
           "receipt_reference": receipt or None, "status": status, "idempotency_key": key}
    workflow._write("submission", [sub], opp, d["classification"], user)
    entry = {**sub, **extra}
    upd = {"$push": {"sends": entry}}
    if status == "sent":
        upd["$set"] = {"status": "sent", "sent_at": sub["submitted_at"], "sent_by": user}
    get_db().responses.update_one({"_id": d["_id"]}, upd)
    audit.record("response_sent" if status == "sent" else "response_send_failed", user,
                 {"response_id": d["_id"], "submission_id": sub["submission_id"], "channel": channel, "status": status, **extra})
    workflow._logged(opp, user, "response_sent" if status == "sent" else "response_send_failed", response_id=d["_id"], channel=channel,
                     **({"to": extra.get("to")} if extra.get("to") else {}), **({"receipt": receipt} if receipt else {}))
    return entry


def _existing(d: dict, key: str) -> Optional[dict]:
    return next((x for x in d.get("sends") or [] if x.get("idempotency_key") == key and x.get("status") == "sent"), None)


def send(response_id: str, user: str, to: str, cc: str = "", subject: str = "", message: str = "", idempotency_key: str = "") -> dict:
    """Email the approved Response and Quotation (PDFs) to the buyer. Idempotent by key: the same key never sends twice."""
    user = _need_sell(user)
    d = _get(response_id)
    key = (idempotency_key or "").strip() or f"{response_id}:email:{','.join(sorted(_addresses(to)))}"
    done = _existing(d, key)
    if done:
        return {"submission": done, "duplicate": True, "response": get_response(response_id)}
    if d["status"] not in ("approved", "sent"):
        raise ValueError(f"It is {d['status']}: a response is sent only once it is approved")
    blocked = _email_blocked(d)
    if blocked:
        raise ValueError(blocked)
    if not os.getenv("SMTP_HOST"):
        raise ValueError("Email isn't set up on this server (SMTP_HOST). Download the PDFs, send them, then record the submission.")
    rcpt, ccs = _addresses(to), _addresses(cc)
    if not rcpt:
        raise ValueError("Enter the buyer's email address")
    files = [(f"{d['_id']}.pdf", render_pdf(d, "response")), (f"{d['quotation_number']}.pdf", render_pdf(d, "quotation"))]
    kept = [{"filename": n, **{k: v for k, v in storage.put(b, d["classification"]).items() if k in ("sha256", "size")}} for n, b in files]
    msg = EmailMessage()
    msg["Subject"] = subject.strip() or f"Response to {values(d)['rfq_number']}"
    msg["From"] = os.getenv("RESPONSE_EMAIL_FROM") or os.getenv("ALERT_EMAIL_FROM") or d["snapshot"]["company"].get("contact_email") or "pioneer@localhost"
    msg["To"] = ", ".join(rcpt)
    if ccs:
        msg["Cc"] = ", ".join(ccs)
    msg.set_content(message or "Please find our response attached.")
    for n, b in files:
        msg.add_attachment(b, maintype="application", subtype="pdf", filename=n)
    try:
        with smtplib.SMTP(os.getenv("SMTP_HOST"), int(os.getenv("SMTP_PORT", "587")), timeout=30) as sm:
            if os.getenv("SMTP_STARTTLS", "true").lower() == "true":
                sm.starttls()
            if os.getenv("SMTP_USER"):
                sm.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
            sm.send_message(msg)
    except Exception as ex:   # recorded as failed; the same key can be retried
        entry = _submission(d, user, "email", "failed", key, to=msg["To"], cc=msg.get("Cc"), files=kept, error=str(ex)[:300])
        raise ValueError(f"The email could not be sent ({ex}). Nothing was marked as submitted; try again.") from None
    entry = _submission(d, user, "email", "sent", key, to=msg["To"], cc=msg.get("Cc"), subject=msg["Subject"], files=kept)
    return {"submission": entry, "duplicate": False, "response": get_response(response_id)}


CHANNELS = ("portal", "hand delivery", "email (outside Pioneer)", "secure file transfer", "other")


def record_submission(response_id: str, user: str, channel: str, receipt_reference: str, idempotency_key: str = "") -> dict:
    """Submitted outside Pioneer (customer portal, approved secure channel ...): record it with its receipt reference.
    The approved PDFs are kept in the object store as the evidence of what was submitted."""
    user = _need_sell(user)
    if channel not in CHANNELS:
        raise ValueError("Choose how it was submitted: " + ", ".join(CHANNELS))
    if not (receipt_reference or "").strip():
        raise ValueError("Enter the receipt or confirmation reference")
    d = _get(response_id)
    key = (idempotency_key or "").strip() or f"{response_id}:{channel}:{receipt_reference.strip()}"
    done = _existing(d, key)
    if done:
        return {"submission": done, "duplicate": True, "response": get_response(response_id)}
    if d["status"] not in ("approved", "sent"):
        raise ValueError(f"It is {d['status']}: only an approved response is submitted")
    kept = [{"filename": n, **{k: v for k, v in storage.put(render_pdf(d, w), d["classification"]).items() if k in ("sha256", "size")}}
            for n, w in ((f"{d['_id']}.pdf", "response"), (f"{d['quotation_number']}.pdf", "quotation"))]
    entry = _submission(d, user, channel, "sent", key, receipt_reference.strip(), files=kept)
    return {"submission": entry, "duplicate": False, "response": get_response(response_id)}


# ================================================================ template preview with fictional data

SAMPLE = {
    "classification": "Commercially confidential",
    "opportunity": {"opportunity_id": "OPP-SAMPLE", "title": "Bracket, mounting, machined (sample)", "due_at": None},
    "tender": {"rfq_number": "RFQ-SAMPLE-0001"},
    "customer": {"name": "Example Aerostructures Ltd"}, "buyer": {"name": "Alex Morgan", "email": "buyer@example.com"},
    "lines": [{"tender_line_id": "L1", "line_number": "1", "part_number": "EX-1001-03", "description": "Bracket, mounting, 7075-T6", "quantity": 250,
               "uom": "EA", "delivery_schedule": "120 days ARO", "drawing_number": "EX-1001", "drawing_revision": "C"}],
    "requirements": [{"ref": "3.1", "text": "Material per AMS-QQ-A-250/12", "disposition": "in-house", "reason": "Certified stock"},
                     {"ref": "3.4", "text": "Anodize per MIL-A-8625 Type II", "disposition": "qualified subcontract", "reason": "Approved processor"}],
    "bid_version": {"bid_version_id": "OPP-SAMPLE-V1"},
    "delivery": {"date": None, "constraint": "material lead time"},
    "prices": [{"tender_line_id": "L1", "quantity_break": 250, "first_unit_price": 212.5, "additional_unit_price": 148.0, "total_price": 37064.5}],
    "currency": "USD",
}


def preview_template(template_id: str, which: str = "response", body: Optional[dict] = None) -> str:
    """How a template looks, filled with fictional sample data (no RFQ needed). `body` previews unsaved edits."""
    tpl = _clean_template(body) if body else {k: v for k, v in get_db().response_templates.find_one({"_id": template_id}).items() if k != "_id"} \
        if get_db().response_templates.find_one({"_id": template_id}) else None
    if tpl is None:
        raise KeyError(template_id)
    at = now()
    snap = {**SAMPLE, "company": _company(tpl), "opportunity": {**SAMPLE["opportunity"], "due_at": at + timedelta(days=14)},
            "delivery": {**SAMPLE["delivery"], "date": at + timedelta(days=120)}}
    d = {"_id": "RESP-SAMPLE-R1", "revision": 1, "quotation_number": "Q-SAMPLE-01", "classification": snap["classification"],
         "status": "draft", "template": tpl, "snapshot": snap, "created_at": at, "valid_until": at + timedelta(days=tpl["quotation"]["validity_days"])}
    return render_html(d, which)
