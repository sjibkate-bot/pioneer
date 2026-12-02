"""FastAPI application: routes only. The logic lives in the modules (DESIGN.md section 2).

Every route that returns records, rows, samples, documents or AI payloads reads them through
access.py; tests/test_sealed.py walks every registered route to prove it.
"""
import contextlib
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from . import access, alerts, audit, auth, dataapi, documents, governance, packs, pipeline, registry, studio
from .ai import gate
from .ai.claude import AIError
from .ai.provider import RuleBasedProvider, get_provider
from .connectors.files import ingest_file
from .connectors.remote import pull_api
from .db import get_db
from .models import ENTITIES

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_app):
    packs.ensure_core()            # the Pioneer data model (always-on pack)
    registry.load()                # registered entities and enabled industry packs
    auth.ensure_bootstrap()        # default groups and the first administrator
    alerts.start_notifier()        # Teams / Slack / email for new alerts, when a channel is configured
    audit.start_anchoring()        # daily audit head anchor in object storage
    yield


app = FastAPI(title="Pioneer", version="0.1.0", lifespan=lifespan)
WEB = Path(__file__).resolve().parent.parent / "web"


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    """Every page and API needs a signed-in operator, and the module the path belongs to.
    Pages redirect to the sign-in page; APIs answer 401 / 403."""
    if not auth.enabled() or request.url.path.startswith(auth.OPEN_PATHS):
        return await call_next(request)
    path, is_api = request.url.path, request.url.path.startswith("/api/")
    user = auth.user_for_token(request.cookies.get(auth.COOKIE))
    if not user:
        if is_api:
            return JSONResponse({"detail": "Sign in required"}, status_code=401)
        nxt = path + (("?" + request.url.query) if request.url.query else "")
        return RedirectResponse("/login?next=" + __import__("urllib.parse").parse.quote(nxt))
    if user.get("must_change") and is_api:      # a temporary password opens nothing but "change your password"
        return JSONResponse({"detail": "Change your temporary password first (My account)"}, status_code=403)
    mod = auth.required_module(path, request.method)
    if mod and mod not in user["modules"]:
        label = "the admin console" if mod == "admin" else auth.MODULES.get(mod, mod)
        if is_api:
            return JSONResponse({"detail": f"Your account has no access to {label}"}, status_code=403)
        return RedirectResponse("/?denied=" + mod)
    token = auth.CURRENT_USER.set(user)
    try:
        return await call_next(request)
    finally:
        auth.CURRENT_USER.reset(token)


@app.middleware("http")
async def no_stale_pages(request: Request, call_next):
    """Pages and scripts must always be checked with the server: a browser that once opened
    another app on the same address (e.g. Maestro-SC on localhost:8000) must not show its pages."""
    resp = await call_next(request)
    if not request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    # Once per browser (and again whenever CACHE_EPOCH changes): drop whatever the browser cached for this
    # address before, e.g. Maestro-SC pages. Sent on API answers too, because a stale page still calls the API.
    if request.cookies.get("pioneer_cache") != CACHE_EPOCH:
        resp.headers["Clear-Site-Data"] = '"cache"'
        resp.set_cookie("pioneer_cache", CACHE_EPOCH, max_age=400 * 24 * 3600, samesite="lax", httponly=True)
    return resp


CACHE_EPOCH = "2026-12-01"


# Maestro-SC addresses a browser may still have open or bookmarked: go to Pioneer's home page.
@app.get("/maestro", include_in_schema=False)
@app.get("/supply", include_in_schema=False)
def old_maestro_page():
    return RedirectResponse("/")


@app.exception_handler(PermissionError)
async def _forbidden(_request: Request, e: PermissionError):
    return JSONResponse({"detail": str(e) or "Not allowed"}, status_code=403)


# ---------------------------------------------------------------- pages
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB / "pioneer.html")


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(WEB / "auth.html")


@app.get("/request-access", include_in_schema=False)
def request_access_page():
    return FileResponse(WEB / "auth.html")


@app.get("/reset-passcode", include_in_schema=False)
def reset_page():
    return FileResponse(WEB / "auth.html")


@app.get("/governance", include_in_schema=False)
def governance_page():
    return FileResponse(WEB / "governance.html")


@app.get("/static/{name}", include_in_schema=False)
def static_js(name: str):
    if name not in ("admin.js", "studio.js", "responses.js"):
        raise HTTPException(404, "Not found")
    return FileResponse(WEB / name, media_type="text/javascript")


# ---------------------------------------------------------------- sign-in, access requests, administration
def _auth_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except PermissionError as e:
        raise HTTPException(401, str(e))
    except KeyError as e:
        raise HTTPException(404, f"Not found: {e}")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/auth/login")
def auth_login(request: Request, body: dict = Body(...)):
    token, user = _auth_call(auth.login, body.get("username"), body.get("passcode"), request)
    resp = JSONResponse(jsonable_encoder(user))
    resp.set_cookie(auth.COOKIE, token, httponly=True, samesite="lax", max_age=auth.SESSION_HOURS * 3600,
                    secure=os.getenv("COOKIE_SECURE", "false").lower() == "true")
    return resp


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    auth.logout(request.cookies.get(auth.COOKIE), request)
    resp = JSONResponse({"signed_out": True})
    resp.delete_cookie(auth.COOKIE)
    return resp


@app.get("/api/auth/me")
def auth_me(request: Request):
    """The signed-in operator, the modules they may use, their clearances, and whether sign-in is on."""
    if not auth.enabled():
        p = access.principal()
        return {"auth_enabled": False, "username": None, "modules": p.modules, "role": "ADMIN", "module_labels": auth.MODULES,
                "clearances": p.clearances, "us_person": True, "cui_trained": True, "org_wide": True}
    user = auth.user_for_token(request.cookies.get(auth.COOKIE))
    if not user:
        raise HTTPException(401, "Sign in required")
    return {"auth_enabled": True, **user, "module_labels": auth.MODULES}


@app.get("/api/access/summary")
def access_summary():
    """Your clearances, teams and modules; for an administrator also how many records are hidden from them, and why."""
    u = auth.CURRENT_USER.get()
    return access.visibility_summary(is_admin=(not auth.enabled()) or bool(u and u.get("role") == "ADMIN"))


@app.get("/api/auth/setup")
def auth_setup_status():
    """Open. {needed: true} when the sign-in page should offer to create the first administrator."""
    return {"needed": auth.setup_needed(), "auth_enabled": auth.enabled()}


