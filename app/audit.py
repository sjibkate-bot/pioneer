"""Tamper-evident audit log (DESIGN.md section 6.4).

Every entry stores `seq` (1, 2, 3 ...), `prev_hash` (the hash of entry seq-1, or 64 zeros for
the first) and `hash = sha256(prev_hash + canonical JSON of the entry)`. Changing, removing or
inserting an entry breaks the chain from that point; `verify()` walks it and reports the first
break.

Rewriting the whole chain consistently is caught by *anchors*: the head (seq + hash) is written
once a day to object storage (`audit-anchors/<date>.json`, a retention-locked GCS bucket in
production). `verify()` checks that every anchored entry still has the anchored hash.

Every governance.audit() call in the copied Maestro code goes through record().
"""
import hashlib
import json
import logging
import os
import threading
import time
from datetime import date, datetime, timezone
from typing import Any, Optional

from pymongo.errors import DuplicateKeyError

from .db import get_db

log = logging.getLogger(__name__)
GENESIS = "0" * 64
HASHED = ("seq", "at", "action", "user", "account", "detail")
_lock = threading.Lock()


def _canonical(v: Any) -> Any:
    """JSON-safe copy whose serialisation is stable (what is stored is exactly what is hashed)."""
    return json.loads(json.dumps(v, default=_default, sort_keys=True))


def _default(v):
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, (set, frozenset)):
        return sorted(str(x) for x in v)
    return str(v)


def entry_hash(prev_hash: str, entry: dict) -> str:
    body = json.dumps({k: entry.get(k) for k in HASHED}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((prev_hash + body).encode()).hexdigest()


def _account() -> Optional[str]:
    try:
        from .auth import CURRENT_USER
        u = CURRENT_USER.get()
        return u["username"] if u else None
    except Exception:
        return None


def record(action: str, user: str, detail: Optional[dict] = None) -> dict:
    """Append one entry to the chain. Safe across workers: seq is unique, a clash retries."""
    db = get_db()
    with _lock:
        for _ in range(50):
            last = db.audit.find_one({}, sort=[("seq", -1)])
            seq = (last["seq"] + 1) if last else 1
            entry = {"seq": seq, "at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                     "action": str(action), "user": str(user or ""), "account": _account(),
                     "detail": _canonical(detail or {})}
            entry["prev_hash"] = last["hash"] if last else GENESIS
            entry["hash"] = entry_hash(entry["prev_hash"], entry)
            try:
                db.audit.insert_one(dict(entry))
                return entry
            except DuplicateKeyError:
                time.sleep(0.01)
    raise RuntimeError("Could not append to the audit log")


def entries(limit: int = 100, before: Optional[int] = None) -> list[dict]:
    q = {"seq": {"$lt": before}} if before else {}
    return list(get_db().audit.find(q, {"_id": 0}).sort("seq", -1).limit(limit))


def verify() -> dict:
    """Walk the chain from the first entry. Reports the first break, if any, and checks anchors."""
    db = get_db()
    expected_seq, prev, n, head = 1, GENESIS, 0, None
    hashes: dict[int, str] = {}
    for e in db.audit.find({}, {"_id": 0}).sort("seq", 1):
        problem = None
        if e.get("seq") != expected_seq:
            problem = f"entry {expected_seq} is missing (next entry found is {e.get('seq')})"
        elif e.get("prev_hash") != prev:
            problem = "prev_hash does not match the hash of the entry before it"
        elif entry_hash(prev, e) != e.get("hash"):
            problem = "content does not match its hash: the entry was edited"
        if problem:
            return {"ok": False, "entries": n, "first_break": {"seq": e.get("seq"), "expected_seq": expected_seq,
                                                               "action": e.get("action"), "at": e.get("at"),
                                                               "problem": problem},
                    "anchors": _check_anchors(hashes, complete=False)}
        hashes[e["seq"]] = e["hash"]
        prev, expected_seq, n, head = e["hash"], expected_seq + 1, n + 1, e
    anchors = _check_anchors(hashes, complete=True)
    ok = all(a["ok"] for a in anchors)
    out = {"ok": ok, "entries": n, "first_break": None,
           "head": {"seq": head["seq"], "hash": head["hash"], "at": head["at"]} if head else None, "anchors": anchors}
    if not ok:
        bad = next(a for a in anchors if not a["ok"])
        out["first_break"] = {"seq": bad["seq"], "problem": bad["problem"]}
    return out


# ---------------------------------------------------------------- anchors

ANCHOR_PREFIX = "audit-anchors/"


def anchor(day: Optional[date] = None) -> Optional[dict]:
    """Write the current head to object storage (once per day; a second call the same day is a no-op)."""
    from . import storage
    head = get_db().audit.find_one({}, sort=[("seq", -1)])
    if not head:
        return None
    day = day or datetime.now(timezone.utc).date()
    name = f"{ANCHOR_PREFIX}{day.isoformat()}.json"
    if storage.backend().exists_named(name):
        return json.loads(storage.backend().get_named(name))
    doc = {"date": day.isoformat(), "seq": head["seq"], "hash": head["hash"], "written_at": datetime.now(timezone.utc).isoformat()}
    storage.backend().put_named(name, json.dumps(doc).encode(), retention=True)
    return doc


def _check_anchors(hashes: dict[int, str], complete: bool) -> list[dict]:
    from . import storage
    out = []
    try:
        names = storage.backend().list_named(ANCHOR_PREFIX)
    except Exception as e:  # storage unreachable: report, don't hide
        return [{"name": None, "ok": False, "seq": None, "problem": f"anchors could not be read: {e}"}]
    for name in sorted(names):
        try:
            a = json.loads(storage.backend().get_named(name))
        except Exception as e:
            out.append({"name": name, "ok": False, "seq": None, "problem": f"unreadable anchor: {e}"})
            continue
        got = hashes.get(a["seq"])
        if got is None and not complete:
            continue   # chain already broken earlier; nothing more to say
        ok = got == a["hash"]
        out.append({"name": name, "date": a.get("date"), "seq": a["seq"], "ok": ok,
                    "problem": None if ok else ("anchored entry no longer exists" if got is None
                                                else "the chain was rewritten: anchored hash differs")})
    return out


_thread: Optional[threading.Thread] = None


def start_anchoring() -> None:
    """Anchor the head once a day (AUDIT_ANCHOR_ENABLED, default true)."""
    global _thread
    if os.getenv("AUDIT_ANCHOR_ENABLED", "true").lower() != "true" or (_thread and _thread.is_alive()):
        return

    def loop():
        while True:
            try:
                anchor()
            except Exception as e:
                log.warning("audit anchor failed: %s", e)
            time.sleep(3600)

    _thread = threading.Thread(target=loop, name="audit-anchor", daemon=True)
    _thread.start()
