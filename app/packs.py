"""Industry packs: ready-made entity sets (fields, keys, synonyms, allowed values, access policy)
that a customer switches on, so their files map without registering every entity by hand.
Packs are JSON files in app/packs/; enabling one registers its entities in the registry.

Pioneer packs (DESIGN.md section 3):

* pioneer_core  the Pioneer data model. "always_on": enabled at start-up and whenever the
                registry finds it missing (e.g. after everything was deleted).
* defense       government and defense fields and names (NSN, NIIN, CAGE, FAR / DFARS, ITAR)
* commercial    commercial names for the same model

Besides "entities", a pack may have:

* "extends":    [{"name": <entity of another pack>, "fields": [...]}]: fields it adds to an
                entity another pack defines (a new version of that entity)
* "labels":     {"entities": {name: label}, "fields": {"entity.field": label}}
* "governance": {"products": {...}, "domains": {...}}: names for Gold products and domain owners
* "ai":         {"external_allowed": [classifications]}: what may go to an external AI model
                (never CUI or ITAR, whatever a pack says)
* "retention":  retention rules [{id, name, years_after, from}]

Packs apply in the order they were enabled, so for labels the latest one wins.
"""
import copy
import json
from pathlib import Path

from .db import get_db
from .models import now

DIR = Path(__file__).resolve().parent / "packs"
CORE_PACK = "pioneer_core"
_POLICY_KEYS = ("label", "domain", "description", "key", "key_mode", "module", "scope_field", "sealed",
                "freshness_field", "freshness_days")


def _load(pid: str) -> dict:
    f = DIR / f"{pid}.json"
    if not pid.replace("_", "").isalnum() or not f.exists():
        raise KeyError(pid)
    return json.loads(f.read_text())


def _enabled_in_order() -> list[dict]:
    return sorted(get_db().packs.find(), key=lambda d: (d.get("at") is None, d.get("at") or 0))


def list_packs() -> list[dict]:
    enabled = {d["_id"]: d for d in get_db().packs.find()}
    out = []
    for f in sorted(DIR.glob("*.json")):
        p = json.loads(f.read_text())
        e = enabled.get(p["id"])
        out.append({"id": p["id"], "name": p["name"], "description": p["description"],
                    "always_on": bool(p.get("always_on")), "requires": p.get("requires", []),
                    "entities": [{"name": x["name"], "label": x.get("label"), "fields": len(x["fields"]),
                                  "module": x.get("module"), "sealed": bool(x.get("sealed"))} for x in p["entities"]],
                    "extends": [{"name": x["name"], "fields": [y["name"] for y in x["fields"]]} for x in p.get("extends", [])],
                    "governance_labels": sorted((p.get("governance") or {}).get("products", {})),
                    "ai": p.get("ai"), "retention": p.get("retention", []),
                    "enabled": bool(e), "enabled_by": e and e.get("user"), "enabled_at": e and e.get("at")})
    return out


def _same(cur: dict, new: dict) -> bool:
    return all(cur.get(k) == new.get(k) for k in _POLICY_KEYS) and cur.get("fields") == new.get("fields")


def enable(pid: str, user: str) -> dict:
    from . import governance, registry
    if not (user or "").strip():
        raise ValueError("Say who is enabling the pack")
    p = _load(pid)
    db = get_db()
    for req in p.get("requires", []):
        if not db.packs.find_one({"_id": req}):
            enable(req, user)
    done, skipped, extended = [], [], []
    for e in p["entities"]:
        e = copy.deepcopy(e)
        e["pack"] = pid
        cur = registry.definition(e["name"])
        if cur and cur.get("pack") != pid:
            raise ValueError(f"{e['name']} is already registered by {cur.get('pack') or cur.get('created_by')}")
        if cur:   # keep fields other packs added to this entity
            own = {f["name"] for f in e["fields"]}
            e["fields"] += [f for f in cur["fields"] if f["name"] not in own and f.get("added_by")]
            if _same(cur, registry._clean_def(e)):
                skipped.append(e["name"])
                continue
        registry.create(e, user)
        done.append(e["name"])
    for x in p.get("extends", []):
        cur = registry.definition(x["name"])
        if not cur:
            raise ValueError(f"{pid} extends {x['name']}, which no enabled pack defines")
        have = {f["name"] for f in cur["fields"]}
        add = [{**copy.deepcopy(f), "added_by": pid} for f in x["fields"] if f["name"] not in have]
        if add:
            new = {k: v for k, v in cur.items() if k not in ("_id", "version", "status", "created_at", "created_by")}
            new["fields"] = cur["fields"] + add
            new["extended_by"] = sorted(set(cur.get("extended_by", [])) | {pid})
            registry.create(new, user)
            extended.append(x["name"])
    db.packs.update_one({"_id": pid}, {"$set": {"user": user, "at": now()}}, upsert=True)
    governance.audit("pack_enabled", user, {"pack": pid, "registered": done, "extended": extended})
    return {"pack": pid, "registered": done, "extended": extended, "unchanged": skipped}


_ensuring = False


def ensure_core() -> None:
    """Enable the always-on packs if they are not (start-up, and after a delete-all)."""
    global _ensuring
    if _ensuring:
        return
    db = get_db()
    _ensuring = True
    try:
        for f in sorted(DIR.glob("*.json")):
            p = json.loads(f.read_text())
            if p.get("always_on") and not db.packs.find_one({"_id": p["id"]}):
                enable(p["id"], "system (always-on pack)")
    finally:
        _ensuring = False


def labels() -> dict:
    out = {"entities": {}, "fields": {}}
    for e in _enabled_in_order():
        try:
            lb = _load(e["_id"]).get("labels") or {}
        except (KeyError, ValueError):
            continue
        out["entities"].update(lb.get("entities", {}))
        out["fields"].update(lb.get("fields", {}))
    return out


def ai_settings() -> list[dict]:
    out = []
    for e in _enabled_in_order():
        try:
            a = _load(e["_id"]).get("ai")
        except (KeyError, ValueError):
            continue
        if a:
            out.append(a)
    return out


def retention_rules() -> list[dict]:
    out = []
    for e in _enabled_in_order():
        try:
            out += [{**r, "pack": e["_id"]} for r in _load(e["_id"]).get("retention", [])]
        except (KeyError, ValueError):
            continue
    return out


def apply_governance_labels(cfg: dict) -> dict:
    """Give the built-in data products and domains the wording of the enabled industry packs.

    A pack's optional "governance" block renames products ({"products": {id: {"name", "description"}}})
    and sets domain owners ({"domains": {domain: {"owner", "steward", "sensitivity"}}}).
    Packs apply in the order they were enabled, so the latest one wins."""
    for e in _enabled_in_order():
        try:
            gov = _load(e["_id"]).get("governance") or {}
        except (KeyError, ValueError):
            continue
        for p in cfg["products"]:
            label = gov.get("products", {}).get(p["id"])
            if label:
                p.update({k: v for k, v in label.items() if k in ("name", "description")})
        for dom, label in gov.get("domains", {}).items():
            if dom in cfg["domains"]:
                cfg["domains"][dom].update({k: v for k, v in label.items() if k in ("owner", "steward", "sensitivity")})
    return cfg
