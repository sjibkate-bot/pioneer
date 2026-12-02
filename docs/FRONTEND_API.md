# Pioneer backend API for front-end developers

Pioneer reads bid data from any source, governs it, and serves it through the APIs below. The screens in `web/` are demo screens only; the real UI replaces them and needs nothing beyond this guide. The design is in [`DESIGN.md`](DESIGN.md). This guide covers **Phase 1 (the core)**. The sell-side and buy-side workflow APIs come in Phases 2 and 3; their planned shape is in section 9.

* Base URL: `http://localhost:8000`. Interactive reference with every endpoint and schema: **`/docs`** (OpenAPI).
* JSON everywhere. Dates are ISO 8601 strings in UTC; where a local time matters, the entity has a separate time-zone field (e.g. `opportunity.due_time_zone`).
* Actions that change data take a `user` (name or role). It is written to the audit log next to the signed-in account, and the call is refused without it.
* Errors: `400` bad input, `401` not signed in, `403` no access, `404` not found, `409` or `422` refused by a rule. The body is `{"detail": "<human-readable reason>"}`, which you can show as is.
* **What a user sees is decided on the server, on every read** (`app/access.py`). Never filter for access in the UI: an empty list, a smaller total or a `null` in a sealed field is the answer.

---

## 0. Sign-in, access and what a user may see

Every page and API needs a signed-in user; the `pioneer_session` cookie carries the session. `fetch` from the same site sends it automatically.

| Call | |
|---|---|
| `GET /api/access/summary` | Your clearances, teams, modules. For an administrator also `hidden: {total, clearance: {level: n}, team, module}`: how many records are hidden from them and why. Never shown to other users. |
| `GET /api/auth/setup` · `POST /api/auth/setup` | First-run setup (open): `{needed}`; when needed, `{username, display_name?, email?, passcode}` creates the first administrator and signs them in. Only with `PIONEER_FIRST_RUN_SETUP=true` (the local Docker setup) and no users yet; refused (`401`) afterwards. |
| `POST /api/auth/login` | `{username, passcode}`. Sets the cookie and returns the user. `401` with a readable reason on failure, lockout or pending approval. |
| `POST /api/auth/logout` | Ends the session |
| `GET /api/auth/me` | `{username, display_name, role, groups, modules[], module_labels, clearances[], us_person, cui_trained, org_wide, facilities[], must_change}`. `401` when not signed in. |
| `POST /api/auth/request-access` | `{username, email, department, passcode}`. Creates a pending account. |
| `POST /api/auth/reset-request` · `POST /api/auth/reset` · `POST /api/auth/change-passcode` | The passcode reset flow (`{username, code, passcode}`) and changing your own passcode (`{current, passcode}`) |

A record is visible only when **all three** hold:

1. **Module.** The entity's module (`sell` or `buy`; shared entities need none) is in `me.modules`. Modules come from the user's groups. Build menus from `modules`: `sell`, `buy`, `governance`, `configuration`, `ai`, and `admin` for administrators.
2. **Need-to-know scope.** The record is organisation-wide (empty `scope`), or the user is on the team of its opportunity or sourcing event, or the user has `org_wide: true`.
3. **Clearance.** The record's classification is in `me.clearances`. CUI also needs `cui_trained`; ITAR also needs `us_person`.

Classifications, lowest to highest: `Public`, `Internal`, `Commercially confidential`, `CUI`, `ITAR` (ITAR / export-controlled). Administrators manage users but get **no** data access of their own.

An API outside the user's modules answers `403 {"detail": "Your account has no access to …"}`. A record the user may not see is a `404`, the same as one that doesn't exist.

