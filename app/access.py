"""The one policy point for reading data (DESIGN.md sections 6.1-6.3).

Every read path calls this module: the generic data API, governance drill-downs and record
detail, Bronze batch rows, Mapping Studio samples, documents, the AI call log and AI context
building. tests/test_sealed.py walks every registered route to prove that nothing reads
around it.

    can(principal, action, record) -> Decision(allow, redact=[fields], reason)

Access needs ALL of:
  1. module     the entity's module (sell / buy; shared entities need none) is one of the
                user's modules (from their groups, as in Maestro-SC);
  2. scope      the record is organisation-wide (empty scope), or the user is on the team of
                its opportunity / sourcing event, or has an organisation-wide role;
  3. clearance  the record's classification is in the user's clearances; ITAR also needs
                us_person, CUI also needs cui_trained.
Administrators manage users but get no automatic access to scoped or sealed content.

Sealed bids: an entity whose definition has "sealed": {"by": <event field>, "fields": [...]}
has those fields, and all its unmapped source columns, redacted for everyone (owner and
administrators included) until its sourcing event is opened by an audited opening after
`opening_at` (open_event). Supplier names and "bid received" stay visible. Any query that
filters, sorts, groups or aggregates on a sealed field only sees records that are unsealed,
so counts and totals cannot leak a price either.

Lists and aggregates count only what the user may see (read_filter), so totals do not leak.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Optional

from .db import get_db
from .models import now

# ---------------------------------------------------------------- classifications

LEVELS = ["Public", "Internal", "Commercially confidential", "CUI", "ITAR"]
DEFAULT_CLASSIFICATION = "Internal"
_ALIASES = {
    "public": "Public", "internal": "Internal", "commerciallyconfidential": "Commercially confidential",
    "confidential": "Commercially confidential", "commercialinconfidence": "Commercially confidential",
    "cui": "CUI", "controlledunclassifiedinformation": "CUI",
    "itar": "ITAR", "itarexportcontrolled": "ITAR", "exportcontrolled": "ITAR", "ear": "ITAR",
}


def normalise(c: Optional[str]) -> str:
    """A classification name in its canonical spelling. Unknown names are refused, never guessed."""
    if c is None or str(c).strip() == "":
        return DEFAULT_CLASSIFICATION
    key = re.sub(r"[^a-z]", "", str(c).lower())
    if key not in _ALIASES:
        raise ValueError(f"Unknown classification {c!r}. Use one of: {', '.join(LEVELS)}")
    return _ALIASES[key]


def rank(c: Optional[str]) -> int:
    return LEVELS.index(normalise(c))


def highest(*cs: Optional[str]) -> str:
    vals = [normalise(c) for c in cs if c]
    return max(vals, key=LEVELS.index) if vals else DEFAULT_CLASSIFICATION


# ---------------------------------------------------------------- who is asking

@dataclass
class Principal:
    username: str
    modules: list = field(default_factory=list)
    clearances: list = field(default_factory=list)
    us_person: bool = False
    cui_trained: bool = False
    org_wide: bool = False
    facilities: list = field(default_factory=list)
    role: str = "USER"
    system: bool = False

    def sees(self, classification: Optional[str]) -> bool:
        c = normalise(classification)
        if c not in self.clearances:
            return False
        if c == "ITAR" and not self.us_person:
            return False
        if c == "CUI" and not self.cui_trained:
            return False
        return True


def _all_modules() -> list[str]:
    from . import auth
    return list(auth.MODULES) + ["admin"]


def principal() -> Principal:
    """The caller. Sign-in off (local development, tests): a local operator cleared for every
    classification with an organisation-wide role. Sealed redaction applies to it as to anyone."""
    from . import auth
    if not auth.enabled():
        return Principal("local (sign-in off)", _all_modules(), list(LEVELS), True, True, True, ["*"], "ADMIN")
    u = auth.CURRENT_USER.get()
    if not u:
        return Principal("anonymous")
    return Principal(u["username"], list(u.get("modules") or []), [normalise(c) for c in u.get("clearances") or []],
                     bool(u.get("us_person")), bool(u.get("cui_trained")), bool(u.get("org_wide")),
                     list(u.get("facilities") or []), u.get("role", "USER"))


def system_principal() -> Principal:
    """For background jobs (governance runs, anchors). Never used to answer a request."""
    return Principal("system", _all_modules(), list(LEVELS), True, True, True, ["*"], "SYSTEM", system=True)


# ---------------------------------------------------------------- entity policy (from the packs)

def entity_def(record_type: str) -> dict:
    from . import registry
    return registry.applied(record_type) or {}


def entity_module(record_type: str) -> Optional[str]:
    return entity_def(record_type).get("module")


def sealed_spec(record_type: str) -> Optional[dict]:
    s = entity_def(record_type).get("sealed")
    return s if s and s.get("by") and s.get("fields") else None


def sealed_types() -> dict[str, dict]:
    from . import registry
    return {n: d["sealed"] for n, d in registry.applied_all().items() if (d.get("sealed") or {}).get("fields")}


# ---------------------------------------------------------------- teams (need-to-know)

SCOPE_KINDS = {"opportunity": "opportunity_id", "sourcing_event": "sourcing_event_id"}


def team_scopes(p: Principal) -> dict[str, set]:
    out = {f: set() for f in SCOPE_KINDS.values()}
    for t in get_db().teams.find({"members.username": p.username}):
        out[SCOPE_KINDS[t["kind"]]].add(t["scope_id"])
    return out


def team_role(p: Principal, kind: str, scope_id: str) -> Optional[str]:
    t = get_db().teams.find_one({"_id": f"{kind}:{scope_id}"})
    m = next((m for m in (t or {}).get("members", []) if m["username"] == p.username), None)
    return m.get("role") if m else None


def set_team(kind: str, scope_id: str, members: list[dict], user: str) -> dict:
    from . import audit
    if kind not in SCOPE_KINDS:
        raise ValueError(f"kind must be one of {', '.join(SCOPE_KINDS)}")
    if not str(scope_id or "").strip():
        raise ValueError("scope_id is required")
    if not (user or "").strip():
        raise ValueError("Say who is changing the team")
    clean = []
    for m in members or []:
        if not (m.get("username") or "").strip():
            raise ValueError("every member needs a username")
        clean.append({"username": m["username"].strip(), "role": (m.get("role") or "member").strip()})
    doc = {"_id": f"{kind}:{scope_id}", "kind": kind, "scope_id": str(scope_id), "members": clean,
           "updated_by": user, "updated_at": now()}
    get_db().teams.replace_one({"_id": doc["_id"]}, doc, upsert=True)
    audit.record("team_set", user, {"kind": kind, "scope_id": scope_id, "members": clean})
    return doc


def teams() -> list[dict]:
    return list(get_db().teams.find({}, {"_id": 0}).sort("scope_id", 1))


# ---------------------------------------------------------------- sealed events

def _event_records(event_id: str) -> list[dict]:
    return list(get_db().records.find({"record_type": "sourcing_event", "sourcing_event_id": event_id,
                                       "layer": {"$nin": ["history", "duplicate"]}}))


def _not_sealed_flag(v: Any) -> bool:
    return str(v).strip().lower() in ("false", "no", "n", "0", "open")


def unsealed_events() -> set:
    """Events whose bids may be read: opened (audited), or explicitly created as not sealed."""
    db = get_db()
    out = {o["_id"] for o in db.sealed_openings.find({}, {"_id": 1})}
    for e in db.records.find({"record_type": "sourcing_event", "layer": {"$nin": ["history", "duplicate"]}},
                             {"sourcing_event_id": 1, "sealed": 1}):
        if e.get("sealed") is not None and _not_sealed_flag(e["sealed"]):
            out.add(e.get("sourcing_event_id"))
    out.discard(None)
    return out


def is_sealed(record: dict, unsealed: Optional[set] = None) -> bool:
    spec = sealed_spec(record.get("record_type") or "")
    if not spec:
        return False
    unsealed = unsealed_events() if unsealed is None else unsealed
    return record.get(spec["by"]) not in unsealed      # no event id: sealed (fail closed)


def openings() -> list[dict]:
    """Sourcing events the caller may see, with their opening state (no bid values)."""
    from datetime import timezone
    p = principal()
    db = get_db()
    done = {o["_id"]: o for o in db.sealed_openings.find({})}
    out, seen = [], set()
    for e in visible(db.records.find(restrict({"record_type": "sourcing_event", "layer": {"$nin": ["history", "duplicate"]}})), p):
        eid = e.get("sourcing_event_id")
        if not eid or eid in seen:
            continue
        seen.add(eid)
        at = e.get("opening_at")
        at_utc = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) if isinstance(at, datetime) else None
        o = done.get(eid)
        not_sealed = e.get("sealed") is not None and _not_sealed_flag(e["sealed"])
        out.append({"sourcing_event_id": eid, "title": e.get("title"), "opening_at": at_utc,
                    "bids": db.records.count_documents({"record_type": "supplier_bid_line", "sourcing_event_id": eid,
                                                        "layer": {"$nin": ["history", "duplicate"]}}),
                    "two_person_opening": str(e.get("two_person_opening") or "").lower() in ("true", "yes", "1"),
                    "state": "not sealed" if not_sealed else "opened" if o else "sealed",
                    "opened_at": o and o["opened_at"], "opened_by": o and o["opened_by"],
                    "can_open_now": bool(not o and not not_sealed and at_utc and now() >= at_utc)})
    return sorted(out, key=lambda x: x["sourcing_event_id"])


def open_event(event_id: str, user: str, second_user: Optional[str] = None) -> dict:
    """The audited opening of a sealed sourcing event (Phase 1 core of section 6.3; the screen,
    late-bid handling and encryption at rest come in Phase 3). Refused before opening_at."""
    from . import audit
    p = principal()
    if not (user or "").strip():
        raise ValueError("Say who is opening the event")
    db = get_db()
    done = db.sealed_openings.find_one({"_id": event_id})
    if done:
        return done
    evs = _event_records(event_id)
    if not evs:
        raise KeyError(event_id)
    ev = max(evs, key=lambda r: r.get("ingested_at") or datetime.min)
    if not can(p, "read", ev).allow:
        raise PermissionError("You have no access to this sourcing event")
    from . import auth
    # an organisation-wide role or admin rights do not make someone an opener (sign-in off: local use)
    if auth.enabled() and team_role(p, "sourcing_event", event_id) != "opener":
        raise PermissionError("Only an authorised opener (team role 'opener' on the event) can open it")
    at = ev.get("opening_at")
    if not isinstance(at, datetime):
        raise ValueError("The event has no opening date and time: it cannot be opened")
    at_n = at.replace(tzinfo=None) if at.tzinfo else at
    if now().replace(tzinfo=None) < at_n:
        raise ValueError(f"Bids stay sealed until the opening at {at.isoformat()}")
    if str(ev.get("two_person_opening") or "").lower() in ("true", "yes", "1") and not (second_user or "").strip():
        raise ValueError("This event needs a second person to open it")
    bids = [str(b.get("supplier_bid_id")) for b in db.records.find(
        {"record_type": "supplier_bid", "sourcing_event_id": event_id}, {"supplier_bid_id": 1})]
    doc = {"_id": event_id, "opened_at": now(), "opened_by": [x for x in (user, second_user) if x],
           "account": p.username, "opening_at": at, "bids": bids}
    db.sealed_openings.insert_one(doc)
    audit.record("sealed_opening", user, {"sourcing_event_id": event_id, "opened_by": doc["opened_by"],
                                          "opening_at": at, "bids": bids})
    return doc


# ---------------------------------------------------------------- the decision

@dataclass
class Decision:
    allow: bool
    redact: list = field(default_factory=list)
    reason: str = ""


def _scope_ok(p: Principal, scope: Optional[dict], scopes: Optional[dict] = None) -> bool:
    scope = {k: v for k, v in (scope or {}).items() if v not in (None, "")}
    if not scope or p.org_wide:
        return True
    scopes = scopes if scopes is not None else team_scopes(p)
    return any(v in scopes.get(k, set()) for k, v in scope.items())


def can(p: Principal, action: str, record: dict, *, unsealed: Optional[set] = None,
        scopes: Optional[dict] = None) -> Decision:
    rt = record.get("record_type") or ""
    mod = entity_module(rt)
    if mod and mod not in p.modules:
        return Decision(False, reason=f"no access to the {mod} module")
    if not p.sees(record.get("classification")):
        return Decision(False, reason=f"not cleared for {normalise(record.get('classification'))}")
    if not _scope_ok(p, record.get("scope"), scopes):
        return Decision(False, reason="not on the team for this opportunity or sourcing event")
    if action == "read" and is_sealed(record, unsealed):
        spec = sealed_spec(rt)
        return Decision(True, redact=list(spec["fields"]) + ["attributes"],
                        reason=f"sealed until sourcing event {record.get(spec['by'])} is opened")
    return Decision(True)


def read_filter(p: Principal) -> dict:
    """Mongo filter: only records this principal may see (module, clearance, scope)."""
    allowed = [c for c in LEVELS if p.sees(c)]
    cls = allowed + ([None] if DEFAULT_CLASSIFICATION in allowed else [])
    parts: list[dict] = [{"classification": {"$in": cls}}]
    from . import registry
    denied = [n for n, d in registry.applied_all().items() if d.get("module") and d["module"] not in p.modules]
    if denied:
        parts.append({"record_type": {"$nin": denied}})
    if not p.org_wide:
        s = team_scopes(p)
        parts.append({"$or": [{"scope.opportunity_id": {"$in": [None, ""]}, "scope.sourcing_event_id": {"$in": [None, ""]}},
                              {"scope.opportunity_id": {"$in": sorted(s["opportunity_id"])}},
                              {"scope.sourcing_event_id": {"$in": sorted(s["sourcing_event_id"])}}]})
    return {"$and": parts}


def restrict(query: dict, p: Optional[Principal] = None) -> dict:
    return {"$and": [query, read_filter(p or principal())]}


def sealed_query_guard(record_type: str, referenced: Iterable[str]) -> Optional[dict]:
    """A query that touches a sealed field (or an unmapped column) only sees unsealed records."""
    spec = sealed_spec(record_type)
    if not spec:
        return None
    ref = set(referenced)
    if ref & set(spec["fields"]) or any(r.startswith("ext.") or r.startswith("attributes") for r in ref):
        return {spec["by"]: {"$in": sorted(unsealed_events())}}
    return None


def redact_record(r: dict, d: Decision) -> dict:
    """Copy of a raw Mongo record with redacted fields set to None and attributes emptied."""
    if not d.redact:
        return r
    out = dict(r)
    for f in d.redact:
        if f == "attributes":
            out["attributes"] = {}
        elif f in out:
            out[f] = None
    out.pop("cleaning", None)
    if out.get("trust"):
        out["trust"] = {**out["trust"], "issues": scrub_issues(out["trust"].get("issues"), d.redact)}
    out["_redacted"] = {"fields": [f for f in d.redact if f != "attributes"], "unmapped_columns": True, "reason": d.reason}
    return out


def scrub_issues(issues: Optional[list], fields: list[str]) -> list:
    out = []
    for i in issues or []:
        if any(f in (i.get("detail") or "") for f in fields if f != "attributes"):
            i = {**i, "detail": "a sealed value fails this rule (shown after the opening)"}
        out.append(i)
    return out


def visible(records: Iterable[dict], p: Optional[Principal] = None) -> list[dict]:
    """Filter + redact a list of raw records for this principal."""
    p = p or principal()
    unsealed, scopes = unsealed_events(), team_scopes(p)
    out = []
    for r in records:
        d = can(p, "read", r, unsealed=unsealed, scopes=scopes)
        if d.allow:
            out.append(redact_record(r, d))
    return out


# ---------------------------------------------------------------- Bronze, staging and documents

def batch_rows_visible(meta: dict, record_type: Optional[str], record_events: Iterable[str],
                       p: Optional[Principal] = None) -> Decision:
    """May this principal see the source rows of a Bronze table or a staged object?

    meta carries the batch's data_classification, scope and seal (a sourcing_event_id). Rows of
    a sealed batch, or of an entity with sealed fields, stay hidden until every event they
    belong to is opened: before mapping nobody knows which column holds the price."""
    p = p or principal()
    if not p.sees(meta.get("data_classification")):
        return Decision(False, reason=f"not cleared for {normalise(meta.get('data_classification'))}")
    if not _scope_ok(p, meta.get("scope")):
        return Decision(False, reason="not on the team for this opportunity or sourcing event")
    unsealed = unsealed_events()
    events = set(x for x in record_events if x)
    if meta.get("seal"):
        events.add(meta["seal"])
    if (meta.get("seal") or sealed_spec(record_type or "")) and (not events or not events <= unsealed):
        return Decision(False, reason="sealed bid: source rows are hidden until the sourcing event is opened")
    return Decision(True)


def document_decision(doc: dict, p: Optional[Principal] = None) -> Decision:
    """A document received under several scopes may be read by a member of any of them; one
    received as part of a sealed response stays closed until every such event is opened."""
    p = p or principal()
    if not p.sees(doc.get("classification")):
        return Decision(False, reason=f"not cleared for {normalise(doc.get('classification'))}")
    scopes = doc.get("scopes") or []
    if scopes and not any(_scope_ok(p, s) for s in scopes):
        return Decision(False, reason="not on the team for this opportunity or sourcing event")
    seals = set(doc.get("seals") or [])
    if seals and not seals <= unsealed_events():
        return Decision(False, reason="sealed bid document: available after the sourcing event is opened")
    return Decision(True)


def visibility_summary(p: Optional[Principal] = None, is_admin: bool = False) -> dict:
    """What the caller may see and, for an administrator only, how many records are hidden from them and why
    (clearance, team, module). Non-administrators get only their own access: never whether hidden data exists."""
    from .db import get_db
    p = p or principal()
    out = {"clearances": [c for c in LEVELS if p.sees(c)], "org_wide": p.org_wide, "modules": list(p.modules),
           "cui_trained": p.cui_trained, "us_person": p.us_person,
           "teams": {k: sorted(v) for k, v in team_scopes(p).items()}}
    if not is_admin:
        return out
    hidden = {"total": 0, "clearance": {}, "team": 0, "module": 0}
    scopes = team_scopes(p)
    q = {"layer": {"$nin": ["history", "duplicate"]}}
    for r in get_db().records.find(q, {"record_type": 1, "classification": 1, "scope": 1}):
        d = can(p, "read", r, scopes=scopes)
        if d.allow:
            continue
        hidden["total"] += 1
        if d.reason.startswith("not cleared"):
            c = normalise(r.get("classification"))
            hidden["clearance"][c] = hidden["clearance"].get(c, 0) + 1
        elif d.reason.startswith("not on the team"):
            hidden["team"] += 1
        else:
            hidden["module"] += 1
    out["hidden"] = hidden
    return out
