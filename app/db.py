"""MongoDB access. Main collections:

- raw:             Bronze: every ingested table, untouched (rows + hash), for lineage and replay
- bronze_files:    Bronze: one entry per received file (hash, size, storage URI; never the bytes)
- documents:       one entry per distinct file content (sha256), with classification and seal
- records:         Silver / Gold: normalised records of every entity
- ingest_batches, source_objects, staged_rows, mapping_profiles, publish_runs: Mapping Studio
- audit:           hash-chained audit log (app/audit.py)
- ai_calls:        every AI call, sent or refused (app/ai/gate.py)
- teams:           need-to-know membership per opportunity / sourcing event (app/access.py)
- sealed_openings: audited openings of sealed sourcing events (app/access.py)
"""
from functools import lru_cache

from pymongo import ASCENDING, MongoClient

from . import config


@lru_cache
def get_db():
    if config.MONGO_URI.startswith("mongomock://"):
        import mongomock

        client = mongomock.MongoClient()
    else:
        client = MongoClient(config.MONGO_URI, tz_aware=True)
    db = client[config.MONGO_DB]
    db.records.create_index([("record_type", ASCENDING), ("layer", ASCENDING)])
    db.records.create_index([("source_id", ASCENDING)])
    db.records.create_index([("scope.opportunity_id", ASCENDING)])
    db.records.create_index([("scope.sourcing_event_id", ASCENDING)])
    db.mappings.create_index([("fingerprint", ASCENDING)], unique=True)
    db.audit.create_index([("seq", ASCENDING)], unique=True)
    db.documents.create_index([("sha256", ASCENDING)], unique=True)
    return db