### Administration (administrators only)
| Call | |
|---|---|
| `GET /api/admin/users` · `POST …/{username}/approve {groups, role}` · `POST …/reject` · `POST …/reset-code` | Users and access requests |
| `POST /api/admin/users` | Add a user directly: `{username, email, display_name?, department?, role, groups, clearances?, cui_trained?, us_person?, org_wide?}`. Returns `temporary_password` once. Until they change it (`must_change`), every API answers `403` except `/api/auth/*`. |
| `PATCH /api/admin/users/{username}` | `{role, groups, status, display_name, clearances, us_person, cui_trained, org_wide, facilities}`. Classifications are accepted in any case (`"cui"` → `CUI`); unknown ones are refused. Audited. |
| `GET /api/admin/groups` · `PUT /api/admin/groups/{name} {description, modules}` · `DELETE …` | Groups → modules |
| `GET /api/admin/teams` | Need-to-know teams: `[{kind, scope_id, members: [{username, role}], updated_by, updated_at}]` |
| `PUT /api/admin/teams/{kind}/{scope_id}` | `kind` is `opportunity` or `sourcing_event`. Body `{members: [{username, role}]}`. Role `opener` may open a sealed sourcing event. Audited. |
| `GET /api/admin/reset-requests` · `GET /api/admin/sign-in-log` | Passcode resets and every sign-in attempt |
| `POST /api/admin/demo-data` | `{user, reset?}`. Loads the fictional demo data set (DESIGN.md section 10). |

---

## 1. The data model is data: entities and packs

The UI should never hard-code the model. Ask the backend which entities exist and build menus, tables, forms and filters from the answer.

| Call | Returns |
|---|---|
| `GET /api/entities` | Every entity: `name, label, domain (shared / facility / sell / buy), module, sealed (bool), origin, pack, fields (count), records (that you may see)` |
| `GET /api/entities/{entity}` | One entity, described for building a UI (below) |
| `POST /api/entities` | Register an entity, or a new version of one. Body: `{definition, user}` |
| `DELETE /api/entities/{entity}?user=` | Retire a registered entity. Refused while it has records. |

`GET /api/entities/supplier_bid_line` (shortened):
```json
{"name": "supplier_bid_line", "label": "Supplier bid line", "module": "buy", "domain": "buy", "pack": "pioneer_core",
 "description": "Price, lead time and terms are sealed until the event's opening",
 "sealed": {"by": "sourcing_event_id", "fields": ["unit_price", "unit_price_original", "currency", "converted_price", "fx_rate_ref",
                                                  "lead_time_days", "moq", "validity_until", "incoterm", "incoterm_place", "uom_factor", "notes"]},
 "key": ["supplier_bid_id", "event_line_id", "version"], "key_mode": "snapshot", "records": 9,
 "fields": [{"name": "supplier_bid_id", "type": "text", "label": null, "description": "Supplier bid identifier", "required": true,
             "key": true, "allowed": null, "synonyms": ["quoteid", "quoteno", "bidid"]},
            {"name": "unit_price", "type": "number", "description": "Unit price in the bid currency", "required": true, "key": false, "allowed": null}]}
```
* `type` is `text`, `number` or `date`. Use it to choose the input, the filter widget and the column alignment.
* `allowed` is a list of permitted values, or null. Render a drop-down when it is set.
* `label` on an entity or field is the wording of the enabled pack (e.g. Defense calls `tender_line` "CLIN / line item"). Show it when set.
* `sealed` lists the fields that are `null` for everyone until the sourcing event named by `sealed.by` is opened. Mark those columns (the demo screens show a lock).

### Packs
| Call | |
|---|---|
| `GET /api/packs` | `pioneer_core` (always on), `defense`, `commercial`: their entities, the fields they add to other entities (`extends`), AI and retention settings, and whether each is enabled |
| `POST /api/packs/{id}/enable` | Registers the pack's entities and fields and applies its names. Body: `{user}`. Safe to repeat. |

Packs are JSON files in `app/packs/` (written by `tools/build_packs.py`). A new industry is a new pack, not new code.

---

## 2. Loading data: batches and Mapping Studio

Every load declares what the data is. These form fields go with `POST /api/batches` and `POST /api/ingest/file`:

