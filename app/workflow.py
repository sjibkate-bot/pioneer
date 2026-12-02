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
NO_BID_REASONS = ["Capability gap", "Capacity", "Delivery cannot be met", "Price not competitive", "Material unavailable",
                  "Customer or contract terms", "Strategic", "Other"]
DISPOSITIONS = ["in-house", "qualified subcontract", "clarification", "unavailable"]


def _utc(d):
    if not isinstance(d, datetime):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- settings: the configured workflow (workflow_config.py)

def settings() -> dict:
    from . import workflow_config
    d = workflow_config.active()
    st = d["stages"]
    return {"target_days": {k: v["target_days"] for k, v in st.items()}, "due_soon_days": d["due_soon_days"],
            "labels": {**{k: v["label"] for k, v in st.items()}, "Submitted": "Submitted"},
            "approver_groups": {k: v.get("approver_group") or "" for k, v in st.items()},
            "check_modes": {cid: m for v in st.values() for cid, m in v["checks"].items()},
            "stages": [{"stage": k, "label": (st.get(k) or {}).get("label", "Submitted")} for k in STAGES],
            "no_bid_reasons": NO_BID_REASONS, "dispositions": DISPOSITIONS, "cost_categories": COST_CATEGORIES}


def label(stage: str) -> str:
    return settings()["labels"].get(stage, stage)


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

def _check(cid: str, ok: bool, detail: str = "", action: Optional[str] = None) -> dict:
    from .workflow_config import CHECKS
    return {"id": cid, "ok": bool(ok), "text": CHECKS[cid][1], "detail": detail, "help": CHECKS[cid][2], "action": action}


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


def _raw_checks(opp: dict, stage: str, p: access.Principal) -> list[dict]:
    oid = opp["opportunity_id"]
    if stage == "New":
        return [_check("due_date", bool(opp.get("due_at")), f"due {_utc(opp['due_at']):%d %b %Y %H:%M} UTC" if opp.get("due_at") else ""),
                _check("rfq_loaded", bool(_records("tender", oid, p) or _records("tender_line", oid, p)), "", "load")]
    if stage == "Review":
        reqs = requirements_view(oid, p)
        mand = [r for r in reqs if r["mandatory"]]
        undecided = [r["ref"] for r in mand if not r["disposition"]]
        blocked = [f"{r['ref']} ({r['disposition']})" for r in mand if r["disposition"] in ("unavailable", "clarification")]
        return [_check("reqs_loaded", bool(reqs), f"{len(reqs)} requirement(s), {len(mand)} mandatory" if reqs else "none you may see for this RFQ", "load"),
                _check("all_dispositioned", not undecided,
                       (f"{len(undecided)} without a disposition: " + ", ".join(undecided[:8]) + (" …" if len(undecided) > 8 else "")) if undecided
                       else f"{len(mand)} decided", "dispositions"),
                _check("none_blocking", not blocked, ("resolve or no-bid: " + ", ".join(blocked)) if blocked else "the match score never overrides this",
                       "dispositions")]
    if stage == "Engineering":
        plan = _records("process_plan_line", oid, p)
        return [_check("plan_exists", bool(plan), f"{len(plan)} operation(s)" if plan else "", "work_card"),
                _check("ops_sourced", bool(plan) and all(r.get("work_card_id") or r.get("description") for r in plan), "", "work_card")]
    if stage == "Production":
        has = [b for b in _records("bid_version", oid, p) if b.get("delivery_commitment_date")]
        mats = _records("material_line", oid, p)
        return [_check("delivery_commitment", bool(has),
                       ", ".join(f"{_utc(b['delivery_commitment_date']):%d %b %Y} ({b.get('driving_constraint') or 'constraint not stated'})" for b in has[-1:]),
                       "delivery"),
                _check("material_planned", bool(mats), f"{len(mats)} material line(s)" if mats else "", "load")]
    if stage == "Finance":
        prices, costs = _records("price_line", oid, p), [c for c in _records("cost_element", oid, p) if c.get("status") != "removed"]
        missing = [c.get("cost_element_id") for c in costs if c.get("amount") is None]
        total = sum(c.get("amount") or 0 for c in costs)
        return [_check("costs_exist", bool(costs), f"{len(costs)} cost element(s), {total:,.2f} in total" if costs else "", "costs"),
                _check("costs_have_amounts", bool(costs) and not missing, ", ".join(missing), "costs"),
                _check("prices_exist", bool(prices), ", ".join(f"total {p_.get('total_price'):,.2f}" for p_ in prices[-1:] if p_.get("total_price") is not None),
                       "price")]
    if stage == "Bid Approval":
        from . import responses
        r = responses.approved_for(oid)
        return [_check("named_approver", True, ""),
                _check("response_approved", bool(r), f"{r['_id']} approved by {r.get('approved_by')}" if r else "", "response")]
    return []


