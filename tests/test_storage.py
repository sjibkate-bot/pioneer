"""Object store addressed by SHA-256 (DESIGN.md section 4): local backend, same interface as GCS."""
import hashlib

import pytest

from app import storage
from app.storage import LocalStore


@pytest.fixture
def store(tmp_path):
    return LocalStore(str(tmp_path))


def test_put_get_by_hash_and_dedupe(store, tmp_path):
    a = store.put(b"hello", "Internal")
    assert a["sha256"] == hashlib.sha256(b"hello").hexdigest() and a["restricted"] is False
    assert a["uri"].endswith(f"standard/sha256/{a['sha256'][:2]}/{a['sha256']}")
    assert store.put(b"hello", "Public")["uri"] == a["uri"]
    assert store.get(a["sha256"]) == b"hello" and store.exists(a["sha256"])
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 1


def test_cui_and_itar_go_to_the_restricted_area_and_raising_moves_the_file(store):
    a = store.put(b"drawing", "Internal")
    b = store.put(b"drawing", "CUI")
    assert b["restricted"] and "/restricted/" in b["uri"] and not (store.root / "standard" / storage.key_for(a["sha256"])).exists()
    assert store.put(b"drawing", "Internal")["restricted"], "never moved back down"
    assert store.put(b"export data", "ITAR")["restricted"]


def test_bad_keys_and_missing_objects(store):
    with pytest.raises(ValueError):
        storage.key_for("../etc/passwd")
    with pytest.raises(KeyError):
        store.get("0" * 64)
    with pytest.raises(ValueError):
        store.put_named("../outside", b"x")


def test_named_objects_with_retention_cannot_be_overwritten(store):
    store.put_named("audit-anchors/2026-11-29.json", b"{}", retention=True)
    assert store.exists_named("audit-anchors/2026-11-29.json") and store.list_named("audit-anchors/") == ["audit-anchors/2026-11-29.json"]
    with pytest.raises(PermissionError):
        store.put_named("audit-anchors/2026-11-29.json", b"{changed}")
