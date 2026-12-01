"""Bid workflow for one request (DESIGN.md sections 1, 7; storyboard Bid Management).

    Received -> Review -> Engineering -> Production -> Finance -> Bid Approval -> Submitted
                     (No Bid with a reason from any open stage; return to an earlier stage with a reason)

* Each stage is approved by a named person; the approval is checked against the stage's gate
  (section 7) and refused while the gate fails. Nothing is overridden silently.
* Returning to a stage clears that stage's approval and every later one.
* Process timer: every stage has a target time (settings, per facility later). A stage that runs
  over, an RFQ due soon and an RFQ past its due date raise alerts (alerts.py, "Bid deadlines").
* The RFQ's status (on time / due soon / late / late start) is computed from the due date and the
  stage timers, and written to the opportunity record with the stage.
* Every action is in the hash-chained audit log; the workflow state is in the `workflows`
  collection, one document per opportunity.

Who may approve which stage is open decision 4: for now anyone who may read the RFQ and has the
sell module (with sign-in on: its team, or an organisation-wide role).
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import access, audit
from .db import get_db
from .models import now

STAGES = ["New", "Review", "Engineering", "Production", "Finance", "Bid Approval", "Submitted"]
OPEN = STAGES[:-1]
LABELS = {"New": "Received", "Review": "1. Review request", "Engineering": "2. Engineering review",
          "Production": "3. Production input", "Finance": "4. Finance input", "Bid Approval": "5. Create bid & approve",
          "Submitted": "Submitted"}
DEFAULT_TARGET_DAYS = {"New": 1, "Review": 2, "Engineering": 3, "Production": 2, "Finance": 2, "Bid Approval": 1}
DUE_SOON_DAYS = 3
NO_BID_REASONS = ["Capability gap", "Capacity", "Delivery cannot be met", "Price not competitive", "Material unavailable",
                  "Customer or contract terms", "Strategic", "Other"]
DISPOSITIONS = ["in-house", "qualified subcontract", "clarification", "unavailable"]


def _utc(d):
    if not isinstance(d, datetime):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- settings (the process timer)

def settings() -> dict:
    doc = get_db().settings.find_one({"_id": "workflow"}) or {}
    return {"target_days": {**DEFAULT_TARGET_DAYS, **(doc.get("target_days") or {})}, "due_soon_days": doc.get("due_soon_days", DUE_SOON_DAYS),
            "stages": [{"stage": s, "label": LABELS[s]} for s in STAGES], "no_bid_reasons": NO_BID_REASONS, "dispositions": DISPOSITIONS}


def set_settings(changes: dict, user: str) -> dict:
    t = changes.get("target_days") or {}
    bad = [k for k in t if k not in DEFAULT_TARGET_DAYS]
    if bad:
        raise ValueError("Unknown stage(s): " + ", ".join(bad))
    for k, v in t.items():
        if not isinstance(v, (int, float)) or v <= 0:
            raise ValueError(f"{k}: target days must be a positive number")
    cur = settings()
    new = {"target_days": {**cur["target_days"], **t}, "due_soon_days": changes.get("due_soon_days", cur["due_soon_days"])}
    get_db().settings.update_one({"_id": "workflow"}, {"$set": {**new, "by": user, "at": now()}}, upsert=True)
    audit.record("workflow_settings", user, new)
    return settings()


# ---------------------------------------------------------------- reading the RFQ and its data

def _opportunity(opp_id: str, p: access.Principal) -> dict:
    db = get_db()
    recs = list(db.records.find({"record_type": "opportunity", "opportunity_id": opp_id, "layer": {"$nin": ["history", "duplicate"]}}))
    if not recs:
        raise KeyError(opp_id)
    r = max(recs, key=lambda x: _utc(x.get("ingested_at")) or datetime.min.replace(tzinfo=timezone.utc))
    d = access.can(p, "read", r)
    if not d.allow:
        raise KeyError(opp_id)            # not allowed: indistinguishable from not found
    return r


def _records(entity: str, opp_id: str, p: access.Principal) -> list[dict]:
    q = {"record_type": entity, "opportunity_id": opp_id, "layer": {"$nin": ["history", "duplicate"]}}
    return access.visible(get_db().records.find(q), p)


def _state(opp: dict) -> dict:
    db = get_db()
    st = db.workflows.find_one({"_id": opp["opportunity_id"]})
    if st:
        return st
    stage = opp.get("stage") if opp.get("stage") in STAGES else "New"
    at = _utc(opp.get("ingested_at")) or now()
    return {"_id": opp["opportunity_id"], "stage": stage, "entered_at": {stage: at}, "approvals": {}, "history": [],
            "no_bid": None, "started_at": at, "new": True}


def _save(st: dict, opp: dict) -> None:
    st.pop("new", None)
    get_db().workflows.replace_one({"_id": st["_id"]}, st, upsert=True)
    status = compute_status(opp, st)
    stage = "No Bid" if st.get("no_bid") else st["stage"]
    get_db().records.update_one({"_id": opp["_id"]}, {"$set": {"stage": stage, "status": status}})


def compute_status(opp: dict, st: dict, at: Optional[datetime] = None) -> str:
    at = at or now()
    due = _utc(opp.get("due_at"))
    if st.get("no_bid") or st["stage"] == "Submitted":
        return opp.get("status") or "on time"
    if due and at > due:
        return "late"
    cfg = settings()
    entered = _utc((st.get("entered_at") or {}).get(st["stage"]))
    target = cfg["target_days"].get(st["stage"])
    if st["stage"] == "New" and entered and target and at > entered + timedelta(days=target):
        return "late start"
    if due and at > due - timedelta(days=cfg["due_soon_days"]):
        return "due soon"
    return "on time"


# ---------------------------------------------------------------- gates (DESIGN.md section 7)

def _check(ok: bool, text: str, detail: str = "", warn: bool = False) -> dict:
    return {"ok": bool(ok), "text": text, "detail": detail, "warning": warn and not ok}


def requirements_view(opp_id: str, p: access.Principal) -> list[dict]:
    reqs = _records("requirement", opp_id, p)
    disp = {}
    for d in sorted(_records("requirement_disposition", opp_id, p), key=lambda x: _utc(x.get("ingested_at")) or now()):
        disp[d.get("requirement_id")] = d
    out = []
    for r in sorted(reqs, key=lambda x: str(x.get("ref"))):
        d = disp.get(r.get("requirement_id")) or {}
        out.append({"requirement_id": r.get("requirement_id"), "ref": r.get("ref"), "section": r.get("section"),
                    "category": r.get("category"), "text": r.get("requirement_text"), "mandatory": (r.get("mandatory") or "yes") != "no",
                    "classification": r.get("classification"), "disposition": d.get("disposition"), "reason": d.get("reason"),
                    "evidence": d.get("evidence"), "decided_by": d.get("decided_by")})
    return out


def gate(opp: dict, stage: str, p: access.Principal) -> list[dict]:
    """The checks that must pass before `stage` can be approved."""
    oid = opp["opportunity_id"]
    if stage == "New":
        return [_check(bool(opp.get("due_at")), "Response due date is known", "the RFQ has a due date and time"),
                _check(bool(_records("tender", oid, p) or _records("tender_line", oid, p)), "RFQ and line items are loaded",
                       "load the tender and its lines (Load Data)", warn=True)]
    if stage == "Review":
        reqs = requirements_view(oid, p)
        mand = [r for r in reqs if r["mandatory"]]
        undecided = [r["ref"] for r in mand if not r["disposition"]]
        blocked = [f"{r['ref']} ({r['disposition']})" for r in mand if r["disposition"] in ("unavailable", "clarification")]
        return [_check(bool(reqs), "Technical requirements are loaded",
                       f"{len(reqs)} requirement(s), {len(mand)} mandatory" if reqs else "none you may see for this RFQ: check them before approving",
                       warn=True),
                _check(not undecided, "Every mandatory requirement has a disposition",
                       ("no disposition yet: " + ", ".join(undecided[:12]) + (" …" if len(undecided) > 12 else "")) if undecided else ""),
                _check(not blocked, "No mandatory requirement is unavailable or waiting for clarification",
                       ("resolve or no-bid: " + ", ".join(blocked)) if blocked else "the match score never overrides this")]
    if stage == "Engineering":
        plan = _records("process_plan_line", oid, p)
        return [_check(bool(plan), "A process plan exists", f"{len(plan)} operation(s)" if plan else "load the process plan (from work cards)"),
                _check(bool(plan) and all(r.get("work_card_id") or r.get("description") for r in plan),
                       "Every operation comes from a work card or is described")]
    if stage == "Production":
        bvs = _records("bid_version", oid, p)
        has = [b for b in bvs if b.get("delivery_commitment_date")]
        mats = _records("material_line", oid, p)
        return [_check(bool(has), "Earliest delivery date and its driving constraint are set",
                       ", ".join(f"{_utc(b['delivery_commitment_date']):%d %b %Y} ({b.get('driving_constraint') or 'constraint not stated'})" for b in has)
                       or "set the delivery commitment on the bid version"),
                _check(bool(mats), "Material is planned", f"{len(mats)} material line(s)" if mats else "no material lines", warn=True)]
    if stage == "Finance":
        prices = _records("price_line", oid, p)
        costs = _records("cost_element", oid, p)
        missing = [c.get("cost_element_id") for c in costs if c.get("amount") is None]
        return [_check(bool(costs), "Cost build-up exists", f"{len(costs)} cost element(s)" if costs else "no cost elements"),
                _check(not missing, "Every cost has an amount (missing rates block approval)", ", ".join(missing)),
                _check(bool(prices), "Prices are set", f"{len(prices)} price line(s)" if prices else "no price lines")]
    if stage == "Bid Approval":
        return [_check(True, "Final approval by a named approver", "who approves which bid is open decision 4")]
    return []


# ---------------------------------------------------------------- the view

def view(opp_id: str) -> dict:
    p = access.principal()
    opp = _opportunity(opp_id, p)
    st = _state(opp)
    cfg = settings()
    at = now()
    stages = []
    for s in STAGES:
        idx, cur = STAGES.index(s), STAGES.index(st["stage"])
        entered = _utc((st.get("entered_at") or {}).get(s))
        appr = (st.get("approvals") or {}).get(s)
        target = cfg["target_days"].get(s)
        state = "done" if idx < cur else "current" if idx == cur else "todo"
        if st.get("no_bid") and state == "current":
            state = "stopped"
        overdue = bool(state == "current" and entered and target and at > entered + timedelta(days=target))
        stages.append({"stage": s, "label": LABELS[s], "state": state, "entered_at": entered, "target_days": target,
                       "due_by": entered + timedelta(days=target) if entered and target and state == "current" else None,
                       "overdue": overdue, "approval": appr})
    open_now = not st.get("no_bid") and st["stage"] in OPEN
    checks = gate(opp, st["stage"], p) if open_now else []
    return {"opportunity_id": opp_id, "title": opp.get("title"), "stage": st["stage"], "no_bid": st.get("no_bid"),
            "status": compute_status(opp, st), "due_at": _utc(opp.get("due_at")), "due_time_zone": opp.get("due_time_zone"),
            "classification": opp.get("classification"), "stages": stages, "checks": checks,
            "can_approve": open_now and all(c["ok"] or c["warning"] for c in checks),
            "can_return_to": [s for s in STAGES[1:STAGES.index(st["stage"])]] if open_now else [],
            "requirements": requirements_view(opp_id, p) if st["stage"] in ("New", "Review", "Engineering") else None,
            "history": list(reversed(st.get("history") or []))[:50], "settings": cfg}


# ---------------------------------------------------------------- actions

def _require(user: str) -> str:
    if not (user or "").strip():
        raise ValueError("Say who is acting (your name or role)")
    p = access.principal()
    if "sell" not in p.modules:
        raise PermissionError("Your account has no access to the sell side")
    return user.strip()


def _event(st: dict, action: str, user: str, **detail) -> None:
    e = {"at": now(), "action": action, "user": user, "account": access.principal().username, **detail}
    st.setdefault("history", []).append(e)
    audit.record(f"workflow_{action}", user, {"opportunity_id": st["_id"], **detail})


def approve(opp_id: str, user: str, comment: str = "") -> dict:
    user = _require(user)
    p = access.principal()
    opp = _opportunity(opp_id, p)
    st = _state(opp)
    if st.get("no_bid"):
        raise ValueError("This RFQ was closed as No Bid")
    if st["stage"] not in OPEN:
        raise ValueError("The bid is already submitted")
    failing = [c for c in gate(opp, st["stage"], p) if not c["ok"] and not c["warning"]]
    if failing:
        raise ValueError(f"{LABELS[st['stage']]} cannot be approved yet: " + "; ".join(c["text"] + (f" ({c['detail']})" if c["detail"] else "") for c in failing))
    done, nxt = st["stage"], STAGES[STAGES.index(st["stage"]) + 1]
    st.setdefault("approvals", {})[done] = {"by": user, "at": now(), "comment": comment}
    st.setdefault("entered_at", {})[nxt] = now()
    st["stage"] = nxt
    _event(st, "approve", user, stage=done, next_stage=nxt, comment=comment)
    _save(st, opp)
    return view(opp_id)


def return_to(opp_id: str, stage: str, user: str, reason: str) -> dict:
    user = _require(user)
    if not (reason or "").strip():
        raise ValueError("Give the reason for returning it")
    p = access.principal()
    opp = _opportunity(opp_id, p)
    st = _state(opp)
    if st.get("no_bid") or st["stage"] not in OPEN:
        raise ValueError("Only an open RFQ can be returned to an earlier stage")
    if stage not in STAGES or STAGES.index(stage) >= STAGES.index(st["stage"]) or stage == "New":
        raise ValueError("Choose an earlier stage (Review or later)")
    cleared = [s for s in STAGES[STAGES.index(stage):] if s in (st.get("approvals") or {})]
    for s in cleared:
        st["approvals"].pop(s, None)
    frm = st["stage"]
    st["stage"] = stage
    st.setdefault("entered_at", {})[stage] = now()
    _event(st, "return", user, from_stage=frm, to_stage=stage, reason=reason.strip(), approvals_cleared=cleared)
    _save(st, opp)
    return view(opp_id)


def no_bid(opp_id: str, user: str, reason_code: str, reason: str) -> dict:
    user = _require(user)
    if reason_code not in NO_BID_REASONS:
        raise ValueError("Choose a no-bid reason: " + ", ".join(NO_BID_REASONS))
    if not (reason or "").strip():
        raise ValueError("Explain the no-bid decision")
    p = access.principal()
    opp = _opportunity(opp_id, p)
    st = _state(opp)
    if st.get("no_bid") or st["stage"] not in OPEN:
        raise ValueError("Only an open RFQ can be closed as No Bid")
    st["no_bid"] = {"by": user, "at": now(), "reason_code": reason_code, "reason": reason.strip(), "at_stage": st["stage"]}
    _event(st, "no_bid", user, stage=st["stage"], reason_code=reason_code, reason=reason.strip())
    _save(st, opp)
    return view(opp_id)


def _write(entity: str, rows: list[dict], opp: dict, cls: str, user: str) -> None:
    """Data entered on a screen is stored like any load: Bronze table, governed records, lineage, audit."""
    from .pipeline import build_record, store
    recs = [build_record(entity, "workflow", "screen", r, {}) for r in rows]
    store(recs, rows, f"workflow-{opp['opportunity_id']}"[:80], "screen",
          {"record_type": entity, "entered_by": user, "data_classification": cls, "scope": {"opportunity_id": opp["opportunity_id"]}})


def set_dispositions(opp_id: str, items: list[dict], user: str) -> dict:
    """Review: in-house / qualified subcontract / clarification / unavailable per requirement (storyboard
    Capabilities Met / Possible / Needed). Each decision is a new requirement_disposition record."""
    user = _require(user)
    p = access.principal()
    opp = _opportunity(opp_id, p)
    reqs = {r["requirement_id"]: r for r in _records("requirement", opp_id, p)}
    bv = next((b.get("bid_version_id") for b in _records("bid_version", opp_id, p)), None) or f"{opp_id}-V1"
    rows, cls = [], opp.get("classification")
    for it in items or []:
        rid, d = it.get("requirement_id"), it.get("disposition")
        if rid not in reqs:
            raise ValueError(f"Unknown requirement {rid}")
        if d not in DISPOSITIONS:
            raise ValueError("Disposition must be one of: " + ", ".join(DISPOSITIONS))
        if d in ("unavailable", "clarification") and not (it.get("reason") or "").strip():
            raise ValueError(f"{reqs[rid].get('ref')}: give a reason for '{d}'")
        rows.append({"requirement_id": rid, "bid_version_id": bv, "opportunity_id": opp_id, "disposition": d,
                     "evidence": (it.get("evidence") or "").strip() or None, "decided_by": user, "reason": (it.get("reason") or "").strip() or None})
        cls = access.highest(cls, reqs[rid].get("classification"))
    if not rows:
        raise ValueError("Nothing to save")
    _write("requirement_disposition", rows, opp, cls, user)
    st = _state(opp)
    _event(st, "dispositions", user, count=len(rows), refs=[reqs[r["requirement_id"]].get("ref") for r in rows])
    get_db().workflows.replace_one({"_id": st["_id"]}, {k: v for k, v in st.items() if k != "new"}, upsert=True)
    return view(opp_id)


def journal(opp_id: str) -> list[dict]:
    p = access.principal()
    _opportunity(opp_id, p)
    rows = _records("journal_entry", opp_id, p)
    return sorted([{k: r.get(k) for k in ("author", "entry_at", "entry_text", "classification")} for r in rows],
                  key=lambda r: _utc(r["entry_at"]) or now(), reverse=True)


def add_journal(opp_id: str, user: str, text: str, certified: bool) -> list[dict]:
    """Storyboard Journal: saving requires the 'no classified information' certification. Append-only."""
    user = _require(user)
    if not certified:
        raise ValueError("Certify that the entry contains no classified information")
    if not (text or "").strip():
        raise ValueError("Write the entry")
    p = access.principal()
    opp = _opportunity(opp_id, p)
    n = get_db().records.count_documents({"record_type": "journal_entry", "opportunity_id": opp_id}) + 1
    _write("journal_entry", [{"journal_entry_id": f"J-{opp_id}-{n}-{now():%Y%m%d%H%M%S}", "opportunity_id": opp_id, "author": user,
                              "entry_at": now(), "entry_text": text.strip(), "certified_no_classified": "yes"}],
           opp, opp.get("classification"), user)
    return journal(opp_id)


# ---------------------------------------------------------------- the process timer: alerts

def timer_alerts() -> list[dict]:
    """For alerts.py: stages over their target time, RFQs due soon, RFQs past due (system view;
    alerts.listing then shows each person only the categories of their modules)."""
    db = get_db()
    cfg = settings()
    at = now()
    out = []
    for opp in db.records.find({"record_type": "opportunity", "layer": {"$nin": ["history", "duplicate", "quarantine"]},
                                "stage": {"$in": OPEN}}):
        st = db.workflows.find_one({"_id": opp.get("opportunity_id")})
        due = _utc(opp.get("due_at"))
        title = f"{opp.get('opportunity_id')} · {opp.get('title') or ''}".strip(" ·")
        if due and at > due:
            out.append({"level": "critical", "key": ("late", opp["opportunity_id"]), "subject": title,
                        "text": f"Past its response due date ({due:%d %b %Y %H:%M} UTC) at stage {opp.get('stage')}", "when": due})
        elif due and at > due - timedelta(days=cfg["due_soon_days"]):
            out.append({"level": "warning", "key": ("due", opp["opportunity_id"]), "subject": title,
                        "text": f"Due {due:%d %b %Y %H:%M} UTC, still at stage {opp.get('stage')}", "when": due})
        if st and not st.get("no_bid") and st["stage"] in OPEN:
            entered = _utc((st.get("entered_at") or {}).get(st["stage"]))
            target = cfg["target_days"].get(st["stage"])
            if entered and target and at > entered + timedelta(days=target):
                late_by = (at - entered - timedelta(days=target)).days
                out.append({"level": "warning", "key": ("stage", opp["opportunity_id"], st["stage"]), "subject": title,
                            "text": f"{LABELS[st['stage']]} is over its {target}-day target" + (f" by {late_by} day(s)" if late_by else ""),
                            "when": entered + timedelta(days=target)})
    return out