def gate(opp: dict, stage: str, p: access.Principal) -> list[dict]:
    """The checks of `stage` as configured: required ones block approval, advisory ones only warn, off ones are skipped."""
    from .workflow_config import CHECKS
    modes = settings()["check_modes"]
    out = []
    for c in _raw_checks(opp, stage, p):
        m = modes.get(c["id"], CHECKS[c["id"]][3])
        if m == "off":
            continue
        out.append({**c, "mode": m, "warning": m == "advisory" and not c["ok"]})
    return out


# ---------------------------------------------------------------- the view

def view(opp_id: str) -> dict:
    p = access.principal()
    opp = _opportunity(opp_id, p)
    st = _state(opp)
    cfg = settings()
    at = now()
    stages, labels = [], cfg["labels"]
    for s in STAGES:
        idx, cur = STAGES.index(s), STAGES.index(st["stage"])
        entered = _utc((st.get("entered_at") or {}).get(s))
        appr = (st.get("approvals") or {}).get(s)
        target = cfg["target_days"].get(s)
        state = "done" if idx < cur else "current" if idx == cur else "todo"
        if st.get("no_bid") and state == "current":
            state = "stopped"
        overdue = bool(state == "current" and entered and target and at > entered + timedelta(days=target))
        stages.append({"stage": s, "label": labels.get(s, s), "approver_group": cfg["approver_groups"].get(s), "state": state, "entered_at": entered, "target_days": target,
                       "due_by": entered + timedelta(days=target) if entered and target and state == "current" else None,
                       "overdue": overdue, "approval": appr})
    open_now = not st.get("no_bid") and st["stage"] in OPEN
    checks = gate(opp, st["stage"], p) if open_now else []
    cur = next((x for x in stages if x["state"] in ("current", "stopped")), None)
    left = (cur["due_by"] - at) if cur and cur.get("due_by") else None
    return {"opportunity_id": opp_id, "title": opp.get("title"), "stage": st["stage"], "no_bid": st.get("no_bid"),
            "status": compute_status(opp, st), "due_at": _utc(opp.get("due_at")), "due_time_zone": opp.get("due_time_zone"),
            "classification": opp.get("classification"), "stages": stages, "checks": checks,
            "step": {"number": STAGES.index(st["stage"]), "of": len(OPEN) - 1, "label": labels.get(st["stage"], st["stage"]),
                     "approver_group": cfg["approver_groups"].get(st["stage"]) or None,
                     "hours_left": round(left.total_seconds() / 3600, 1) if left is not None else None},
            "blocking": [c["text"] for c in checks if not c["ok"] and c["mode"] == "required"],
            "may_approve": _may_approve(st["stage"]) if open_now else False,
            "can_approve": open_now and all(c["ok"] or c["warning"] for c in checks),
            "work_cards": _work_cards(p) if open_now and st["stage"] == "Engineering" else None,
            "can_return_to": [s for s in STAGES[1:STAGES.index(st["stage"])]] if open_now else [],
            "requirements": requirements_view(opp_id, p) if st["stage"] in ("New", "Review", "Engineering") else None,
            "finance": finance_view(opp_id, p) if st["stage"] in ("Finance", "Bid Approval", "Submitted") else None,
            "finance_editable": open_now and st["stage"] in ("Finance", "Bid Approval"),
            "history": list(reversed(st.get("history") or []))[:50], "settings": cfg}


# ---------------------------------------------------------------- actions

def _may_approve(stage: str) -> bool:
    from . import auth
    grp = settings()["approver_groups"].get(stage)
    if not grp or not auth.enabled():
        return True
    u = auth.CURRENT_USER.get()
    return bool(u and grp in (u.get("groups") or []))


