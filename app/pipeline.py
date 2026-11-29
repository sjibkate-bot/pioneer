"""Ingestion pipeline: raw payload -> AI mapping/extraction -> canonical records -> MongoDB.

Pioneer additions: every stored record carries classification, scope, version, lineage and
retention (DESIGN.md section 3). They come from the load context (what the person uploading
declared for the batch: classification, opportunity / sourcing event scope, seal) and from the
entity's own policy in its pack (scope_field). A record's classification is the highest of the
batch's and any it already had.
"""
import contextvars
import hashlib
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

import pandas as pd

from .ai.claude import AIError
from .ai.provider import RuleBasedProvider, get_provider
from .db import get_db
from .models import DATE_FIELDS, ENTITIES, NUMERIC_FIELDS, MappingResult, now

log = logging.getLogger(__name__)
SAMPLE_ROWS = 8

# what the person loading the data declared: {"data_classification", "scope", "seal", "document"}
LOAD: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("load_context", default=None)


def load_context() -> dict:
    return dict(LOAD.get() or {})


def _clean(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.to_pydatetime()
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):  # numpy scalar
        try:
            return v.item()
        except Exception:
            pass
    return v


def to_number(v: Any) -> Optional[float]:
    v = _clean(v)
    if v is None:
        return None
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("$", "").replace("€", "").replace("%", "")
    s = s.split()[0] if s.split() else s  # "12.4 hrs" -> "12.4"
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        return float(s)
    except ValueError:
        return None


def to_date(v: Any) -> Optional[datetime]:
    v = _clean(v)
    if v is None:
        return None
    if isinstance(v, datetime):
        return v if v.year > 1900 else None  # Excel's 1899-12-29 "empty date"
    if hasattr(v, "year") and hasattr(v, "month") and hasattr(v, "day"):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, (int, float)) and v > 1e9:  # epoch seconds / ms
        return datetime.fromtimestamp(v / 1000 if v > 1e12 else v, tz=timezone.utc)
    try:
        ts = pd.to_datetime(str(v), errors="coerce")
    except Exception:
        return None
    return None if pd.isna(ts) else ts.to_pydatetime()


def coerce(field: str, val: Any) -> Any:
    if field in NUMERIC_FIELDS:
        return to_number(val)
    if field in DATE_FIELDS:
        return to_date(val)
    val = _clean(val)
    return None if val is None else str(val)


def build_record(record_type: str, source_id: str, source_type: str,
                 fields: dict, attributes: Optional[dict] = None) -> dict:
    rec = {"record_type": record_type, "source_id": source_id, "source_type": source_type,
           "attributes": attributes or {}, "ingested_at": now()}
    cleaning = []
    for f, v in fields.items():
        rec[f] = coerce(f, v)
        raw = _clean(v)
        if rec[f] is None and raw is not None:
            cleaning.append({"field": f, "raw": str(raw)[:80],
                             "issue": "not a number" if f in NUMERIC_FIELDS else "not a date"})
        elif f in DATE_FIELDS and raw is not None and not isinstance(raw, datetime):
            cleaning.append({"field": f, "raw": str(raw)[:80], "issue": "date standardised"})
    if cleaning:
        rec["cleaning"] = cleaning
    return rec


def fingerprint(columns: Iterable[str]) -> str:
    key = "|".join(sorted(str(c).strip().lower() for c in columns))
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def get_mapping(columns: list[str], sample: list[dict], record_type_hint: Optional[str] = None,
                context: str = "") -> MappingResult:
    """Return a column mapping, from cache if this table layout was seen before."""
    db = get_db()
    fp = fingerprint(columns) + (f":{record_type_hint}" if record_type_hint else "")
    cached = db.mappings.find_one({"fingerprint": fp})
    if cached:
        return MappingResult.model_validate(cached["mapping"])

    provider = get_provider()
    try:
        mapping = provider.map_columns(columns, sample, context)
        used = provider.name
    except AIError as e:
        log.warning("AI mapping failed, using rules: %s", e)
        mapping = RuleBasedProvider().map_columns(columns, sample, context)
        used = "rules"
    if record_type_hint and record_type_hint != mapping.record_type:
        # Re-map onto the type the user asked for.
        from .ai.provider import _map_for
        mapping = MappingResult(record_type=record_type_hint,
                                mappings=_map_for(record_type_hint, columns),
                                notes=f"Type forced to {record_type_hint}")
    db.mappings.update_one(
        {"fingerprint": fp},
        {"$set": {"fingerprint": fp, "columns": columns, "mapping": mapping.model_dump(mode="json"),
                  "provider": used, "created_at": now()}},
        upsert=True)
    return mapping