| Field | |
|---|---|
| `classification` | `Public`, `Internal` (default), `Commercially confidential`, `CUI` or `ITAR`. Every record and the original file carry it. It decides who may see the data and whether it may go to the AI (never CUI or ITAR). An unknown value is refused (`422`). |
| `opportunity_id` / `sourcing_event_id` | Need-to-know scope: only that opportunity's or event's team (and organisation-wide users) will see the records. Entities that carry the id in their own fields are scoped by it automatically. |
| `supplier_responses` | `true` for supplier quotes answering `sourcing_event_id`. The batch is **sealed**: its rows, samples and original files stay hidden until the event is opened, and nothing from it is sent to the AI. |

| Call | |
|---|---|
| `POST /api/batches` (multipart) | `files` (repeat for several), `user`, `mode=review` (default) or `auto`, optional `name`, optional `record_type` to force an entity, plus the fields above. Returns the batch. |
| `POST /api/batches/{id}/files` (multipart) | Add files to an existing batch (same mode, user, classification, scope and seal). Use it to show progress, one file at a time. |
| `GET /api/batches` · `GET /api/batches/{id}` | Batches with `data_classification`, `scope`, `seal`, object counts by status, and publish runs |
| `POST /api/batches/{id}/publish` · `POST /api/objects/{id}/publish` | Validate, govern and publish everything ready (or one table). Body `{user}`. Returns the run. |
| `GET /api/batches/{id}/runs` | Every run, kept whatever the outcome |
| `GET …/delete-preview` · `POST /api/batches/{id}/delete` · `POST /api/objects/{id}/delete` | Delete what a batch (or one table) loaded. Body `{confirm: "DELETE", user, reason?}`. Audited. |

```json
{"_id": "e5206a0e…", "name": "Batch 1 file(s)", "data_classification": "Commercially confidential",
 "scope": {"sourcing_event_id": "SE-2026-032"}, "seal": "SE-2026-032", "status": "READY",
 "objects": [{"_id": "4adf9e8e…", "name": "q.csv", "entity": "supplier_bid_line", "confidence": 73, "status": "READY", "gate": [], "rows": 1}]}
```
* Object `status` is `READY`, `MAPPING_REQUIRED`, `DRIFT` (columns changed since the saved profile) or `PUBLISHED`.
* `gate` lists, in plain words, what must happen before the object can be published. Show it as is.

### One source object (Mapping Studio)
| Call | |
|---|---|
| `GET /api/objects/{id}` | Fields with profile and decision, sample rows, entity fields, gate, decision log, profile. For a sealed or above-clearance batch, `samples` and `sample_rows` are empty and `withheld` says why. |
| `PATCH /api/objects/{id}/entity` | `{entity, user}` |
| `PATCH /api/objects/{id}/fields` | `{column, action, canonical_field?, extension_key?, user}`. `action` is `ACCEPTED`, `IGNORED`, `EXTENSION` or `RESET`. |
| `POST /api/objects/{id}/accept-high-confidence` | `{user, minimum: 90}` |
| `POST /api/objects/{id}/profile` | `{user}`. Save and activate the mapping profile; the next file with these columns maps by itself. |
| `GET /api/objects/{id}/propose-entity` · `POST /api/objects/{id}/register-entity` | Draft and register a new entity from an unrecognised source |
| `GET /api/profiles` | All mapping profiles and versions |

Each field: `{name, type, null_pct, unique_pct, samples[], canonical_field, confidence, status, why, candidates[], extension_key, decided_by, decided_at}`. `status`: `AUTO` (certain), `SUGGESTED` / `REVIEW` (a person must decide; publishing waits), `UNMAPPED` (kept as an attribute), `ACCEPTED`, `IGNORED`, `EXTENSION`.

### Publish run
`{"status": "COMPLETED" | "PARTIAL" | "FAILED", "records": n, "stages": [{"stage": "VALIDATE" | "GOVERN" | "CERTIFY" | "PUBLISH", "status", "detail"}]}`

Direct loaders that publish at once: `POST /api/ingest/file` (same fields), `POST /api/ingest/api` (REST / ERP pull; JSON body with `url`, `kind`, `records_path`, `classification`, `opportunity_id`, `sourcing_event_id`).

---

## 3. Reading data: one API for every entity