def _work_cards(p: access.Principal) -> list[dict]:
    cards = access.visible(get_db().records.find({"record_type": "work_card", "layer": {"$nin": ["history", "duplicate", "quarantine"]}}), p)
    return sorted([{k: c.get(k) for k in ("work_card_id", "version", "part_family", "part_number", "description", "facility_id")} for c in cards],
                  key=lambda c: str(c["work_card_id"]))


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
    if not _may_approve(st["stage"]):
        raise PermissionError(f"{label(st['stage'])} is approved by the {settings()['approver_groups'][st['stage']]} group")
    failing = [c for c in gate(opp, st["stage"], p) if not c["ok"] and not c["warning"]]
    if failing:
        raise ValueError(f"{label(st['stage'])} cannot be approved yet: " + "; ".join(c["text"] + (f" ({c['detail']})" if c["detail"] else "") for c in failing))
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


# ---------------------------------------------------------------- entering the data a stage checks (so no check is a dead end)

def _bid_version(opp_id: str, p: access.Principal) -> dict:
    bvs = sorted(_records("bid_version", opp_id, p), key=lambda b: _utc(b.get("ingested_at")) or now())
    return bvs[-1] if bvs else {"bid_version_id": f"{opp_id}-V1", "bid_id": f"{opp_id}-BID", "opportunity_id": opp_id, "version": 1, "kind": "draft"}


def _logged(opp: dict, user: str, action: str, **detail) -> None:
    st = _state(opp)
    _event(st, action, user, **detail)
    get_db().workflows.replace_one({"_id": st["_id"]}, {k: v for k, v in st.items() if k != "new"}, upsert=True)


def copy_work_card(opp_id: str, work_card_id: str, user: str) -> dict:
    """Engineering: copy a reusable work card's operations into this bid's process plan (never edits the card).
    Labour hours = run x crew; machine hours = run where a machine is used (acceptance check 3)."""
    user = _require(user)
    p = access.principal()
    opp = _opportunity(opp_id, p)
    q = {"record_type": "work_card_operation", "work_card_id": work_card_id, "layer": {"$nin": ["history", "duplicate", "quarantine"]}}
    ops = access.visible(get_db().records.find(q), p)
    if not ops:
        raise ValueError(f"Work card {work_card_id} has no operations you may see")
    bv = _bid_version(opp_id, p)
    have = {int(r.get("seq") or 0) for r in _records("process_plan_line", opp_id, p) if r.get("bid_version_id") == bv["bid_version_id"]}
    base = (max(have) if have else 0)
    rows = []
    for o in sorted(ops, key=lambda o: o.get("seq") or 0):
        run, crew = o.get("run_hrs_per_unit") or 0, o.get("crew") or 0
        rows.append({"bid_version_id": bv["bid_version_id"], "opportunity_id": opp_id, "seq": base + (o.get("seq") or 0),
                     "work_card_id": work_card_id, "work_card_version": o.get("version") or 1, "work_card_op": o.get("seq"),
                     "rcc": o.get("rcc"), "machine_id": o.get("machine_id"), "skill_code": o.get("skill_code"), "tool_code": o.get("tool_code"),
                     "crew": crew, "setup_hrs": o.get("setup_hrs"), "setup_basis": o.get("setup_basis"), "run_hrs_per_unit": run,
                     "labor_hrs": round(run * crew, 4), "machine_hrs": run if o.get("machine_id") else 0, "description": o.get("description"),
                     "internal_only": "yes" if o.get("machine_id") else "no"})
    if not get_db().records.find_one({"record_type": "bid_version", "bid_version_id": bv["bid_version_id"]}):
        _write("bid_version", [bv], opp, opp.get("classification"), user)
    _write("process_plan_line", rows, opp, opp.get("classification"), user)
    _logged(opp, user, "process_plan", work_card_id=work_card_id, operations=len(rows))
    return view(opp_id)


def set_delivery(opp_id: str, date: str, constraint: str, user: str) -> dict:
    """Production: the earliest delivery date the facility commits to and what drives it (a new bid version record)."""
    from .pipeline import to_date
    user = _require(user)
    d = to_date(date)
    if not d:
        raise ValueError("Enter the delivery date")
    if not (constraint or "").strip():
        raise ValueError("Say what drives the date (e.g. forging lead time, machine capacity)")
    p = access.principal()
    opp = _opportunity(opp_id, p)
    bv = {k: v for k, v in _bid_version(opp_id, p).items() if not k.startswith("_") and k in
          ("bid_version_id", "bid_id", "opportunity_id", "version", "kind", "state", "total_first_unit", "total_additional_unit",
           "total_price", "total_hours", "total_material")}
    bv.update(delivery_commitment_date=d, driving_constraint=constraint.strip())
    _write("bid_version", [bv], opp, opp.get("classification"), user)
    _logged(opp, user, "delivery_commitment", date=f"{d:%Y-%m-%d}", constraint=constraint.strip())
    return view(opp_id)