def _row_to_record(row: dict, mapping: MappingResult, source_id: str, source_type: str) -> dict:
    by_col = {m.source_column: m.canonical_field for m in mapping.mappings}
    fields, attrs = {}, {}
    for col, val in row.items():
        field = by_col.get(col)
        val = _clean(val)
        if field:
            fields[field] = val
        elif val is not None:
            attrs[str(col)] = val if isinstance(val, (int, float, bool, str, datetime)) else str(val)
    return build_record(mapping.record_type, source_id, source_type, fields, attrs)


def _govern_fields(records: list[dict], meta: dict, batch_id: str, raw: Any) -> None:
    """classification, scope, version, lineage, retention on every record (DESIGN.md section 3)."""
    from . import access, registry
    cls = access.normalise(meta.get("data_classification"))
    batch_scope = {k: v for k, v in (meta.get("scope") or {}).items() if v}
    doc = meta.get("document") or {}
    for i, r in enumerate(records):
        defn = registry.applied(r["record_type"]) or {}
        r["classification"] = access.highest(cls, r.get("classification"))
        scope = dict(batch_scope)
        for kind, fld in (defn.get("scope_field") or {}).items():
            if r.get(fld) not in (None, ""):
                scope[kind] = str(r[fld])
        r["scope"] = scope
        if not isinstance(r.get("version"), (int, float)):
            r["version"] = 1
        r.setdefault("supersedes", None)
        lin = [{"entity": "bronze_table", "id": batch_id, "version": None,
                "locator": f"row {i + 1}" if isinstance(raw, list) else (meta.get("sheet") or meta.get("page") or "document")}]
        if doc.get("sha256"):
            lin.append({"entity": "document", "id": doc["sha256"], "version": None,
                        "locator": " · ".join(str(x) for x in (meta.get("sheet"), meta.get("page") and f"page {meta['page']}") if x) or None})
        r["lineage"] = lin
        r.setdefault("retention", {"rule": meta.get("retention_rule"), "dispose_after": None})


def store(records: list[dict], raw: Any, source_id: str, source_type: str, meta: dict,
          replace_keys: Optional[list[dict]] = None) -> dict:
    """Persist a batch. `replace_keys` deletes older versions first (for snapshot-style sources)."""
    db = get_db()
    meta = {**load_context(), **meta}
    from . import access
    meta["data_classification"] = access.normalise(meta.get("data_classification"))
    batch_id = uuid.uuid4().hex
    payload_hash = hashlib.sha256(repr(raw).encode()).hexdigest()
    rows_received = len(raw) if isinstance(raw, list) else len(records)
    gate1 = meta.pop("gate1", None) or {"status": "pass", "checks": ["parsed", "schema recognised"]}
    blocked = gate1["status"] == "blocked"
    db.raw.insert_one({"batch_id": batch_id, "source_id": source_id, "source_type": source_type,
                       "meta": meta, "payload": raw, "payload_sha256": payload_hash,
                       "rows_received": rows_received, "records_stored": 0 if blocked else len(records),
                       "gate1": gate1, "received_at": now()})
    if blocked:
        records = []
    for q in replace_keys or []:
        db.records.delete_many(q)
    _govern_fields(records, meta, batch_id, raw)
    for i, r in enumerate(records):
        r["batch_id"] = batch_id
        r["row_hash"] = hashlib.sha256(f"{payload_hash}:{i}".encode()).hexdigest()[:16]
        if isinstance(raw, list):
            r["row_index"] = i
    if records:
        db.records.insert_many(records)
    db.sources.update_one({"_id": source_id},
                          {"$set": {"last_ingested_at": now(), "source_type": source_type},
                           "$inc": {"record_count": len(records)}}, upsert=True)
    if records:
        from . import governance
        governance.run({r["record_type"] for r in records})
    out = {"batch_id": batch_id, "records": len(records),
           **{k: v for k, v in meta.items() if k not in ("document", "scope")}}
    if blocked:
        out.update({"blocked": rows_received, "note": f"blocked at Gate 1: {gate1['reason']}"})
    return out