| Call | |
|---|---|
| `GET /api/entities/{entity}/records` | Filtered, sorted, paged rows |
| `GET /api/entities/{entity}/summary` | Per-field profile (filters, KPI tiles, empty states) |
| `GET /api/entities/{entity}/aggregate` | Grouped metric for charts |
| `GET /api/records/{id}` | One record with its trust score and lineage |

Common parameter: `layer=gold` (default: grade A/B, current, not quarantined; what dashboards should show), `silver` (everything current) or `all`. Every call returns only what the user may see: `total`, `summary` and `aggregate` counts included.

### records
`GET /api/entities/opportunity/records?stage=Review&sort=due_at&page_size=1&fields=opportunity_id,title,stage,due_at,status`
```json
{"entity": "opportunity", "layer": "gold", "page": 1, "page_size": 1, "total": 15, "pages": 15,
 "rows": [{"opportunity_id": "OPP-2026-2014", "title": "Panel assembly, 88 EA", "stage": "Review", "due_at": "2026-11-17T15:00:00", "status": "late",
           "_meta": {"id": "6b0c3e37…", "source_id": "demo-rfq_queue", "layer": "silver", "grade": "A", "score": 100.0,
                     "loaded_at": "2026-11-29T15:01:11", "batch_id": "9f0d98ec…", "classification": "Commercially confidential",
                     "scope": {"opportunity_id": "OPP-2026-2014"}, "version": 1, "redacted": null}}]}
```
* Filters: `field=value`, or `field__op=value` with `op` one of `ne`, `gt`, `gte`, `lt`, `lte`, `in` (comma list), `contains` (case-insensitive), `exists`. Extension values: `ext.<key>=value`.
* `q`: free text over the text fields (never over sealed fields). `sort`: comma list, `-field` descending. `fields`: fewer columns. `page_size`: at most 500.
* Each row: the entity's fields, then `ext.*` values, then `_meta`. Show `_meta.classification` next to the data (e.g. a banner for CUI).

### Sealed bids in every read
Before its event's opening, a supplier bid line looks like this for **everyone**, administrators and the event owner included:
```json
{"supplier_bid_id": "Q-IVC-1187", "sourcing_event_id": "SE-2026-031", "event_line_id": "1", "supplier": "Ironvale Castings",
 "version": 1.0, "quantity": 26.0, "uom": "EA", "unit_price": null, "currency": null, "lead_time_days": null, "notes": null,
 "_meta": {"…": "…", "redacted": {"fields": ["unit_price", "…"], "unmapped_columns": true,
                                  "reason": "sealed until sourcing event SE-2026-031 is opened"}}}
```
* The supplier and the fact that a bid arrived are visible; price, lead time and terms are `null`, and unmapped columns (`ext.*`) are removed.
* A query that filters, sorts, groups or aggregates on a sealed field (or on `ext.*`) **only sees unsealed records**, so totals cannot reveal a price. Counting bids per supplier works: `GET /api/entities/supplier_bid_line/aggregate?group_by=supplier`.
* The opening is an audited action by a team member with role `opener` (anyone when sign-in is off), after `opening_at`. After it, the same calls return the values.

| Call | |
|---|---|
| `GET /api/sourcing-events/openings` | Events you may see: `{sourcing_event_id, title, opening_at, bids, two_person_opening, state (sealed / opened / not sealed), opened_at, opened_by, can_open_now}` |
| `POST /api/sourcing-events/{id}/open` | `{user, second_user?}`. `409` before `opening_at` or when a second person is required, `403` for anyone who is not the event's opener (administrators included), `404` unknown event. Audited; cannot be undone. |

### summary
`GET /api/entities/{entity}/summary` → `{records, grades, fields: [{field, type, filled_pct, distinct, min, max, avg, sum, top[]}], extensions[]}`. Use `top` for drop-down filter options, number `min`/`max` for range sliders and the date range for the date picker. Sealed values are not in it.