COST_CATEGORIES = ["raw material", "sub-component", "purchased part", "consumable", "direct labor", "indirect labor", "machining/forming",
                   "heat treat/finish", "tooling & fixtures", "machine depreciation", "subcontract", "other"]


BASES = ("hours x rate", "qty x unit cost", "quote")


def _cost_item(it: dict, n: int) -> dict:
    """One validated cost line from the screen, or ValueError naming the line."""
    where = f"Line {n}: "
    if (it.get("category") or "") not in COST_CATEGORIES:
        raise ValueError(where + "choose a cost category")
    try:
        amount = float(it.get("amount"))
    except (TypeError, ValueError):
        raise ValueError(where + "the amount must be a number")
    if amount < 0:
        raise ValueError(where + "the amount can't be negative")
    rec = it.get("recurring") or "recurring"
    return {"category": it["category"], "amount": amount, "recurring": rec if rec in ("recurring", "non-recurring") else "recurring",
            "basis": it.get("basis") if it.get("basis") in BASES else None, "lineage_ref": (it.get("note") or "").strip()[:300] or "entered on the workflow screen"}


def _open_for_costs(opp: dict) -> None:
    st = _state(opp)
    if st.get("no_bid") or st["stage"] not in OPEN:
        raise ValueError("The cost build-up can't change once the bid is submitted or closed as No Bid")


def costs(opp_id: str, p: access.Principal) -> list[dict]:
    """The current cost lines (latest version of each; removed ones left out), in the order entered."""
    rows = [c for c in _records("cost_element", opp_id, p) if c.get("status") != "removed"]
    return sorted(rows, key=lambda c: str(c.get("cost_element_id")))


def add_costs(opp_id: str, items: list, user: str) -> dict:
    """Finance: one or more cost lines in one save, each traceable to what it is based on. All or nothing."""
    user = _require(user)
    items = [i for i in (items or []) if any(str(i.get(k) or "").strip() for k in ("amount", "note"))]
    if not items:
        raise ValueError("Enter at least one cost line with an amount")
    clean = [_cost_item(it, n) for n, it in enumerate(items, 1)]
    p = access.principal()
    opp = _opportunity(opp_id, p)
    _open_for_costs(opp)
    bv = _bid_version(opp_id, p)
    ids = [str(r.get("cost_element_id") or "") for r in get_db().records.find({"record_type": "cost_element", "opportunity_id": opp_id}, {"cost_element_id": 1})]
    nums = [int(x.rsplit("-", 1)[-1]) for x in ids if x.startswith(f"{opp_id}-CE-") and x.rsplit("-", 1)[-1].isdigit()]
    start = max(nums or [0]) + 1
    rows = [{"cost_element_id": f"{opp_id}-CE-{start + i:03d}", "bid_version_id": bv["bid_version_id"], "opportunity_id": opp_id,
             "currency": "USD", "status": "active", **c} for i, c in enumerate(clean)]
    _write("cost_element", rows, opp, opp.get("classification"), user)
    _logged(opp, user, "cost_added", lines=len(rows), amount=round(sum(r["amount"] for r in rows), 2),
            category=rows[0]["category"] if len(rows) == 1 else f"{len(rows)} lines")
    return view(opp_id)


def add_cost(opp_id: str, category: str, amount, basis: str, note: str, user: str, recurring: str = "recurring") -> dict:
    return add_costs(opp_id, [{"category": category, "amount": amount, "basis": basis, "note": note, "recurring": recurring}], user)


def _cost_line(opp_id: str, cost_element_id: str, p: access.Principal) -> dict:
    cur = next((c for c in _records("cost_element", opp_id, p) if c.get("cost_element_id") == cost_element_id), None)
    if not cur or cur.get("status") == "removed":
        raise ValueError(f"No cost line {cost_element_id} on this RFQ")
    return cur


_COST_FIELDS = ("cost_element_id", "bid_version_id", "opportunity_id", "category", "recurring", "basis", "amount", "currency", "rate_ref", "lineage_ref")