def ingest_rows(rows: list[dict], *, source_id: str, source_type: str,
                record_type_hint: Optional[str] = None, meta: Optional[dict] = None,
                context: str = "") -> dict:
    rows = [{str(k): _clean(v) for k, v in r.items()} for r in rows]
    rows = [r for r in rows if any(v is not None for v in r.values())]
    if not rows:
        return store([], [], source_id, source_type, {**(meta or {}), "note": "no rows"})
    columns = list(dict.fromkeys(c for r in rows for c in r))
    from . import studio
    if studio.STAGING.get() is not None:      # ingestion batch: stage for Mapping Studio
        return studio.stage_rows(rows, columns, source_id=source_id, source_type=source_type,
                                 meta=dict(meta or {}), context=context, record_type_hint=record_type_hint)
    prof = None if record_type_hint else studio.active_profile(fingerprint(columns))
    if prof:                                   # a person approved this layout: use their decisions
        fields = [{"name": c, **prof["fields"].get(c, {"status": "UNMAPPED"})} for c in columns]
        records = []
        for r in rows:
            data, attrs = studio.convert_row(r, fields)
            records.append(build_record(prof["entity"], source_id, source_type, data, attrs))
        return store(records, rows, source_id, source_type,
                     {**(meta or {}), "record_type": prof["entity"], "profile_id": prof["_id"],
                      "mapping": {f["name"]: f.get("canonical_field") for f in fields}})
    mapping = get_mapping(columns, rows[:SAMPLE_ROWS], record_type_hint, context)
    records = [_row_to_record(r, mapping, source_id, source_type) for r in rows]
    info = {**(meta or {}), "record_type": mapping.record_type,
            "mapping": {m.source_column: m.canonical_field for m in mapping.mappings}}
    if mapping.record_type == "other" or not any(m.canonical_field for m in mapping.mappings):
        # Gate 1: a layout that maps to no known entity stays in Bronze only.
        info["gate1"] = {"status": "blocked", "reason": "schema not recognised",
                         "checks": ["parsed", "schema not recognised"]}
    return store(records, rows, source_id, source_type, info)


def ingest_dataframe(df: pd.DataFrame, **kw) -> dict:
    df = df.dropna(how="all").dropna(axis=1, how="all")
    df.columns = [str(c).replace("\ufeff", "").strip() for c in df.columns]
    return ingest_rows(df.to_dict(orient="records"), **kw)


def ingest_document(*, source_id: str, source_type: str, text: Optional[str] = None,
                    pdf_bytes: Optional[bytes] = None, filename: str = "") -> dict:
    """Unstructured document -> records via the AI (behind the classification gate).
    Raises AIError when the AI is not available or refuses; callers fall back to rules."""
    provider = get_provider()
    if provider.name == "rules":
        raise AIError("AI not configured")
    extraction = provider.extract_document(text=text, pdf_bytes=pdf_bytes, filename=filename)
    doc_attrs = {"document": filename, "document_kind": extraction.document_kind}
    records = []
    for r in extraction.records:
        rt = r.record_type if r.record_type in ENTITIES else "other"
        fields = {v.field: v.value for v in r.values if v.value is not None and v.field in ENTITIES.get(rt, {})}
        extra = {v.field: v.value for v in r.values if v.value is not None and v.field not in ENTITIES.get(rt, {})}
        records.append(build_record(rt, source_id, source_type, fields, {**doc_attrs, **extra}))
    raw = {"filename": filename, "text": text[:20000] if text else None,
           "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes else None}
    return store(records, raw, source_id, source_type,
                 {"document_kind": extraction.document_kind, "provider": provider.name})


def store_document_only(*, source_id: str, source_type: str, filename: str, text: Optional[str], reason: str) -> dict:
    """Keep a document in Bronze with no records (rules-only path: AI not used or refused)."""
    raw = {"filename": filename, "text": text[:20000] if text else None}
    return store([], raw, source_id, source_type, {"file": filename, "note": f"kept in Bronze only: {reason}"})
