"""Bid workflow configuration: set up once, then changed only with a Manager's and a Director's approval.

A *definition* says, for each stage of the bid workflow (workflow.STAGES):
  label          what people see ("3. Production input")
  target_days    the process timer for the stage
  approver_group who may approve the stage (an auth group; empty = anyone who may read the RFQ)
  checks         {check_id: "required" | "advisory" | "off"} from CHECKS below
plus due_soon_days (when an RFQ counts as due soon).

Lifecycle (every step audited; versions are never edited, only superseded):
  1. setup     the first definition, saved once by someone with the configuration module: active at once
  2. propose   any later change: a proposal with a reason (one open proposal at a time)
  3. approve   by a Manager and by a Director: two different people, neither of them the proposer.
               With sign-in on, the account must be in the "Managers" / "Directors" group.
  4. activate  when both have approved: the proposal becomes the active version
  (or reject, with a reason, by a Manager or a Director)

Until a definition is set up, the built-in default applies and the screens say so.
"""
import copy
from typing import Optional

from . import audit
from .db import get_db
from .models import now

STAGES = ["New", "Review", "Engineering", "Production", "Finance", "Bid Approval"]
MODES = ("required", "advisory", "off")
APPROVER_ROLES = {"Manager": "Managers", "Director": "Directors"}

# every check the workflow knows: id -> (stage, what it checks, what to do when it fails, default mode)
CHECKS = {
    "due_date":            ("New", "Response due date is known", "the RFQ needs its due date and time", "required"),
    "rfq_loaded":          ("New", "RFQ and line items are loaded", "load the tender and its lines (Configuration → Load data)", "advisory"),
    "reqs_loaded":         ("Review", "Technical requirements are loaded", "load the requirements from the TDP, or check there are none", "advisory"),
    "all_dispositioned":   ("Review", "Every mandatory requirement has a disposition", "choose in-house, qualified subcontract, clarification or unavailable for each", "required"),
    "none_blocking":       ("Review", "No mandatory requirement is unavailable or waiting for clarification", "resolve the clarification, find a source, or decide No Bid", "required"),
    "plan_exists":         ("Engineering", "A process plan exists", "copy a work card into the process plan", "required"),
    "ops_sourced":         ("Engineering", "Every operation comes from a work card or is described", "describe the operations that are not from a work card", "required"),
    "delivery_commitment": ("Production", "Earliest delivery date and its driving constraint are set", "enter the delivery date the facility can commit to, and what drives it", "required"),
    "material_planned":    ("Production", "Material is planned", "add the material lines", "advisory"),
    "costs_exist":         ("Finance", "Cost build-up exists", "add the cost elements", "required"),
    "costs_have_amounts":  ("Finance", "Every cost has an amount (a missing rate blocks approval)", "fill in the missing amounts", "required"),
    "prices_exist":        ("Finance", "Prices are set", "enter the price", "required"),
    "named_approver":      ("Bid Approval", "Final approval by a named approver", "the approver confirms the bid", "required"),
    "response_approved":   ("Bid Approval", "The Response and Quotation are approved", "generate the response, submit it, and have it approved", "advisory"),
}
DEFAULT = {
    "due_soon_days": 3,
    "stages": {
        "New": {"label": "Received", "target_days": 1, "approver_group": ""},
        "Review": {"label": "1. Review request", "target_days": 2, "approver_group": ""},
        "Engineering": {"label": "2. Engineering review", "target_days": 3, "approver_group": ""},
        "Production": {"label": "3. Production input", "target_days": 2, "approver_group": ""},
        "Finance": {"label": "4. Finance input", "target_days": 2, "approver_group": ""},
        "Bid Approval": {"label": "5. Create bid & approve", "target_days": 1, "approver_group": ""},
    },
}
for _cid, (_st, _t, _h, _m) in CHECKS.items():
    DEFAULT["stages"][_st].setdefault("checks", {})[_cid] = _m


def default() -> dict:
    return copy.deepcopy(DEFAULT)


def _doc_view(d: Optional[dict]) -> Optional[dict]:
    if not d:
        return None
    return {**{k: v for k, v in d.items() if k != "_id"}, "version": d["_id"]}


def active() -> dict:
    """The definition in force: the active version, or the built-in default if none was set up."""
    d = get_db().workflow_config.find_one({"status": "active"})
    return d["definition"] if d else default()