def update_cost(opp_id: str, cost_element_id: str, changes: dict, user: str) -> dict:
    """Correct a cost line: a new version of it (the old one is kept as history)."""
    user = _require(user)
    p = access.principal()
    opp = _opportunity(opp_id, p)
    _open_for_costs(opp)
    cur = _cost_line(opp_id, cost_element_id, p)
    merged = {"category": cur.get("category"), "amount": cur.get("amount"), "recurring": cur.get("recurring"), "basis": cur.get("basis"),
              "note": cur.get("lineage_ref"), **{k: v for k, v in (changes or {}).items() if k in ("category", "amount", "recurring", "basis", "note")}}
    clean = _cost_item(merged, 1)
    row = {**{k: cur.get(k) for k in _COST_FIELDS}, **clean, "status": "active"}
    _write("cost_element", [row], opp, cur.get("classification") or opp.get("classification"), user)
    _logged(opp, user, "cost_changed", cost_element_id=cost_element_id, amount=clean["amount"], previous=cur.get("amount"))
    return view(opp_id)


def remove_cost(opp_id: str, cost_element_id: str, reason: str, user: str) -> dict:
    """Take a cost line out of the build-up, with the reason (kept as a 'removed' version, never deleted)."""
    user = _require(user)
    if not (reason or "").strip():
        raise ValueError("Say why the cost line is removed")
    p = access.principal()
    opp = _opportunity(opp_id, p)
    _open_for_costs(opp)
    cur = _cost_line(opp_id, cost_element_id, p)
    row = {**{k: cur.get(k) for k in _COST_FIELDS}, "status": "removed", "removed_reason": reason.strip()[:300]}
    _write("cost_element", [row], opp, cur.get("classification") or opp.get("classification"), user)
    _logged(opp, user, "cost_removed", cost_element_id=cost_element_id, amount=cur.get("amount"), reason=reason.strip())
    return view(opp_id)


def finance_view(opp_id: str, p: access.Principal) -> dict:
    """The cost build-up and the price, with the margin they give."""
    lines = costs(opp_id, p)
    total = round(sum(float(c.get("amount") or 0) for c in lines), 2)
    by_cat: dict = {}
    for c in lines:
        by_cat[c.get("category")] = round(by_cat.get(c.get("category"), 0) + float(c.get("amount") or 0), 2)
    prices = sorted(_records("price_line", opp_id, p), key=lambda x: _utc(x.get("ingested_at")) or now())
    price = prices[-1] if prices else None
    tp = float(price["total_price"]) if price and price.get("total_price") is not None else None
    return {"costs": [{k: c.get(k) for k in ("cost_element_id", "category", "recurring", "basis", "amount", "currency", "lineage_ref", "entered_by")}
                      for c in lines],
            "total_cost": total, "by_category": by_cat,
            "price": {k: price.get(k) for k in ("total_price", "first_unit_price", "additional_unit_price", "quantity_break", "margin_pct")} if price else None,
            "margin": round(tp - total, 2) if tp is not None else None,
            "margin_pct": round((tp - total) / tp * 100, 1) if tp else None}


def set_price(opp_id: str, total_price, first_unit_price, additional_unit_price, quantity, margin_pct, user: str) -> dict:
    """Finance: the price of the bid (first unit, additional units, total), per quantity break."""
    user = _require(user)

    def num(v, name, required=False):
        if v in (None, ""):
            if required:
                raise ValueError(f"Enter the {name}")
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            raise ValueError(f"The {name} must be a number")
    total = num(total_price, "total price", True)
    p = access.principal()
    opp = _opportunity(opp_id, p)
    bv = _bid_version(opp_id, p)
    lines = _records("tender_line", opp_id, p)
    _write("price_line", [{"bid_version_id": bv["bid_version_id"], "opportunity_id": opp_id,
                           "tender_line_id": (lines[0].get("tender_line_id") if lines else None) or f"{opp_id}-L1",
                           "quantity_break": num(quantity, "quantity") or (lines[0].get("quantity") if lines else None),
                           "first_unit_price": num(first_unit_price, "first unit price"), "additional_unit_price": num(additional_unit_price, "additional unit price"),
                           "total_price": total, "margin_pct": num(margin_pct, "margin")}], opp, opp.get("classification"), user)
    _logged(opp, user, "price_set", total_price=total)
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
                            "text": f"{label(st['stage'])} is over its {target}-day target" + (f" by {late_by} day(s)" if late_by else ""),
                            "when": entered + timedelta(days=target)})
    return out