@app.post("/api/auth/setup")
def auth_setup(request: Request, body: dict = Body(...)):
    """First-run setup (only with PIONEER_FIRST_RUN_SETUP=true and no users yet): {username, display_name?, email?, passcode}.
    Creates the administrator and signs them in."""
    token, user = _auth_call(auth.setup_admin, body.get("username"), body.get("display_name"), body.get("email"),
                             body.get("passcode"), request)
    resp = JSONResponse(jsonable_encoder(user))
    resp.set_cookie(auth.COOKIE, token, httponly=True, samesite="lax", max_age=auth.SESSION_HOURS * 3600,
                    secure=os.getenv("COOKIE_SECURE", "false").lower() == "true")
    return resp


@app.post("/api/auth/request-access")
def auth_request_access(request: Request, body: dict = Body(...)):
    return _auth_call(auth.request_access, body.get("username"), body.get("email"), body.get("department"),
                      body.get("passcode"), request, body.get("display_name") or "")


@app.post("/api/auth/reset-request")
def auth_reset_request(request: Request, body: dict = Body(...)):
    return auth.request_reset(body.get("username"), body.get("email"), request)


@app.post("/api/auth/reset")
def auth_reset(request: Request, body: dict = Body(...)):
    _auth_call(auth.reset_passcode, body.get("username"), body.get("code"), body.get("passcode"), request)
    return {"reset": True}


@app.post("/api/auth/change-passcode")
def auth_change(request: Request, body: dict = Body(...)):
    user = auth.user_for_token(request.cookies.get(auth.COOKIE))
    if not user:
        raise HTTPException(401, "Sign in required")
    _auth_call(auth.change_passcode, user["username"], body.get("current"), body.get("passcode"))
    return {"changed": True}


def _admin() -> str:
    u = auth.CURRENT_USER.get()
    return u["username"] if u else "admin (sign-in off)"


@app.get("/api/admin/users")
def admin_users():
    return auth.users()


@app.post("/api/admin/users")
def admin_create_user(body: dict = Body(...)):
    """Add a user directly: {username, email, display_name?, department?, role, groups, clearances?, cui_trained?,
    us_person?, org_wide?}. Answers with a temporary password, shown once; it must be changed at first sign-in."""
    return _auth_call(auth.create_user, body, _admin())


@app.post("/api/admin/users/{username}/approve")
def admin_approve(username: str, body: dict = Body(default={})):
    return _auth_call(auth.approve, username, body.get("groups") or [], body.get("role") or "USER", _admin())


@app.post("/api/admin/users/{username}/reject")
def admin_reject(username: str, body: dict = Body(default={})):
    return _auth_call(auth.reject, username, _admin(), body.get("reason") or "")


@app.patch("/api/admin/users/{username}")
def admin_update_user(username: str, body: dict = Body(...)):
    """{role, groups, status, display_name, clearances, us_person, cui_trained, org_wide, facilities}"""
    return _auth_call(auth.update_user, username, body, _admin())


@app.post("/api/admin/users/{username}/reset-code")
def admin_reset_code(username: str):
    return _auth_call(auth.issue_reset_code, username, _admin())


@app.get("/api/admin/groups")
def admin_groups():
    return {"groups": auth.groups(), "modules": auth.MODULES}


@app.put("/api/admin/groups/{name}")
def admin_save_group(name: str, body: dict = Body(...)):
    return _auth_call(auth.save_group, name, body.get("description") or "", body.get("modules") or [], _admin())


@app.delete("/api/admin/groups/{name}")
def admin_delete_group(name: str):
    _auth_call(auth.delete_group, name, _admin())
    return {"deleted": name}


@app.get("/api/admin/reset-requests")
def admin_reset_requests():
    return auth.reset_requests()


@app.get("/api/admin/sign-in-log")
def admin_log(limit: int = 200):
    return auth.sign_in_log(min(limit, 1000))


@app.get("/api/admin/teams")
def admin_teams():
    """Need-to-know teams per opportunity and sourcing event (who, with which role)."""
    return access.teams()


@app.put("/api/admin/teams/{kind}/{scope_id}")
def admin_set_team(kind: str, scope_id: str, body: dict = Body(...)):
    """body: {members: [{username, role}]}. Roles are free text; "opener" may open a sealed event."""
    return _auth_call(access.set_team, kind, scope_id, body.get("members") or [], _admin())


@app.post("/api/admin/demo-data")
def admin_demo_data(body: dict = Body(default={})):
    """Load the fictional demo data set (DESIGN.md section 10). body: {user, reset: false}."""
    from . import demo
    return _auth_call(demo.load, body.get("user") or _admin(), bool(body.get("reset")))


# ---------------------------------------------------------------- helpers
def _rt(record_type: Optional[str]) -> Optional[str]:
    """Entity names are runtime data (packs + registered), so validate here."""
    if not record_type:
        return None
    registry.ensure_loaded()
    if record_type not in ENTITIES:
        raise HTTPException(400, f"Unknown entity {record_type!r}. See GET /api/entities")
    return record_type


def _source_id(name: Optional[str]) -> str:
    if name:
        return re.sub(r"[^a-zA-Z0-9_.-]", "-", name)[:80]
    return uuid.uuid4().hex[:12]


def _load_ctx(classification: Optional[str], opportunity_id: Optional[str], sourcing_event_id: Optional[str],
              supplier_responses: bool) -> dict:
    """What the uploader declares for the data: classification, need-to-know scope, seal."""
    try:
        cls = access.normalise(classification)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if supplier_responses and not sourcing_event_id:
        raise HTTPException(422, "Supplier responses belong to a sourcing event: give sourcing_event_id")
    scope = {k: v for k, v in {"opportunity_id": opportunity_id, "sourcing_event_id": sourcing_event_id}.items() if v}
    return {"data_classification": cls, "scope": scope, "seal": sourcing_event_id if supplier_responses else None}


@contextlib.contextmanager
def _loading(ctx: dict):
    """Run ingestion with the declared context: records get it, and the AI gate knows the classification."""
    t = pipeline.LOAD.set(ctx)
    try:
        with gate.classified(ctx.get("data_classification"), sealed=bool(ctx.get("seal"))):
            yield
    finally:
        pipeline.LOAD.reset(t)


@app.get("/api/health")
def health():
    try:
        get_db().sources.count_documents({})
        db_ok = True
    except Exception:
        db_ok = False
    from . import storage
    return {"status": "ok" if db_ok else "db_unreachable", "ai_provider": get_provider().name,
            "storage": storage.backend().name}