### aggregate
`GET /api/entities/supplier_bid_line/aggregate?group_by=supplier`
```json
{"metric": "count", "group_by": ["supplier"], "groups": 5,
 "rows": [{"supplier": "Ironvale Castings", "value": 2, "n": 2}, {"supplier": "Kestrel Foundry Group", "value": 1, "n": 1}]}
```
* `metric`: `count`, `sum`, `avg`, `min`, `max` or `distinct`. All but `count` need `field`; `sum` / `avg` need a number field.
* `group_by`: comma list of fields or `ext.*`. `bucket`: `day`, `week`, `month`, `quarter`, `year`, with `date_field`.
* Currency stays a group key and is never summed across currencies. Group by `currency` whenever you sum money.

---

## 4. Documents (original files)

Every received file is stored once, by its SHA-256, in the object store (Google Cloud Storage in production, CUI / ITAR in a separate restricted bucket). The database holds only the hash.

| Call | |
|---|---|
| `GET /api/documents?limit=` | Files the user may know about: `{sha256, filename, mime, size, classification, scopes, version, received_at, sealed, content_available, withheld?}` |
| `GET /api/documents/{sha256}` | One document's metadata (`404` if the user may not know it exists) |
| `GET /api/documents/{sha256}/content` | The original bytes. `403` above the user's clearance, outside their teams, or sealed before the opening. Every download is audited. |

A supplier's quote file is listed (its arrival is visible) with `sealed: true`, `content_available: false` and `withheld` until the opening.

---

## 5. Governance, audit and the AI call log

| Call | |
|---|---|
| `GET /api/governance/overview` | Bronze / Silver / Gold counts, KPIs, products, latest AI decision |
| `GET /api/governance/config` | Domains (shared, facility, sell, buy: entities, owner, steward), required fields, keys, allowed values, weights, grade bands |
| `GET /api/governance/products` · `POST …/products/{id}/certify {user, note}` | Gold data products and owner certification |
| `GET /api/governance/quarantine` · `POST …/quarantine/{id}/close {user, resolution}` | Quarantine queue (items the user may see; reasons quoting a sealed value are hidden) |
| `GET /api/governance/drill?product=&record_type=&layer=&grade=&issue=&source=&batch=&gold=` | Records behind any number, with facets |
| `GET /api/governance/record/{id}` | One record: fields, classification, scope, version, lineage (Bronze table row → document), trust issues, versions. Source rows of sealed or above-clearance loads come back as `{"_redacted": "<reason>"}`. |
| `GET /api/governance/batches` · `GET /api/governance/batch/{id}` | How each load was read; rows are withheld (`withheld`) when the user may not see them |
| `GET /api/governance/stage/{plan,filter,clean,enrich,audit,monitor}` | Data for the governance steps; `audit` includes the audit log and `chain` (the verify result) |
| `GET /api/governance/decisions` · `POST …/decisions/{id}/{accept,modify,override,clear}` | AI decision gate. A decision is stored at the classification of the data it was built from. |
| `POST /api/data/sources/{source}/delete` · `POST /api/data/delete-all` | Confirmed, audited deletion |

Governance aggregates (layer counts, trust scores per product) are data-quality figures without record values; they count all records, for the governance module.

### Tamper-evident audit
| Call | |
|---|---|
| `GET /api/audit?limit=&before=` | Entries, newest first: `{seq, at, action, user, account, detail, prev_hash, hash}`. `before` pages by `seq`. |
| `GET /api/audit/verify` | `{ok, entries, first_break, head: {seq, hash, at}, anchors: [{name, date, seq, ok, problem}]}` |

```json
{"ok": false, "entries": 4, "first_break": {"seq": 5, "expected_seq": 5, "action": "test_action",
 "problem": "content does not match its hash: the entry was edited"}, "anchors": []}
```
`hash = sha256(prev_hash + canonical JSON of {seq, at, action, user, account, detail})`. A daily anchor of the head is written to retention-locked storage, so rewriting the whole chain also shows up (`anchors[].ok = false`).