def overview() -> dict:
    db = get_db()
    act = db.workflow_config.find_one({"status": "active"})
    prop = db.workflow_config.find_one({"status": "proposed"})
    from . import auth
    return {"configured": bool(act), "active": _doc_view(act) or {"version": None, "definition": default(), "status": "default"},
            "proposal": _doc_view(prop), "changes": changes(prop["definition"], act["definition"]) if prop and act else [],
            "history": [_doc_view(d) for d in db.workflow_config.find({}).sort("_id", -1).limit(30)],
            "checks": {k: {"stage": s, "text": t, "help": h, "default": m} for k, (s, t, h, m) in CHECKS.items()},
            "stages": STAGES, "modes": list(MODES), "groups": [g["name"] for g in auth.groups()], "approver_roles": list(APPROVER_ROLES)}


def changes(new: dict, old: dict) -> list[str]:
    out = []
    if new.get("due_soon_days") != old.get("due_soon_days"):
        out.append(f"Due soon: {old.get('due_soon_days')} → {new.get('due_soon_days')} days")
    for s in STAGES:
        a, b = old["stages"][s], new["stages"][s]
        for k, name in (("label", "name"), ("target_days", "target days"), ("approver_group", "approver group")):
            if a.get(k) != b.get(k):
                out.append(f"{b['label']}: {name} {a.get(k) or '(anyone)'} → {b.get(k) or '(anyone)'}")
        for cid in CHECKS:
            if CHECKS[cid][0] == s and a["checks"].get(cid) != b["checks"].get(cid):
                out.append(f"{b['label']}: “{CHECKS[cid][1]}” {a['checks'].get(cid)} → {b['checks'].get(cid)}")
    return out


def validate(defn: dict) -> dict:
    """A clean copy of a definition, or ValueError with every problem."""
    from . import auth
    errs, out = [], {"due_soon_days": defn.get("due_soon_days", DEFAULT["due_soon_days"]), "stages": {}}
    if not isinstance(out["due_soon_days"], (int, float)) or not 0 < out["due_soon_days"] <= 60:
        errs.append("due soon days: a number from 1 to 60")
    groups = {g["name"] for g in auth.groups()}
    st_in = defn.get("stages") or {}
    unknown = set(st_in) - set(STAGES)
    if unknown:
        errs.append("unknown stage(s): " + ", ".join(sorted(unknown)))
    for s in STAGES:
        given, base = st_in.get(s) or {}, DEFAULT["stages"][s]
        label = str(given.get("label", base["label"])).strip()
        days = given.get("target_days", base["target_days"])
        grp = (given.get("approver_group") or "").strip()
        if not label:
            errs.append(f"{s}: the name can't be empty")
        if not isinstance(days, (int, float)) or not 0 < days <= 365:
            errs.append(f"{label or s}: target days must be a number from 1 to 365")
        if grp and grp not in groups:
            errs.append(f"{label or s}: unknown approver group {grp!r}")
        checks = {}
        for cid, (cst, text, _h, dflt) in CHECKS.items():
            if cst != s:
                continue
            m = (given.get("checks") or {}).get(cid, base["checks"][cid])
            if m not in MODES:
                errs.append(f"{label}: “{text}” must be required, advisory or off")
            checks[cid] = m
        out["stages"][s] = {"label": label, "target_days": days, "approver_group": grp, "checks": checks}
    if errs:
        raise ValueError("; ".join(errs))
    return out


def setup(defn: dict, user: str) -> dict:
    """The one-time setup: the first definition becomes active straight away."""
    if not (user or "").strip():
        raise ValueError("Say who is setting it up")
    db = get_db()
    if db.workflow_config.find_one({"status": {"$in": ["active", "proposed"]}}):
        raise ValueError("The workflow is already set up: submit a change for a Manager's and a Director's approval")
    clean = validate(defn)
    db.workflow_config.insert_one({"_id": 1, "status": "active", "definition": clean, "proposed_by": user.strip(), "proposed_at": now(),
                                   "reason": "initial setup", "approvals": [], "activated_at": now(), "account": _account()})
    audit.record("workflow_config_setup", user.strip(), {"version": 1, "definition": clean})
    return overview()