# ---------------------------------------------------------------- ingestion
@app.post("/api/ingest/file")
async def upload_file(file: UploadFile = File(...), source: Optional[str] = Form(None),
                      record_type: Optional[str] = Form(None), classification: Optional[str] = Form(None),
                      opportunity_id: Optional[str] = Form(None), sourcing_event_id: Optional[str] = Form(None),
                      supplier_responses: bool = Form(False)):
    """Excel, CSV, JSON, PDF, TXT/EML, loaded straight away (no Mapping Studio review)."""
    data = await file.read()
    ctx = _load_ctx(classification, opportunity_id, sourcing_event_id, supplier_responses)
    try:
        with _loading(ctx):
            results = ingest_file(file.filename, data, _source_id(source or file.filename), _rt(record_type))
    except HTTPException:
        raise
    except Exception as e:  # malformed file
        logging.exception("ingest failed")
        raise HTTPException(400, f"Could not read {file.filename}: {e}")
    return {"file": file.filename, "batches": results}


@app.post("/api/batches")
async def create_batch(files: list[UploadFile] = File(...), name: Optional[str] = Form(None),
                       mode: str = Form("review"), user: Optional[str] = Form(None),
                       record_type: Optional[str] = Form(None), classification: Optional[str] = Form(None),
                       opportunity_id: Optional[str] = Form(None), sourcing_event_id: Optional[str] = Form(None),
                       supplier_responses: bool = Form(False)):
    """Upload several files as one ingestion batch. Tables are staged for Mapping Studio
    (mode=review) or published straight away (mode=auto). The batch carries a classification,
    an optional need-to-know scope, and, for supplier responses, the seal of their sourcing event."""
    if not files:
        raise HTTPException(400, "Select at least one file")
    if mode not in ("review", "auto"):
        raise HTTPException(400, "mode must be review or auto")
    ctx = _load_ctx(classification, opportunity_id, sourcing_event_id, supplier_responses)
    b = studio.begin_batch(name or f"Batch {len(files)} file(s)", user or "unknown", mode, ctx["data_classification"],
                           ctx["scope"], ctx["seal"])
    out = await _ingest_into_batch(b, files, record_type)
    return studio.batch_view(b["_id"]) | {"load": out}


@app.post("/api/batches/{batch_id}/files")
async def add_batch_files(batch_id: str, files: list[UploadFile] = File(...), record_type: Optional[str] = Form(None)):
    """Add files to an existing batch (same mode, user, classification, scope and seal)."""
    b = get_db().ingest_batches.find_one({"_id": batch_id})
    if not b:
        raise HTTPException(404, "Batch not found")
    out = await _ingest_into_batch(b, files, record_type)
    v = studio.batch_view(batch_id)
    return {"_id": batch_id, "load": out, "counts": v["counts"], "objects": len(v["objects"]), "rows": v["rows"]}


async def _ingest_into_batch(b: dict, files: list[UploadFile], record_type: Optional[str]) -> list[dict]:
    out = []
    ctx = {"data_classification": b.get("data_classification"), "scope": b.get("scope") or {}, "seal": b.get("seal")}
    for f in files:
        data = await f.read()
        token = studio.STAGING.set({"batch_id": b["_id"], "mode": b.get("mode", "review"), "user": b.get("created_by")})
        try:
            with _loading(ctx):
                res = ingest_file(f.filename, data, _source_id(f.filename), _rt(record_type))
                studio.register_direct(b["_id"], f.filename, _source_id(f.filename), res)
            out.append({"file": f.filename, "results": res})
        except Exception as e:
            logging.exception("batch ingest failed")
            out.append({"file": f.filename, "error": str(e)})
        finally:
            studio.STAGING.reset(token)
    studio.finish_batch(b["_id"], [{"file": f.filename} for f in files], out)
    return out


@app.get("/api/batches")
def list_batches():
    return studio.batches()


@app.get("/api/batches/{batch_id}")
def get_batch(batch_id: str):
    try:
        return studio.batch_view(batch_id)
    except KeyError:
        raise HTTPException(404, "Batch not found")


@app.post("/api/batches/{batch_id}/publish")
def publish_batch(batch_id: str, body: dict = Body(default={})):
    try:
        return studio.publish_batch(batch_id, body.get("user") or "")
    except KeyError:
        raise HTTPException(404, "Batch not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/batches/{batch_id}/delete-preview")
def batch_delete_preview(batch_id: str):
    try:
        return studio.delete_loaded_preview(batch_id=batch_id)
    except KeyError:
        raise HTTPException(404, "Batch not found")


@app.post("/api/batches/{batch_id}/delete")
def delete_batch(batch_id: str, body: dict = Body(...)):
    """Delete everything this batch loaded. body: {confirm: "DELETE", user, reason?}"""
    try:
        return studio.delete_loaded(batch_id, None, body.get("confirm", ""), body.get("user") or "", body.get("reason") or "")
    except KeyError:
        raise HTTPException(404, "Batch not found")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/batches/{batch_id}/runs")
def batch_runs(batch_id: str):
    return list(get_db().publish_runs.find({"batch_id": batch_id}).sort("started_at", -1))


@app.get("/api/objects/{object_id}/delete-preview")
def object_delete_preview(object_id: str):
    try:
        return studio.delete_loaded_preview(object_id=object_id)
    except KeyError:
        raise HTTPException(404, "Source object not found")


@app.post("/api/objects/{object_id}/delete")
def delete_object(object_id: str, body: dict = Body(...)):
    """Delete one table of a batch (staged or published). body: {confirm: "DELETE", user, reason?}"""
    try:
        return studio.delete_loaded(None, object_id, body.get("confirm", ""), body.get("user") or "", body.get("reason") or "")
    except KeyError:
        raise HTTPException(404, "Source object not found")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/objects/{object_id}/publish")
def publish_object(object_id: str, body: dict = Body(default={})):
    """Validate, govern and publish one table. Recorded as a publish run of its batch."""
    o = get_db().source_objects.find_one({"_id": object_id})
    if not o:
        raise HTTPException(404, "Source object not found")
    try:
        return studio.publish_batch(o["batch_id"], body.get("user") or "", only=[object_id])
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/objects/{object_id}")
def get_object(object_id: str):
    try:
        return studio.object_view(object_id)
    except KeyError:
        raise HTTPException(404, "Source object not found")