### AI call log
`GET /api/ai/calls?limit=` → every call to an external model, newest first: `{id, at, user, purpose, model, classification, status (SENT / REFUSED / FAILED), reason, payload_sha256, payload_chars, system?, payload?, response?}`.
* CUI and ITAR are always refused, by label or by a marking in the text (e.g. "CUI", "ITAR", "export-controlled"); so are sealed content and content of unknown classification. Which other classifications may go out is a pack setting (default Public and Internal).
* A refused call is logged with its reason and the payload's hash and size, **not** the payload.
* A sent call's payload and response are withheld (`withheld`) from users not cleared for its classification.

---

## 6. Alert Center

| Call | |
|---|---|
| `GET /api/alerts?status=&level=&category=` | `{counts, items}`: alerts for the user's modules. Each item: `key, level (critical / warning / info), category, subject, text, source, link, when, status (NEW / ACKNOWLEDGED / RESOLVED), owner, due, note`. `status=open` = not resolved. |
| `POST /api/alerts/{key}/{acknowledge,assign,resolve,reopen}` | Body `{user, owner?, due?, note?}`. `assign` needs `owner`, `resolve` needs `note`. Audited. |
| `GET` / `PUT /api/admin/alert-rules` · `POST /api/admin/alerts/notify` | Admin: `notify_levels`, `categories`; send now or `{"test": true}` |

Phase 1 categories: **Data quality** (quarantine, drift, stale or uncertified products) and **AI safeguards** (calls refused by the classification gate). The bid rules (deadlines, late stages, quote validity, awaiting approval) come in Phase 4.

## 7. Ask Pioneer

`POST /api/ask {question}` → `{answer, key_findings[], recommended_actions[], evidence[], confidence, decision: {id, gate, status, data_trust, model}}`. The context is the governed data the user may see (sealed values already removed); if its classification may not go to the AI, the answer comes from the rules-only path and `key_findings` says why.

## 8. Health

`GET /api/health` → `{status, ai_provider (claude / rules), storage (local / gcs)}`. Open without sign-in.

## 9. Bid workflow for one request

Stages: `New` (Received) → `Review` → `Engineering` → `Production` → `Finance` → `Bid Approval` (Create bid & approve) → `Submitted`; `No Bid` from any open stage. Each stage is approved by a named person after its checks pass (DESIGN.md section 7). Who may approve which stage is open decision 4; for now anyone who may read the RFQ with the `sell` module.

| Call | |
|---|---|
| `GET /api/opportunities/{id}/workflow` | `{stage, status, due_at, stages: [{stage, label, state (done / current / todo / stopped), entered_at, target_days, due_by, overdue, approval}], checks: [{ok, warning, text, detail}], can_approve, can_return_to[], requirements (Received to Engineering), finance (Finance to Submitted: `{costs[], total_cost, by_category, price, margin, margin_pct}`), finance_editable, no_bid, history, settings}` |
| `POST /api/opportunities/{id}/approve` | `{user, comment?}`. `409` with the failing checks in `detail`. |
| `POST /api/opportunities/{id}/return` | `{user, to_stage, reason}`. Clears that stage's approval and later ones. |
| `POST /api/opportunities/{id}/no-bid` | `{user, reason_code, reason}`; codes in `settings.no_bid_reasons` |
| `POST /api/opportunities/{id}/dispositions` | `{user, items: [{requirement_id, disposition, reason?, evidence?}]}`; `unavailable` and `clarification` need a reason |
| `GET` / `POST /api/opportunities/{id}/journal` | `{user, text, certified_no_classified: true}`; append-only |
| `GET /api/workflow/settings` | The definition in force as the workflow uses it: labels, `target_days`, `approver_groups`, `check_modes`, `due_soon_days`, no-bid reasons, dispositions, cost categories |
| `POST /api/opportunities/{id}/process-plan` | Engineering: `{user, work_card_id}` copies a work card's operations into the plan (labour = run × crew) |
| `POST /api/opportunities/{id}/delivery` | Production: `{user, date, constraint}` |
| `POST /api/opportunities/{id}/costs` · `/price` | Finance: `{user, category, amount, basis?, note?}` · `{user, total_price, first_unit_price?, additional_unit_price?, quantity?, margin_pct?}` |
| `POST /api/opportunities/{id}/costs` (several) | Finance, many lines in one save: `{user, items: [{category, amount, basis?, recurring?, note?}, ...]}`. All or nothing; an error names the line; empty rows are ignored. Ids continue from the highest used (`{id}-CE-001`, …) |
| `POST /api/opportunities/{id}/costs/{cost_element_id}/update` · `/remove` | Correct a line `{user, amount?, category?, basis?, recurring?, note?}` · take it out `{user, reason}`. Both write a new version; the old one stays as history. Removed lines leave the totals and the Finance checks. Not after Submitted or No Bid |

