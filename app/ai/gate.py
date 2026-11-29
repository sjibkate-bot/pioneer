"""AI classification gate and AI call log (DESIGN.md section 6.5).

Before any call to an external model, `check()` decides from the classification of what is in
the prompt:

* CUI and ITAR / export-controlled content NEVER goes to an external model. The call is refused
  and the caller falls back to the rules-only path.
* Which other classifications may go out is a per-pack setting ("ai": {"external_allowed": [...]}
  in a pack JSON); the default is Public and Internal only.
* Content from a sealed sourcing event never goes out before the opening.
* The classification must be known. Callers set it for the data they are working on with
  `classified(...)`; a call made with no classification is refused (fail closed).
* Independently of the label, the text itself is scanned for CUI / ITAR / export-control
  markings, so a mislabelled document is still stopped.

Every call is logged in `ai_calls`: who, purpose, model, classification, the full payload sent
and the response, stored at the payload's classification (the log is read through access.py).
A refused call is logged with its reason and the payload's size and hash, not the payload.
"""
import contextlib
import contextvars
import hashlib
import json
import re
from typing import Any, Iterator, Optional

from ..db import get_db
from ..models import now

NEVER_EXTERNAL = {"CUI", "ITAR"}
DEFAULT_EXTERNAL = ["Public", "Internal"]

# classification of the data the current request / ingestion is working on; None = unknown
PAYLOAD_CLASSIFICATION: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("ai_payload_classification", default=None)
PAYLOAD_SEALED: contextvars.ContextVar[bool] = contextvars.ContextVar("ai_payload_sealed", default=False)

# markings that mean CUI or export-controlled content whatever the label says
MARKINGS = [
    (re.compile(r"\bCUI\b"), "CUI marking"),
    (re.compile(r"controlled\s+unclassified\s+information", re.I), "CUI marking"),
    (re.compile(r"\bITAR\b"), "ITAR marking"),
    (re.compile(r"international\s+traffic\s+in\s+arms", re.I), "ITAR marking"),
    (re.compile(r"\bexport[\s-]+controlled\b", re.I), "export-control marking"),
    (re.compile(r"\b22\s*C\.?F\.?R\.?\s*(part\s*)?12[0-9]", re.I), "ITAR (22 CFR 120-130) reference"),
    (re.compile(r"\bECCN\s*[:#]?\s*[0-9][A-E][0-9]{3}", re.I), "export-control (ECCN) marking"),
    (re.compile(r"\bdistribution\s+statement\s+[B-F]\b", re.I), "controlled distribution statement"),
]


class AIError(RuntimeError):
    """An AI call failed or was not made. Callers fall back to the rules-only path."""


class AIRefused(AIError):
    """The gate refused the call. Callers treat it like an AI failure and use the rules path."""


@contextlib.contextmanager
def classified(classification: Optional[str], sealed: bool = False) -> Iterator[None]:
    """Declare the classification of the data the code inside works on (for the AI gate)."""
    from ..access import normalise
    t1 = PAYLOAD_CLASSIFICATION.set(normalise(classification) if classification else None)
    t2 = PAYLOAD_SEALED.set(bool(sealed) or PAYLOAD_SEALED.get())
    try:
        yield
    finally:
        PAYLOAD_CLASSIFICATION.reset(t1)
        PAYLOAD_SEALED.reset(t2)


def external_allowed() -> list[str]:
    """Classifications that may go to an external model: the pack settings, never CUI/ITAR."""
    from .. import packs
    from ..access import LEVELS, normalise
    allowed = set(DEFAULT_EXTERNAL)
    for setting in packs.ai_settings():
        allowed |= {normalise(c) for c in setting.get("external_allowed", [])}
    return [c for c in LEVELS if c in allowed and c not in NEVER_EXTERNAL]


def _text_of(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    parts = []

    def walk(v):
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, dict):
            if v.get("type") == "document":     # PDF bytes: the label decides; text is scanned when extracted
                return
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif v is not None:
            parts.append(str(v))
    walk(payload)
    return "\n".join(parts)


def markings(text: str) -> list[str]:
    return sorted({why for rx, why in MARKINGS if rx.search(text or "")})