def _studio_call(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return studio.object_view(a[0])
    except KeyError as e:
        raise HTTPException(404, f"Not found: {e}")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.patch("/api/objects/{object_id}/entity")
def set_object_entity(object_id: str, body: dict = Body(...)):
    return _studio_call(studio.set_entity, object_id, body.get("entity"), body.get("user") or "")


@app.patch("/api/objects/{object_id}/fields")
def field_action(object_id: str, body: dict = Body(...)):
    """body: column, action (ACCEPTED | IGNORED | EXTENSION | RESET), canonical_field, extension_key, user"""
    return _studio_call(studio.field_action, object_id, body.get("column"), body.get("action"), body.get("user") or "",
                        body.get("canonical_field"), body.get("extension_key"))


@app.post("/api/objects/{object_id}/accept-high-confidence")
def accept_high(object_id: str, body: dict = Body(default={})):
    return _studio_call(studio.accept_high_confidence, object_id, body.get("user") or "", int(body.get("minimum") or 90))


@app.post("/api/objects/{object_id}/profile")
def save_profile(object_id: str, body: dict = Body(default={})):
    return _studio_call(studio.save_profile, object_id, body.get("user") or "")


@app.get("/api/objects/{object_id}/propose-entity")
def propose_entity(object_id: str, name: Optional[str] = None, domain: Optional[str] = None):
    """Draft a new entity from an unrecognised source (fields, types, key, required)."""
    try:
        return studio.propose_entity(object_id, name, domain)
    except KeyError:
        raise HTTPException(404, "Source object not found")


@app.post("/api/objects/{object_id}/register-entity")
def register_entity(object_id: str, body: dict = Body(...)):
    """body: {definition: <entity definition, e.g. an edited proposal>, user}. Maps the source to it."""
    try:
        studio.register_entity(object_id, body.get("definition") or {}, body.get("user") or "")
        return studio.object_view(object_id)
    except KeyError:
        raise HTTPException(404, "Source object not found")
    except ValueError as e:
        raise HTTPException(422, str(e))


class ApiPull(BaseModel):
    url: str
    source: Optional[str] = None
    kind: str = "api"  # "api" or "erp"
    headers: dict[str, str] = {}
    params: dict[str, Any] = {}
    username: Optional[str] = None
    password: Optional[str] = None
    records_path: Optional[str] = None  # e.g. "d.results" or "data.items"
    record_type: Optional[str] = None
    classification: Optional[str] = None
    opportunity_id: Optional[str] = None
    sourcing_event_id: Optional[str] = None


@app.post("/api/ingest/api")
def ingest_from_api(req: ApiPull):
    """Pull from a REST API or ERP OData endpoint (SAP, Dynamics, Oracle, NetSuite, Odoo...)."""
    ctx = _load_ctx(req.classification, req.opportunity_id, req.sourcing_event_id, False)
    try:
        with _loading(ctx):
            return pull_api(source_id=_source_id(req.source or req.url), url=req.url,
                            source_type=req.kind, headers=req.headers, params=req.params,
                            auth=(req.username, req.password) if req.username else None,
                            records_path=req.records_path, record_type_hint=_rt(req.record_type))
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Source request failed: {e}")
    except AIError as e:
        raise HTTPException(502, str(e))


# ---------------------------------------------------------------- entity registry, industry packs, data API
@app.get("/api/entities")
def entities():
    """Every entity the platform knows (packs + registered) with domain, module, seal and visible record count."""
    return registry.catalog()


@app.post("/api/entities")
def create_entity(body: dict = Body(...)):
    """Register an entity (or a new version of one). body: {definition, user}."""
    try:
        return registry.create(body.get("definition") or {}, body.get("user") or "")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/entities/{entity}")
def describe_entity(entity: str):
    try:
        return registry.describe(entity)
    except KeyError:
        raise HTTPException(404, f"Unknown entity {entity}")


@app.delete("/api/entities/{entity}")
def retire_entity(entity: str, user: str = Query(...)):
    try:
        return registry.retire(entity, user)
    except KeyError:
        raise HTTPException(404, f"{entity} is not a registered entity")
    except ValueError as e:
        raise HTTPException(409, str(e))


_RESERVED = {"q", "sort", "page", "page_size", "layer", "fields", "group_by", "metric", "field", "date_field", "bucket", "limit"}


def _data_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except KeyError as e:
        raise HTTPException(404, f"Unknown entity or record {e}")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/entities/{entity}/records")
def entity_records(entity: str, request: Request, q: Optional[str] = None, sort: Optional[str] = None, page: int = 1,
                   page_size: int = 50, layer: str = "gold", fields: Optional[str] = None):
    """Rows of any entity the caller may see. Filters: field=value or field__op=value
    (ne gt gte lt lte in contains exists); ext.key=value. Sealed fields are redacted until opening."""
    filters = {k: v for k, v in request.query_params.items() if k not in _RESERVED}
    return _data_call(dataapi.records, entity, filters=filters, q=q, sort=sort, page=page, page_size=page_size,
                      layer=layer, fields=fields.split(",") if fields else None)


@app.get("/api/entities/{entity}/summary")
def entity_summary(entity: str, layer: str = "gold"):
    return _data_call(dataapi.summary, entity, layer)


@app.get("/api/entities/{entity}/aggregate")
def entity_aggregate(entity: str, request: Request, metric: str = "count", field: Optional[str] = None,
                     group_by: Optional[str] = None, date_field: Optional[str] = None, bucket: Optional[str] = None,
                     layer: str = "gold", limit: int = 200):
    filters = {k: v for k, v in request.query_params.items() if k not in _RESERVED}
    return _data_call(dataapi.aggregate, entity, group_by=group_by.split(",") if group_by else None, metric=metric,
                      field=field, date_field=date_field, bucket=bucket, filters=filters, layer=layer, limit=limit)


@app.get("/api/records/{rid}")
def one_record(rid: str):
    return _data_call(dataapi.record, rid)


@app.get("/api/packs")
def list_packs():
    return packs.list_packs()


@app.post("/api/packs/{pid}/enable")
def enable_pack(pid: str, body: dict = Body(default={})):
    try:
        return packs.enable(pid, body.get("user") or "")
    except KeyError:
        raise HTTPException(404, "Unknown pack")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/profiles")
def mapping_profiles():
    return studio.profiles()


@app.get("/api/sources")
def sources():
    return list(get_db().sources.find({}, {"_id": 1, "source_type": 1, "record_count": 1, "last_ingested_at": 1}))


@app.get("/api/mappings")
def mappings():
    """Learned column mappings per table layout (column names and fields only, no values)."""
    return list(get_db().mappings.find({}, {"_id": 0, "fingerprint": 1, "columns": 1, "mapping": 1, "provider": 1,
                                            "created_at": 1}))


@app.get("/api/data/sources")
def data_sources():
    """Loaded sources with what each holds (Configuration -> Loaded data)."""
    return governance.sources_summary()


@app.get("/api/data/delete-preview")
def data_delete_preview(source: Optional[str] = None):
    return governance.delete_preview(source)


class DeleteRequest(BaseModel):
    confirm: str
    user: str
    reason: str = ""


def _delete(source: Optional[str], body: DeleteRequest):
    try:
        return governance.delete_data(source, body.confirm, body.user, body.reason)
    except KeyError:
        raise HTTPException(404, "Unknown source")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/data/sources/{source}/delete")
def data_delete_source(source: str, body: DeleteRequest):
    """Delete one source from Bronze, Silver and Gold. `confirm` must repeat the source name."""
    return _delete(source, body)


@app.post("/api/data/delete-all")
def data_delete_all(body: DeleteRequest):
    """Delete all loaded data. `confirm` must be DELETE ALL."""
    return _delete(None, body)


# ---------------------------------------------------------------- documents (object store)
@app.get("/api/documents")
def documents_list(limit: int = Query(200, le=1000)):
    """Received files the caller may know about: hash, name, classification, sealed or not."""
    return documents.listing(limit)


@app.get("/api/documents/{sha256}")
def document_meta(sha256: str):
    try:
        return documents.get(sha256)
    except KeyError:
        raise HTTPException(404, "Document not found")


@app.get("/api/documents/{sha256}/content")
def document_content(sha256: str):
    """The original file. 403 above the caller's clearance, outside their teams, or sealed before opening."""
    try:
        data, d = documents.content(sha256)
    except KeyError:
        raise HTTPException(404, "Document not found")
    return Response(data, media_type=d.get("mime") or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{d.get("filename") or sha256}"'})


# ---------------------------------------------------------------- company profile and theme (branding.py)
@app.get("/api/branding/theme")
def branding_theme():
    """Open (the sign-in page uses it): company name, accent colours for light and dark themes, logo version."""
    from . import branding
    return branding.public_theme()


@app.get("/api/branding/logo")
def branding_logo():
    from . import branding
    got = branding.logo()
    if not got:
        raise HTTPException(404, "No logo uploaded")
    return Response(got[0], media_type=got[1], headers={"Cache-Control": "no-cache"})


@app.get("/api/branding/profile")
def branding_profile():
    """Company name, address, contact person, codes, logo and colours (used on responses and quotations)."""
    from . import branding
    return branding.profile()


@app.put("/api/branding/profile")
def branding_profile_set(body: dict = Body(...)):
    """Configuration module. {user, company_name, address, contact_name, contact_title, contact_email, contact_phone,
    website, cage_code, uei, primary_override}"""
    from . import branding
    return _cfg(branding.set_profile, body, body.get("user") or "")


@app.post("/api/branding/logo")
async def branding_logo_set(file: UploadFile = File(...), user: str = Form("")):
    """Configuration module. The theme colours are taken from the logo."""
    from . import branding
    data = await file.read()
    return _cfg(branding.set_logo, data, file.filename, user)


# ---------------------------------------------------------------- bid workflow for one request (workflow.py)
def _wf(fn, *a):
    from . import workflow  # noqa: F401
    try:
        return fn(*a)
    except KeyError:
        raise HTTPException(404, "Unknown opportunity (or not one you may see)")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/workflow/settings")
def workflow_settings():
    """Stages, the process timer (target days per stage), no-bid reasons and requirement dispositions."""
    from . import workflow
    return workflow.settings()


def _cfg(fn, *a):
    try:
        return fn(*a)
    except KeyError:
        raise HTTPException(404, "Unknown workflow version (or not waiting for approval)")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/workflow/config")
def workflow_config_get():
    """The workflow definition in force, a change waiting for approval (with what it changes), the version history,
    and the check library."""
    from . import workflow_config
    return workflow_config.overview()


@app.post("/api/workflow/config/setup")
def workflow_config_setup(body: dict = Body(...)):
    """One-time setup (configuration module): {user, definition}. Active at once; refused once set up."""
    from . import workflow_config
    return _cfg(workflow_config.setup, body.get("definition") or {}, body.get("user") or "")


@app.post("/api/workflow/config/propose")
def workflow_config_propose(body: dict = Body(...)):
    """A change after setup (configuration module): {user, definition, reason}. Waits for a Manager and a Director."""
    from . import workflow_config
    return _cfg(workflow_config.propose, body.get("definition") or {}, body.get("user") or "", body.get("reason") or "")


@app.post("/api/workflow/changes/{version}/approve")
def workflow_config_approve(version: int, body: dict = Body(...)):
    """{user, role: Manager | Director, comment?}. With sign-in on, the account must be in the Managers / Directors group;
    the proposer cannot approve, and the two approvers must be different people. Active once both have approved."""
    from . import workflow_config
    return _cfg(workflow_config.approve, version, body.get("role") or "", body.get("user") or "", body.get("comment") or "")


@app.post("/api/workflow/changes/{version}/reject")
def workflow_config_reject(version: int, body: dict = Body(...)):
    """{user, reason}. A Manager or a Director."""
    from . import workflow_config
    return _cfg(workflow_config.reject, version, body.get("user") or "", body.get("reason") or "")


@app.post("/api/opportunities/{opportunity_id}/process-plan")
def opportunity_process_plan(opportunity_id: str, body: dict = Body(...)):
    """Engineering: copy a work card into the process plan. body: {user, work_card_id}."""
    from . import workflow
    return _wf(workflow.copy_work_card, opportunity_id, body.get("work_card_id") or "", body.get("user") or "")


@app.post("/api/opportunities/{opportunity_id}/delivery")
def opportunity_delivery(opportunity_id: str, body: dict = Body(...)):
    """Production: body {user, date, constraint}."""
    from . import workflow
    return _wf(workflow.set_delivery, opportunity_id, body.get("date") or "", body.get("constraint") or "", body.get("user") or "")


@app.post("/api/opportunities/{opportunity_id}/costs")
def opportunity_costs(opportunity_id: str, body: dict = Body(...)):
    """Finance: one line {user, category, amount, basis?, recurring?, note?} or several {user, items: [{...}, ...]} (all or nothing)."""
    from . import workflow
    if isinstance(body.get("items"), list):
        return _wf(workflow.add_costs, opportunity_id, body["items"], body.get("user") or "")
    return _wf(workflow.add_cost, opportunity_id, body.get("category") or "", body.get("amount"), body.get("basis") or "",
               body.get("note") or "", body.get("user") or "", body.get("recurring") or "recurring")


@app.post("/api/opportunities/{opportunity_id}/costs/{cost_element_id}/update")
def opportunity_cost_update(opportunity_id: str, cost_element_id: str, body: dict = Body(...)):
    """Correct a cost line: {user, amount?, category?, basis?, recurring?, note?}. A new version; the old one stays as history."""
    from . import workflow
    return _wf(workflow.update_cost, opportunity_id, cost_element_id, body, body.get("user") or "")


@app.post("/api/opportunities/{opportunity_id}/costs/{cost_element_id}/remove")
def opportunity_cost_remove(opportunity_id: str, cost_element_id: str, body: dict = Body(...)):
    """Take a cost line out: {user, reason}. Kept as a 'removed' version, never deleted."""
    from . import workflow
    return _wf(workflow.remove_cost, opportunity_id, cost_element_id, body.get("reason") or "", body.get("user") or "")


@app.post("/api/opportunities/{opportunity_id}/price")
def opportunity_price(opportunity_id: str, body: dict = Body(...)):
    """Finance: body {user, total_price, first_unit_price?, additional_unit_price?, quantity?, margin_pct?}."""
    from . import workflow
    return _wf(workflow.set_price, opportunity_id, body.get("total_price"), body.get("first_unit_price"), body.get("additional_unit_price"),
               body.get("quantity"), body.get("margin_pct"), body.get("user") or "")


@app.get("/api/opportunities/{opportunity_id}/workflow")
def opportunity_workflow(opportunity_id: str):
    """Where the RFQ is: stages (done / current / todo, timers, approvals), the checks of the current stage,
    what may be done next, its requirements with dispositions (early stages) and the history."""
    from . import workflow
    return _wf(workflow.view, opportunity_id)


@app.post("/api/opportunities/{opportunity_id}/approve")
def opportunity_approve(opportunity_id: str, body: dict = Body(...)):
    """Approve the current stage and move to the next. body: {user, comment?}. 409 while a check fails."""
    from . import workflow
    return _wf(workflow.approve, opportunity_id, body.get("user") or "", body.get("comment") or "")


@app.post("/api/opportunities/{opportunity_id}/return")
def opportunity_return(opportunity_id: str, body: dict = Body(...)):
    """Send it back to an earlier stage. body: {user, to_stage, reason}. Clears that stage's approval and later ones."""
    from . import workflow
    return _wf(workflow.return_to, opportunity_id, body.get("to_stage") or "", body.get("user") or "", body.get("reason") or "")


@app.post("/api/opportunities/{opportunity_id}/no-bid")
def opportunity_no_bid(opportunity_id: str, body: dict = Body(...)):
    """Close as No Bid. body: {user, reason_code (from settings.no_bid_reasons), reason}."""
    from . import workflow
    return _wf(workflow.no_bid, opportunity_id, body.get("user") or "", body.get("reason_code") or "", body.get("reason") or "")


@app.post("/api/opportunities/{opportunity_id}/dispositions")
def opportunity_dispositions(opportunity_id: str, body: dict = Body(...)):
    """Review: body {user, items: [{requirement_id, disposition, reason?, evidence?}]}. Stored as governed records."""
    from . import workflow
    return _wf(workflow.set_dispositions, opportunity_id, body.get("items") or [], body.get("user") or "")


@app.get("/api/opportunities/{opportunity_id}/journal")
def opportunity_journal(opportunity_id: str):
    from . import workflow
    return _wf(workflow.journal, opportunity_id)


@app.post("/api/opportunities/{opportunity_id}/journal")
def opportunity_journal_add(opportunity_id: str, body: dict = Body(...)):
    """body: {user, text, certified_no_classified: true}. Append-only."""
    from . import workflow
    return _wf(workflow.add_journal, opportunity_id, body.get("user") or "", body.get("text") or "", bool(body.get("certified_no_classified")))


# ---------------------------------------------------------------- Response and Quotation, with approval (responses.py)
def _rs(fn, *a):
    try:
        return fn(*a)
    except KeyError:
        raise HTTPException(404, "Unknown response, template or RFQ (or not one you may see)")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/response-templates")
def response_templates(include_archived: bool = False):
    """Templates (the default first), the section kinds and the {{placeholders}} a text section may use."""
    from . import responses
    return responses.templates(include_archived)


@app.get("/api/response-templates/{template_id}")
def response_template(template_id: str):
    from . import responses
    return _rs(responses.template, template_id)


@app.post("/api/response-templates")
def response_template_create(body: dict = Body(...)):
    """Configuration module. {user, template: {name, description, include_toc, cover, sections, quotation, email}, is_default?}"""
    from . import responses
    return _rs(responses.save_template, None, {**(body.get("template") or {}), "is_default": body.get("is_default")}, body.get("user") or "")


@app.put("/api/response-templates/{template_id}")
def response_template_save(template_id: str, body: dict = Body(...)):
    """Configuration module. {user, template, is_default?}. Each save is a new version of the template (audited)."""
    from . import responses
    return _rs(responses.save_template, template_id, {**(body.get("template") or {}), "is_default": body.get("is_default")}, body.get("user") or "")


@app.post("/api/response-templates/{template_id}/default")
def response_template_default(template_id: str, body: dict = Body(...)):
    from . import responses
    return _rs(responses.set_default, template_id, body.get("user") or "")


@app.post("/api/response-templates/{template_id}/archive")
def response_template_archive(template_id: str, body: dict = Body(...)):
    from . import responses
    return _rs(responses.archive_template, template_id, body.get("user") or "")


@app.post("/api/response-templates/{template_id}/preview")
def response_template_preview(template_id: str, body: dict = Body(default={})):
    """HTML: the template filled with fictional sample data. body {template?} previews unsaved edits; {which: response | quotation}."""
    from . import responses
    which = "quotation" if body.get("which") == "quotation" else "response"
    return HTMLResponse(_rs(responses.preview_template, template_id, which, body.get("template")))


@app.get("/api/opportunities/{opportunity_id}/responses")
def opportunity_responses(opportunity_id: str):
    """The RFQ's responses (revisions, newest first), whether one can be made now (set to BID and priced), templates."""
    from . import responses
    return _rs(responses.for_opportunity, opportunity_id)


@app.post("/api/opportunities/{opportunity_id}/responses")
def opportunity_response_generate(opportunity_id: str, body: dict = Body(...)):
    """Generate the Response and Quotation: {user, template_id?} (the default template if omitted). A new revision;
    earlier unsent ones are superseded."""
    from . import responses
    return _rs(responses.generate, opportunity_id, body.get("template_id"), body.get("user") or "")


@app.get("/api/responses/{response_id}")
def response_get(response_id: str):
    from . import responses
    return _rs(responses.get_response, response_id)


def _doc(which: str) -> str:
    return "quotation" if which == "quotation" else "response"


@app.get("/api/responses/{response_id}/preview")
def response_preview(response_id: str, doc: str = "response"):
    """HTML preview of the Response or the Quotation (DRAFT watermark until approved)."""
    from . import responses
    d = _rs(responses._get, response_id)
    return HTMLResponse(responses.render_html(d, _doc(doc)), headers={"X-Classification": d["classification"]})


@app.get("/api/responses/{response_id}/download")
def response_download(response_id: str, doc: str = "response", format: str = "pdf", user: str = ""):
    """The Response or the Quotation as PDF (with the table of contents) or HTML. Audited: it is a classified document leaving Pioneer."""
    from . import responses
    d = _rs(responses._get, response_id)
    which = _doc(doc)
    name = d["quotation_number"] if which == "quotation" else d["_id"]
    if format == "html":
        data, mime, ext = responses.render_html(d, which).encode(), "text/html; charset=utf-8", "html"
    else:
        data, mime, ext = responses.render_pdf(d, which), "application/pdf", "pdf"
    audit.record("response_downloaded", user or access.principal().username, {"response_id": response_id, "doc": which, "format": ext,
                                                                              "classification": d["classification"], "status": d["status"]})
    return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}{"-DRAFT" if responses.is_draft(d) else ""}.{ext}"',
                                                    "X-Classification": d["classification"]})