The view also carries `step {number, of, label, approver_group, hours_left}`, `blocking[]` (required checks not met), `may_approve` (the user is in the stage's approver group), and per check `id`, `mode` (required / advisory), `help` and `action` (which inline form fixes it: `dispositions`, `work_card`, `delivery`, `costs`, `price`, `load`).

### Workflow configuration (set up once; changes need a Manager and a Director)

| Call | |
|---|---|
| `GET /api/workflow/config` | `{configured, active {version, definition, approvals, activated_at}, proposal, changes[], history[], checks (library), stages, modes, groups, approver_roles}` |
| `POST /api/workflow/config/setup` | Configuration module. `{user, definition}`: the one-time setup, in force at once; `422` once set up |
| `POST /api/workflow/config/propose` | Configuration module. `{user, definition, reason}`: one open proposal at a time; `changes` lists what it changes |
| `POST /api/workflow/changes/{version}/approve` | `{user, role: Manager | Director, comment?}`. With sign-in on the account must be in the `Managers` / `Directors` group; the proposer can't approve; two different people. In force when both have approved. |
| `POST /api/workflow/changes/{version}/reject` | `{user, reason}`, by a Manager or a Director |

A definition: `{due_soon_days, stages: {New | Review | Engineering | Production | Finance | Bid Approval: {label, target_days, approver_group, checks: {check_id: required | advisory | off}}}}`.

Checks per stage: Received (due date; RFQ and lines loaded), Review (every mandatory requirement has a disposition, none unavailable or in open clarification), Engineering (a process plan), Production (delivery commitment and its driving constraint), Finance (every cost has an amount; prices exist), Bid Approval (named approver). The opportunity's `stage` and `status` (on time / due soon / late / late start, from the due date and the stage timers) are kept up to date on its record. Stages over target, RFQs due soon and RFQs past due appear in the Alert Center as **Bid deadlines**, only for people who may read that RFQ.

## 10. Coming in Phases 2 and 3 (planned shape, DESIGN.md section 9)

Not built yet; listed so the UI can be planned:

```
/api/opportunities                     list (dashboard filters), create
/api/opportunities/{id}                detail, stage, team
/api/opportunities/{id}/no-bid         POST {reason}
/api/opportunities/{id}/journal        GET, POST {text, certified_no_classified}
/api/tenders/{id}/requirements         GET (compliance matrix), dispositions PATCH
/api/extraction/{doc_id}/candidates    GET; /accept /reject /edit
/api/bids/{id}/versions                GET, POST (new revision from n)
/api/bid-versions/{id}/process-plan    GET, POST lines (from work card), PATCH, DELETE
/api/bid-versions/{id}/feasibility     POST run material + capacity check
/api/bid-versions/{id}/costs           GET cost build-up with lineage
/api/bid-versions/{id}/approve         POST {decision, return_to_stage?}
/api/bid-versions/{id}/package         GET response + quotation (+ internal report)
/api/bid-versions/{id}/submissions     POST (idempotency key), GET
/api/sourcing-events ...               create, publish, invite, responses
/api/sourcing-events/{id}/open         POST (audited unseal)
/api/sourcing-events/{id}/comparison   GET (redacted before opening)
/api/sourcing-events/{id}/scores       POST (requires COI declaration)
/api/sourcing-events/{id}/award        POST
/api/lineage/{entity}/{id}
```
Until then, every Phase 2/3 entity is already readable (and loadable) through sections 2 and 3.

## Not in the API yet
* **The workflow** (stages, gates, approvals, versions, submission): Phase 2.
* **Late bids and encryption of prices at rest**: Phase 3.
* **Document reading** (text, OCR, title blocks, requirement extraction and review): Phase 2. Files are stored and registered now.
* **Retention disposal**: the rules are carried on records; the reviewed disposal job is not built.
* **Saved views**: front-end dashboards and filters are not stored server-side.

## Response and Quotation, with approval (`app/responses.py`)

A Response (cover, table of contents, numbered sections) and a Quotation are generated from a template once the RFQ is
set to BID and priced: workflow stage *Bid Approval* or *Submitted*, not No Bid. Each generation is a new revision with a
snapshot of the RFQ, so later changes to the bid don't silently change an approved document. Earlier unsent revisions
are superseded.

| Method | Path | Body / query | Notes |
|---|---|---|---|
| GET | `/api/response-templates` | `include_archived?` | templates (default first), section `kinds`, `placeholders` |
| GET | `/api/response-templates/{template_id}` | | |
| POST | `/api/response-templates` | `{user, template, is_default?}` | configuration module; validated (unknown `{{placeholders}}` refused) |
| PUT | `/api/response-templates/{template_id}` | `{user, template, is_default?}` | each save is a new template version (audited) |
| POST | `/api/response-templates/{template_id}/default` / `/archive` | `{user}` | the default can't be archived; templates are never deleted |
| POST | `/api/response-templates/{template_id}/preview` | `{template?, which: response\|quotation}` | HTML filled with fictional sample data; `template` previews unsaved edits |
| GET | `/api/opportunities/{id}/responses` | | `ready`, `why_not`, `responses` (newest first), `templates`, `email_configured`, `approver_group` |
| POST | `/api/opportunities/{id}/responses` | `{user, template_id?}` | generate; 409 if not ready; 403 if the user can't see every record it draws on |
| GET | `/api/responses/{rid}` | | with `snapshot` and `template` |
| GET | `/api/responses/{rid}/preview` | `doc=response\|quotation` | HTML; DRAFT watermark until approved |
| GET | `/api/responses/{rid}/download` | `doc`, `format=pdf\|html`, `user?` | attachment; audited (`response_downloaded`); `-DRAFT` in the file name until approved |
| POST | `/api/responses/{rid}/submit` | `{user, comment?}` | draft / returned → awaiting approval |
| POST | `/api/responses/{rid}/approve` | `{user, comment?}` | not the preparer or submitter; the Bid Approval approver group when one is configured |
| POST | `/api/responses/{rid}/return` | `{user, reason}` | → returned |
| GET | `/api/responses/{rid}/email` | | the email as the template words it, to the buyer; `blocked` (CUI / ITAR) |
| POST | `/api/responses/{rid}/send` | `{user, to, cc?, subject?, message?, idempotency_key?}` | approved only; both PDFs attached; same key never sends twice; a failed send is recorded and can be retried |
| POST | `/api/responses/{rid}/record-submission` | `{user, channel, receipt_reference, idempotency_key?}` | submitted outside Pioneer (portal, hand delivery, …) |

Section kinds: `text` (placeholders; a blank line starts a paragraph, `- ` starts a bullet), `line_items`, `requirements`
(compliance matrix from the dispositions), `delivery`, `pricing`, `contact`. The cover takes the logo, address and contact
from the company profile; a template can override the contact.

Status: `draft → awaiting approval → approved → sent` (or `returned`; `superseded` by a newer revision). Every send is a
`submission` record. The PDFs sent are kept in the object store with their classification. The response's classification
is the highest of what it contains and is never lower than Commercially confidential. CUI / ITAR responses are not emailed
unless `RESPONSE_EMAIL_ALLOW_CUI=true`. Email uses `SMTP_HOST`, `SMTP_PORT`, `SMTP_STARTTLS`, `SMTP_USER`, `SMTP_PASSWORD`
and `RESPONSE_EMAIL_FROM`.

The workflow check `response_approved` (Bid Approval stage) is *advisory* by default. A Manager and a Director can make it
*required* through a workflow change.
