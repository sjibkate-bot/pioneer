"""Shared test helpers: a clean database with the always-on pack, and small loaders."""
import csv
import io
import logging
from datetime import datetime, timedelta, timezone

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)


def wipe():
    from app import packs, registry
    from app.ai import provider as provider_mod
    from app.db import get_db
    db = get_db()
    for name in list(db.list_collection_names()):
        db[name].delete_many({})
    registry.load()
    packs.ensure_core()
    registry.load()
    provider_mod.get_provider.cache_clear()


def csv_bytes(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()


def upload(client, name, rows, record_type=None, classification="Internal", opportunity_id=None, sourcing_event_id=None,
           supplier_responses=False):
    data = {"classification": classification}
    if record_type:
        data["record_type"] = record_type
    if opportunity_id:
        data["opportunity_id"] = opportunity_id
    if sourcing_event_id:
        data["sourcing_event_id"] = sourcing_event_id
    if supplier_responses:
        data["supplier_responses"] = "true"
    r = client.post("/api/ingest/file", files={"file": (name, csv_bytes(rows))}, data=data)
    assert r.status_code == 200, r.text
    return r.json()["batches"]


def iso(days: float = 0, hours: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days, hours=hours)).isoformat()