@app.post("/api/responses/{response_id}/submit")
def response_submit(response_id: str, body: dict = Body(...)):
    """Send for approval: {user, comment?}."""
    from . import responses
    return _rs(responses.submit, response_id, body.get("user") or "", body.get("comment") or "")


@app.post("/api/responses/{response_id}/approve")
def response_approve(response_id: str, body: dict = Body(...)):
    """{user, comment?}. Not the person who prepared or submitted it; the Bid Approval approver group when one is set."""
    from . import responses
    return _rs(responses.approve, response_id, body.get("user") or "", body.get("comment") or "")


@app.post("/api/responses/{response_id}/return")
def response_return(response_id: str, body: dict = Body(...)):
    """{user, reason}. Back to the preparer: regenerate after changing the bid, or resubmit."""
    from . import responses
    return _rs(responses.return_response, response_id, body.get("user") or "", body.get("reason") or "")


@app.get("/api/responses/{response_id}/email")
def response_email_draft(response_id: str):
    """The email as the template words it, to the buyer; whether email is set up, or why it is blocked (CUI / ITAR)."""
    from . import responses
    return _rs(responses.email_draft, response_id)


@app.post("/api/responses/{response_id}/send")
def response_send(response_id: str, body: dict = Body(...)):
    """Email the approved Response and Quotation PDFs: {user, to, cc?, subject?, message?, idempotency_key?}."""
    from . import responses
    return _rs(responses.send, response_id, body.get("user") or "", body.get("to") or "", body.get("cc") or "",
               body.get("subject") or "", body.get("message") or "", body.get("idempotency_key") or "")