def propose(defn: dict, user: str, reason: str) -> dict:
    if not (user or "").strip():
        raise ValueError("Say who is proposing the change")
    if not (reason or "").strip():
        raise ValueError("Give the reason for the change")
    db = get_db()
    act = db.workflow_config.find_one({"status": "active"})
    if not act:
        raise ValueError("The workflow is not set up yet: save the one-time setup first")
    if db.workflow_config.find_one({"status": "proposed"}):
        raise ValueError("A change is already waiting for approval: approve or reject it first")
    clean = validate(defn)
    diff = changes(clean, act["definition"])
    if not diff:
        raise ValueError("Nothing changed")
    last = db.workflow_config.find_one({}, sort=[("_id", -1)])
    v = last["_id"] + 1
    db.workflow_config.insert_one({"_id": v, "status": "proposed", "definition": clean, "proposed_by": user.strip(), "proposed_at": now(),
                                   "reason": reason.strip(), "approvals": [], "account": _account(), "changes": diff})
    audit.record("workflow_config_proposed", user.strip(), {"version": v, "reason": reason.strip(), "changes": diff})
    return overview()


def _account() -> Optional[str]:
    from .auth import CURRENT_USER
    u = CURRENT_USER.get()
    return u["username"] if u else None


def _check_approver(doc: dict, role: str, user: str) -> str:
    from . import auth
    if role not in APPROVER_ROLES:
        raise ValueError("Approve as Manager or Director")
    user = (user or "").strip()
    if not user:
        raise ValueError("Say who is approving")
    if auth.enabled():
        u = auth.CURRENT_USER.get()
        if not u or APPROVER_ROLES[role] not in (u.get("groups") or []):
            raise PermissionError(f"Only a member of the {APPROVER_ROLES[role]} group can approve as {role}")
        who = u["username"]
    else:
        who = user
    if who in (doc.get("account"), doc.get("proposed_by")):
        raise PermissionError("The person who proposed the change cannot approve it")
    if any(a["by"] == who for a in doc.get("approvals", [])):
        raise PermissionError("The Manager and the Director must be two different people")
    if any(a["role"] == role for a in doc.get("approvals", [])):
        raise ValueError(f"It already has a {role}'s approval")
    return who


def approve(version: int, role: str, user: str, comment: str = "") -> dict:
    db = get_db()
    doc = db.workflow_config.find_one({"_id": version})
    if not doc:
        raise KeyError(version)
    if doc["status"] != "proposed":
        raise ValueError(f"Version {version} is {doc['status']}, not waiting for approval")
    who = _check_approver(doc, role, user)
    doc.setdefault("approvals", []).append({"role": role, "by": who, "at": now(), "comment": (comment or "").strip()})
    audit.record("workflow_config_approved", who, {"version": version, "role": role, "comment": comment})
    if {a["role"] for a in doc["approvals"]} >= set(APPROVER_ROLES):
        db.workflow_config.update_many({"status": "active"}, {"$set": {"status": "superseded", "superseded_at": now(), "superseded_by": version}})
        doc.update(status="active", activated_at=now())
        audit.record("workflow_config_activated", who, {"version": version, "changes": doc.get("changes"),
                                                        "approved_by": [f"{a['role']}: {a['by']}" for a in doc["approvals"]]})
    db.workflow_config.replace_one({"_id": version}, doc)
    return overview()


def reject(version: int, user: str, reason: str, role: str = "") -> dict:
    from . import auth
    if not (reason or "").strip():
        raise ValueError("Give the reason for rejecting it")
    db = get_db()
    doc = db.workflow_config.find_one({"_id": version})
    if not doc or doc["status"] != "proposed":
        raise KeyError(version)
    if auth.enabled():
        u = auth.CURRENT_USER.get()
        if not u or not set(APPROVER_ROLES.values()) & set(u.get("groups") or []):
            raise PermissionError("Only a Manager or a Director can reject a change")
        user = u["username"]
    elif not (user or "").strip():
        raise ValueError("Say who is rejecting it")
    db.workflow_config.update_one({"_id": version}, {"$set": {"status": "rejected", "rejected_by": user.strip(), "rejected_at": now(),
                                                              "rejected_reason": reason.strip()}})
    audit.record("workflow_config_rejected", user.strip(), {"version": version, "reason": reason.strip()})
    return overview()