def check(payload: Any, classification: Optional[str] = None, sealed: Optional[bool] = None) -> dict:
    """{"allowed": bool, "classification": str|None, "reason": str}. Does not log."""
    from ..access import normalise
    c = classification if classification is not None else PAYLOAD_CLASSIFICATION.get()
    sealed = PAYLOAD_SEALED.get() if sealed is None else sealed
    try:
        c = normalise(c) if c else None
    except ValueError as e:
        return {"allowed": False, "classification": None, "reason": str(e)}
    found = markings(_text_of(payload))
    if c in NEVER_EXTERNAL:
        return {"allowed": False, "classification": c, "reason": f"{c} content never goes to an external AI model"}
    if found:   # the marking wins over the label: log it at the marking's level
        marked = "ITAR" if any(("ITAR" in f or "export" in f) for f in found) else "CUI"
        return {"allowed": False, "classification": marked,
                "reason": "content carries " + ", ".join(found) + ": never sent to an external AI model"}
    if sealed:
        return {"allowed": False, "classification": c, "reason": "sealed bid content stays inside until the opening"}
    if c is None:
        return {"allowed": False, "classification": None, "reason": "classification of the content is unknown"}
    if c not in external_allowed():
        return {"allowed": False, "classification": c,
                "reason": f"{c} content may not go to an external AI model (allowed: {', '.join(external_allowed())})"}
    return {"allowed": True, "classification": c, "reason": "allowed"}


def _who() -> str:
    try:
        from ..auth import CURRENT_USER, enabled
        u = CURRENT_USER.get()
        return u["username"] if u else ("local (sign-in off)" if not enabled() else "system")
    except Exception:
        return "system"


def _digest(payload: Any) -> tuple[str, int]:
    s = json.dumps(payload, default=str, sort_keys=True)
    return hashlib.sha256(s.encode()).hexdigest(), len(s)


def guard(purpose: str, model: str, payload: Any, system: str = "", data: Any = None) -> str:
    """Check, then log. Returns the log id; raises AIRefused (logged) if the call may not go out.

    `data` is the part of the payload that comes from the organisation's data (rows, document
    text, question context); it is what the marking scan reads. Our own instructions and the
    entity catalogue are not scanned. Without `data`, the whole payload is scanned."""
    verdict = check(payload if data is None else data)
    digest, size = _digest(payload)
    doc = {"at": now(), "user": _who(), "purpose": purpose, "model": model,
           "classification": verdict["classification"] or "CUI",   # unknown is stored as restrictively as possible
           "status": "SENT" if verdict["allowed"] else "REFUSED", "reason": verdict["reason"],
           "payload_sha256": digest, "payload_chars": size}
    if verdict["allowed"]:
        doc.update(system=system, payload=json.loads(json.dumps(payload, default=_short)))
    res = get_db().ai_calls.insert_one(doc)
    if not verdict["allowed"]:
        from .. import audit
        audit.record("ai_call_refused", doc["user"], {"purpose": purpose, "model": model,
                                                      "classification": doc["classification"], "reason": verdict["reason"]})
        raise AIRefused(f"AI call refused by the classification gate: {verdict['reason']}")
    return str(res.inserted_id)


def _short(v):
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    return str(v)


def log_response(call_id: str, response: Any = None, error: Optional[str] = None) -> None:
    from bson import ObjectId
    upd = {"responded_at": now()}
    if error is not None:
        upd.update(status="FAILED", error=error)
    else:
        upd["response"] = json.loads(json.dumps(response, default=str))
    get_db().ai_calls.update_one({"_id": ObjectId(call_id)}, {"$set": upd})


def calls(limit: int = 100) -> list[dict]:
    """The AI call log as the caller may see it: payloads above their clearance are withheld."""
    from ..access import principal
    p = principal()
    out = []
    for d in get_db().ai_calls.find({}).sort("at", -1).limit(limit):
        d["id"] = str(d.pop("_id"))
        if not p.sees(d.get("classification")):
            for k in ("system", "payload", "response"):
                d.pop(k, None)
            d["withheld"] = f"payload and response are {d.get('classification')}: not in your clearances"
        out.append(d)
    return out