@app.post("/api/responses/{response_id}/record-submission")
def response_record_submission(response_id: str, body: dict = Body(...)):
    """Submitted outside Pioneer: {user, channel (portal, hand delivery, ...), receipt_reference, idempotency_key?}."""
    from . import responses
    return _rs(responses.record_submission, response_id, body.get("user") or "", body.get("channel") or "",
               body.get("receipt_reference") or "", body.get("idempotency_key") or "")


# ---------------------------------------------------------------- sealed sourcing events: the audited opening
@app.get("/api/sourcing-events/openings")
def sourcing_openings():
    """Sourcing events you may see: opening time, sealed / opened / not sealed, and whether it can be opened now."""
    return access.openings()


@app.post("/api/sourcing-events/{event_id}/open")
def sourcing_open(event_id: str, body: dict = Body(default={})):
    """The audited opening (DESIGN.md 6.3). body: {user, second_user?}. Refused before opening_at (409) and, with
    sign-in on, for anyone who is not an opener on the event's team (403). After it, the bids' values are readable."""
    try:
        o = access.open_event(event_id, (body.get("user") or "").strip(), (body.get("second_user") or "").strip() or None)
    except KeyError:
        raise HTTPException(404, "Unknown sourcing event")
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"sourcing_event_id": event_id, "opened_at": o["opened_at"], "opened_by": o["opened_by"], "bids": len(o.get("bids") or [])}


