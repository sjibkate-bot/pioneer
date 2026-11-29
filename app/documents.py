"""Documents: every received file, stored once by its SHA-256 (DESIGN.md sections 3.1, 4, 5).

Phase 1 part: file -> hash -> object store (app/storage.py) -> `documents` entry with its
classification, need-to-know scopes and seals, plus a `bronze_files` entry per receipt. Bronze
holds the hash and the storage URI, never the bytes. The same bytes received twice are one
document: its classification is raised to the highest it was received with (and the file moves
to the restricted store if that is CUI / ITAR); scopes and seals accumulate.

Text extraction, page maps, versions and amendments (documents.py in the design) come in
Phase 2.
"""
import mimetypes
from typing import Optional

from . import access, audit, storage
from .db import get_db
from .models import now


def register(filename: str, data: bytes, source_id: str) -> dict:
    """Store a received file and record it. Uses the load context for classification/scope/seal."""
    from .pipeline import load_context
    ctx = load_context()
    cls = access.normalise(ctx.get("data_classification"))
    scope = {k: v for k, v in (ctx.get("scope") or {}).items() if v}
    seal = ctx.get("seal")
    db = get_db()
    digest = storage.sha256(data)
    cur = db.documents.find_one({"sha256": digest})
    new_cls = access.highest(cls, (cur or {}).get("classification"))
    put = storage.put(data, new_cls)
    if cur:
        upd = {"classification": new_cls, "storage_uri": put["uri"], "restricted": put["restricted"], "last_received_at": now()}
        add = {}
        if scope and scope not in cur.get("scopes", []):
            add["scopes"] = scope
        if seal and seal not in cur.get("seals", []):
            add["seals"] = seal
        db.documents.update_one({"_id": cur["_id"]}, {"$set": upd, **({"$push": add} if add else {})})
        if new_cls != cur.get("classification"):
            audit.record("document_reclassified", "system", {"sha256": digest, "from": cur.get("classification"), "to": new_cls,
                                                             "reason": "received again with a higher classification"})
    else:
        db.documents.insert_one({
            "sha256": digest, "filename": filename, "mime": mimetypes.guess_type(filename)[0] or "application/octet-stream",
            "size": len(data), "storage_uri": put["uri"], "restricted": put["restricted"], "backend": put["backend"],
            "classification": new_cls, "scopes": [scope] if scope else [], "seals": [seal] if seal else [],
            "version": 1, "supersedes": None, "page_count": None, "text_status": "pending",
            "received_at": now(), "last_received_at": now(), "source_id": source_id})
        audit.record("document_received", "system", {"sha256": digest, "filename": filename, "classification": new_cls,
                                                     "size": len(data), "sealed": bool(seal)})
    db.bronze_files.insert_one({"sha256": digest, "filename": filename, "source_id": source_id, "size": len(data),
                                "received_at": now(), "storage_uri": put["uri"], "classification": new_cls})
    return {"sha256": digest, "size": len(data), "classification": new_cls, "duplicate": bool(cur)}


def _view(d: dict, dec) -> dict:
    out = {k: d.get(k) for k in ("sha256", "filename", "mime", "size", "classification", "scopes", "version",
                                 "supersedes", "page_count", "text_status", "received_at", "last_received_at", "source_id")}
    out["sealed"] = bool(d.get("seals")) and not set(d["seals"]) <= access.unsealed_events()
    out["content_available"] = dec.allow
    if not dec.allow:
        out["withheld"] = dec.reason
    return out


def listing(limit: int = 200) -> list[dict]:
    """Documents the caller may know about: a document above their clearance or outside their teams
    is not listed. A sealed supplier document is listed (its arrival is visible) without content."""
    p = access.principal()
    out = []
    for d in get_db().documents.find({}).sort("received_at", -1).limit(limit):
        dec = access.document_decision(d, p)
        if dec.allow or (d.get("seals") and access.document_decision({**d, "seals": []}, p).allow):
            out.append(_view(d, dec))
    return out


def get(sha256: str) -> dict:
    d = get_db().documents.find_one({"sha256": sha256})
    if not d:
        raise KeyError(sha256)
    p = access.principal()
    dec = access.document_decision(d, p)
    if not dec.allow and not (d.get("seals") and access.document_decision({**d, "seals": []}, p).allow):
        raise KeyError(sha256)       # not allowed: indistinguishable from not found
    return _view(d, dec)


def content(sha256: str) -> tuple[bytes, dict]:
    d = get_db().documents.find_one({"sha256": sha256})
    if not d:
        raise KeyError(sha256)
    dec = access.document_decision(d)
    if not dec.allow:
        raise PermissionError(dec.reason)
    audit.record("document_read", access.principal().username, {"sha256": sha256, "classification": d.get("classification")})
    return storage.get(sha256), d


def by_hash(sha256: str) -> Optional[dict]:
    return get_db().documents.find_one({"sha256": sha256}, {"_id": 0})