# ---------------------------------------------------------------- audit and AI call log
@app.get("/api/audit")
def audit_log(limit: int = Query(100, le=1000), before: Optional[int] = None):
    """Audit entries, newest first, with seq, prev_hash and hash."""
    return audit.entries(limit, before)


@app.get("/api/audit/verify")
def audit_verify():
    """Walk the hash chain; report the first break (edited, missing or inserted entry) and check the anchors."""
    return audit.verify()


@app.get("/api/ai/calls")
def ai_calls(limit: int = Query(100, le=1000)):
    """Every AI call, sent or refused by the classification gate. Payloads above your clearance are withheld."""
    return gate.calls(limit)


# ---------------------------------------------------------------- Alert Center
def _my_modules():
    u = auth.CURRENT_USER.get()
    return u["modules"] if u else None        # sign-in off: everything


def _actor(body: dict) -> str:
    u = auth.CURRENT_USER.get()
    return (body.get("user") or "").strip() or (u["username"] if u else "")


@app.get("/api/alerts")
def alerts_list(status: Optional[str] = None, level: Optional[str] = None, category: Optional[str] = None):
    """Every open alert the signed-in user's modules cover, with counts for the alert bar."""
    return alerts.listing(_my_modules(), status, level, category)


@app.post("/api/alerts/{key}/{action}")
def alerts_act(key: str, action: str, body: dict = Body(default={})):
    if action not in ("acknowledge", "assign", "resolve", "reopen"):
        raise HTTPException(404, "Unknown action")
    a = next((x for x in alerts.listing(_my_modules())["items"] if x["key"] == key), None)
    if not a:
        raise HTTPException(404, "No such alert (or not one you can see)")
    try:
        return alerts.act(key, action, _actor(body), body.get("owner") or "", body.get("due") or "", body.get("note") or "")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/admin/alert-rules")
def admin_alert_rules():
    return {"rules": alerts.rules(), "categories": list(alerts.CATEGORIES), "channels": alerts.channels()}


@app.put("/api/admin/alert-rules")
def admin_alert_rules_set(body: dict = Body(...)):
    try:
        return {"rules": alerts.set_rules(body, _admin()), "channels": alerts.channels()}
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/admin/alerts/notify")
def admin_alerts_notify(body: dict = Body(default={})):
    """Send now: new alerts at the notify levels, or {"test": true} for a test message."""
    return alerts.notify(test=bool(body.get("test")))


# ---------------------------------------------------------------- data governance
@app.get("/api/governance/overview")
def gov_overview():
    return governance.overview()


@app.post("/api/governance/run")
def gov_run():
    return governance.run()


@app.get("/api/governance/stage/{name}")
def gov_stage(name: str):
    try:
        return governance.stage(name)
    except KeyError:
        raise HTTPException(404, "Stages: plan, filter, clean, enrich, audit, monitor")


@app.get("/api/governance/config")
def gov_config_get():
    """Active governance rules, including those of registered entities and packs."""
    cfg = governance.config()
    return {k: cfg.get(k) for k in ("version", "weights", "grades", "confidence", "quarantine_sla_days", "drift_threshold_pct",
                                    "gold_target_pct", "domains", "required", "keys", "hard_keys", "enums", "ranges",
                                    "freshness", "products")}


@app.put("/api/governance/config")
def gov_config_put(changes: dict = Body(...), user: str = Query("governance-council")):
    try:
        return governance.update_config(changes, user)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/governance/products")
def gov_products():
    return governance.products()


class Certify(BaseModel):
    user: str
    note: str = ""


@app.post("/api/governance/products/{pid}/certify")
def gov_certify(pid: str, body: Certify):
    try:
        return governance.certify(pid, body.user, body.note)
    except KeyError:
        raise HTTPException(404, "Unknown product")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/governance/quarantine")
def gov_quarantine(status: str = "open"):
    return governance.quarantine(status)


class Resolution(BaseModel):
    user: str
    resolution: str


@app.post("/api/governance/quarantine/{qid}/close")
def gov_close(qid: str, body: Resolution):
    try:
        return governance.close_quarantine(qid, body.user, body.resolution)
    except KeyError:
        raise HTTPException(404, "Unknown quarantine item")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/governance/drill")
def gov_drill(product: Optional[str] = None, record_type: Optional[str] = None, layer: Optional[str] = None,
              grade: Optional[str] = None, issue: Optional[str] = None, source: Optional[str] = None,
              batch: Optional[str] = None, gold: bool = False, skip: int = 0, limit: int = Query(100, le=500)):
    try:
        return governance.drill(product, record_type, layer, grade, issue, source, batch, gold, skip, limit)
    except KeyError:
        raise HTTPException(404, "Unknown product")


@app.get("/api/governance/record/{rid}")
def gov_record(rid: str):
    try:
        return governance.record_detail(rid)
    except KeyError:
        raise HTTPException(404, "Unknown record")


@app.get("/api/governance/batches")
def gov_batches(blocked: Optional[bool] = None, source: Optional[str] = None):
    return governance.batches(blocked, source)


@app.get("/api/governance/batch/{batch_id}")
def gov_batch(batch_id: str):
    try:
        return governance.batch_detail(batch_id)
    except KeyError:
        raise HTTPException(404, "Unknown batch")


@app.get("/api/governance/diagnose")
def gov_diagnose(entities: str):
    return governance.diagnose([e.strip() for e in entities.split(",") if e.strip()])


@app.get("/api/governance/decisions")
def gov_decisions():
    return governance.decisions()


class DecisionAction(BaseModel):
    user: str
    text: str = ""


@app.post("/api/governance/decisions/{did}/{action}")
def gov_decide(did: str, action: str, body: DecisionAction):
    if action not in ("accept", "modify", "override", "clear"):
        raise HTTPException(404, "Actions: accept, modify, override, clear")
    try:
        if action == "clear":
            return governance.clear_decision(did, body.user, body.text)
        return governance.act_on_decision(did, action, body.user, body.text)
    except KeyError:
        raise HTTPException(404, "Unknown decision")
    except ValueError as e:
        raise HTTPException(409, str(e))


# ---------------------------------------------------------------- Ask Pioneer (AI, behind the gate)
class Question(BaseModel):
    question: str


@app.post("/api/ask")
def ask(q: Question):
    """Ask a question in plain language; answered from the governed data the caller may see.
    The context is built through access.py (sealed values are already redacted); its
    classification is the highest of the records used, and the AI gate decides whether it may go
    out. A refused call is answered by the rules-only path."""
    registry.ensure_loaded()
    samples, classes = {}, []
    for e in registry.catalog():
        if not e["records"]:
            continue
        try:
            rows = dataapi.records(e["name"], page_size=15)["rows"]
        except (KeyError, ValueError):
            continue
        if rows:
            samples[e["name"]] = rows
            classes += [r["_meta"]["classification"] for r in rows]
    products = governance.products() if governance.governed() else []
    context = {"records_visible": {e["name"]: e["records"] for e in registry.catalog() if e["records"]},
               "samples": samples,
               "data_trust": [{k: p[k] for k in ("name", "grade", "score", "certification", "trust_label")} for p in products]}
    provider = get_provider()
    ctx_class = access.highest(*classes) if classes else access.DEFAULT_CLASSIFICATION
    with gate.classified(ctx_class):
        try:
            result = provider.answer(q.question, {"kpis": context["records_visible"], **context}).model_dump()
            model = getattr(provider, "model", provider.name)
        except AIError as e:
            result = RuleBasedProvider().answer(q.question, {"kpis": context["records_visible"]}).model_dump()
            result["key_findings"].insert(0, f"AI not used: {e}")
            model = "rules"
    trust = governance.overall_trust() if products else {"score": None, "grade": None}
    data = {**trust, "products": context["data_trust"]}
    if model == "rules":
        result["confidence"] = None
    decision = governance.record_decision(q.question, result, data, model, ctx_class)
    return {**result, "decision": {k: decision[k] for k in ("id", "gate", "status", "data_trust", "model")}}
