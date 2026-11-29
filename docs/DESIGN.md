# Pioneer: design

Status: draft for review, 29 Nov 2026. Nothing beyond the Phase 1 core is built until this is agreed.

Sources this design is built from:

- `Pioneer_Kickoff_Brief.md`: scope, reuse from Maestro-SC, governance needs, phases.
- `Bid-management-Storyboard.pdf`: 15 screens of the facility bid workflow (dashboard, Review, Engineering, Production, Finance, Create Bid, Journal) and the matching screen that feeds it.
- `Quote_Creation_Workflow.docx`: the seven quote steps, each with an acceptance check, the decision flow, and the open business decisions.
- `Creating a Bid from CMXG Perspective.docx`: how a depot actually builds a bid today (can't-do clues, material, work cards, hours, rates).
- Maestro-SC `main` (`sjibkate-bot/maestro`): read for structure only.

---

## 1. What Pioneer is

One platform for both sides of bidding, on one governed data foundation.

| Side | Who we are | Core object | Ends in |
|---|---|---|---|
| **Sell** | A supplier answering a customer (e.g. a depot answering a DLA RFQ for the US Air Force, or a commercial RFP) | `opportunity` → `bid` → `bid_version` | A submitted, approved quotation and bid response; then won/lost |
| **Buy** | A buyer asking suppliers (material, subcontract operations, purchased parts) | `sourcing_event` → `supplier_bid` | An award |
| **Link** | The supplier quote becomes a cost in our bid | `supplier_bid_line` → `cost_element` | Margin that moves when a supplier price moves |

The storyboard shows the sell side from a manufacturing facility's view, and it already implies the buy side: the 76th CMXG match analysis recommends "establish a qualified foundry partner" and "verify subcontracted radiographic inspection". Those are sourcing events whose quotes feed the bid's cost. That is the link in a real case, and it will be the demo storyline (section 10).

### The quote workflow (from the storyboard and the workflow document)

```
Capture RFQ ─► Review: mandatory requirements covered? ──gap──► resolve gap / clarification ──unresolved──► NO BID (+reason)
                       │ yes                         ◄─resolved─┘
                       ▼
               Engineering: process plan from reusable work cards, hours
                       ▼
               Production: material + capacity ─► delivery feasible? ──exception──► substitute / permitted alternative ──none──► NO BID
                       │ yes                                              └─permitted─► back to Production
                       ▼
               Finance: effective-dated rates, material, subcontract ─► price
                       ▼
               Create Bid: response + quotation from ONE revision ─► approval ─► submit + receipt
                       (approver asks for changes ─► back to the responsible stage; affected checks re-run)
```

Stages as the storyboard names them: **New → Review → Engineering → Production → Finance → Bid Approval**, with **No Bid**, **Journal**, **Close** and **Approve/Finish** available on every stage.

---

## 2. Architecture

Same shape as Maestro-SC, so the copied code keeps working:

- **FastAPI** application, Python 3.12, **MongoDB** (pymongo; mongomock for tests and demos).
- **Object storage**: Google Cloud Storage for original files, addressed by SHA-256. A local-disk backend with the same interface for development and tests.
- **AI**: Claude through `app/ai/`, always behind the classification gate (section 6.5). Rules first; AI optional.
- **One-VM GCP deployment** (Caddy for HTTPS, Secret Manager), copied from `deploy/gcp/`.
- **Simple server-rendered screens** for demos in `web/`; the real UI is built by a front-end developer against `docs/FRONTEND_API.md`.

### Package layout

```
app/
  main.py            routes only; thin
  config.py  db.py
  storage.py         NEW  object store (GCS / local), put/get by hash
  # copied from Maestro-SC, then adapted
  studio.py          batches, source objects, Mapping Studio, profiles, drift, publish runs, delete
  registry.py packs.py packs/pioneer_core.json, packs/defense.json, packs/commercial.json
  governance.py      Bronze/Silver/Gold, trust, quarantine, certification, lineage, AI decision gate
  dataapi.py         generic records / summary / aggregate  (now calls access.py on every read)
  auth.py            sign-in, groups → modules, lockout, sign-in log (+ user attributes, section 6.2)
  alerts.py          Alert Center (bid rules replace supply/fleet rules)
  ai/provider.py ai/claude.py
  connectors/        files, remote API pull (MQTT kept but not used yet)
  # new for Pioneer
  access.py          ONE policy point: need-to-know, classification, sealed-bid redaction
  audit.py           hash-chained audit log + verify
  documents.py       tender/TDP intake: text + page map, versions, amendments
  extraction.py      requirement / deadline extraction → review queue (Mapping-Studio style)
  workflow.py        stage machine, gates, approvals, revisions
  sell/              opportunity, review, process plan, material & capacity, pricing, package, submission
  buy/               sourcing events, sealed opening, comparison, scoring, award
  link.py            supplier quote → cost element, margin impact
  fx.py units.py     currency and unit normalisation
web/                 demo screens
tests/
docs/DESIGN.md FRONTEND_API.md DEPLOY_GCP.md
```

### Not copied

`supply_risk.py`, `amxg.py`, `pdm.py`, `risk_feeds.py`, `analytics.py` (Maestro-specific), `modules.py` modes for amxg/depot/fleet, `web/maestro.html`, `supply.html`, `amxg.js`, and the supply/fleet/depot/risk entities in `models.py` and `governance.DEFAULT_CONFIG["domains"]`. Their tests (`test_amxg`, `test_supply`, `test_feeds`, `test_maestro`, `test_industry_views`) are not copied. The four Maestro packs are replaced by Pioneer packs.

---

## 3. Data model

Entities are data (registry + packs), as in Maestro-SC. `pioneer_core.json` defines the entities below; `defense.json` adds the government fields and labels (NSN, NIIN, CAGE, DFARS/FAR clauses, ITAR); `commercial.json` gives commercial names.

**Fields every record carries** (in addition to Maestro's `record_type, source_id, source_type, batch_id, ingested_at, attributes`):

| Field | Purpose |
|---|---|
| `classification` | Public, Internal, Commercially confidential, CUI, ITAR / export-controlled. Inherits the highest of its sources; can be raised, lowered only by an owner with a reason. |
| `scope` | `{opportunity_id}` or `{sourcing_event_id}` for need-to-know; empty means organisation-wide. |
| `version`, `supersedes` | Versioned entities never overwrite: a change writes a new version. |
| `lineage` | List of `{entity, id, version, locator}` the record was derived from (document page/paragraph, source row, supplier quote line). |
| `retention` | Rule id and the date the record may be disposed of. |

### 3.1 Shared

| Entity | Key fields | Notes |
|---|---|---|
| `organisation` | name, kind (customer / supplier / own_facility / agency), CAGE, DUNS/UEI, country, certifications (AS9100, ITAR-registered…) | Our own facilities are organisations of kind `own_facility` (e.g. a depot). The header facility switcher in the storyboard. |
| `contact` | organisation, name, role, email, phone | Buyer on an RFQ is a contact. |
| `document` | sha256, filename, mime, size, storage_uri, version, supersedes, classification, page_count, text_status | Every file lands here first (Bronze). Same hash = same document; no duplicate. |
| `user`, `team` | from `auth.py` + attributes (section 6.2) | A team is a set of users with a role on an opportunity or event. |
| `journal_entry` | scope, author, at, text, certified_no_classified | Storyboard Journal: saving requires the "no classified information" certification. Append-only. |

### 3.2 Facility capability and capacity (needed by Review, Engineering and Production)

| Entity | Key fields |
|---|---|
| `capability` | facility, category (Machining, Fabrication, Inspection, Heat treatment, Finishing, …), process, spec/standard, limits (material, size, tolerance), evidence, valid_until |
| `work_center` / `machine` | facility, RCC, name, rate_class, calendar |
| `skill` | code (MQ, AS, AJ, DJ…), description, rate_class |
| `tool` | code, description, rate_class |
| `work_card` | facility, part or process family, operations[] (seq, RCC, machine, skill, tool, gate, crew, setup_hrs, setup_basis, run_hrs_per_unit, inspection/subcontract flag, description), version | Reusable library. Copied into a bid, never edited in place. |
| `labor_rate` / `machine_rate` / `tool_rate` | rate_class, amount, currency, effective_from, effective_to, owner, approved_by | Effective-dated; owned by the rate owner (Finance) |
| `material_item` | part#, NSN, description, UI, unit_cost, on_hand, expected_receipts[], lead_time_days | From ERP loads through Mapping Studio |
| `capacity_slot` | work_center, date, available_hrs, committed_hrs | Source to be confirmed (open decision 1) |

### 3.3 Sell side

| Entity | Key fields | Notes |
|---|---|---|
| `opportunity` | customer, title, source (shared queue / matching / portal / manual), facility, stage, owner, team, due_at (with time zone), status (on time / due soon / late), match {score, met, possible, needed} | One per facility per RFQ. Storyboard dashboard row. |
| `tender` (RFQ) | opportunity, rfq_number, **revision**, issued_by, buyer contact, issue_date, response_due_at, delivery_requested, contract type (FFP…), FOB, inspection/acceptance point, destination | Re-importing the same `rfq_number + revision` returns the existing record (acceptance check 1). |
| `tender_line` | tender, part#, NSN, NIIN, description, quantity, UOM, delivery schedule (e.g. 180 days ARO), drawing ref + rev, CAGE, source control, end item | |
| `tender_document` | tender, document, role (RFQ, TDP drawing, QAP, spec, amendment), version | TDP files tab |
| `requirement` | tender, ref (REQ-…), section, category (materials, dimensions, processes, standards, GD&T, specifications, features, inspection, QA, packaging, marking, certification), text, mandatory (shall/must), value/unit, source locator (doc, page, paragraph), extraction {method, confidence, reviewed_by} | One row per "shall"; drives the compliance matrix and the capability review |
| `requirement_disposition` | requirement, bid_version, disposition (in-house / qualified subcontract / clarification / unavailable), evidence (capability id, document), decided_by, reason | Storyboard Capabilities Met / Possible / Needed. An unresolved mandatory requirement blocks the Review gate whatever the match score says (acceptance check 2). |
| `bid` | opportunity, facility, current_version, decision (bid / no-bid), no_bid_reason, no_bid_by | |
| `bid_version` | bid, number, kind (draft / review / submitted / clarification response / BAFO), state, frozen_at, totals {first_unit, additional_unit, total, hours, material}, delivery_commitment {date, driving_constraint} | Frozen when approved; any change after that is a new version needing approval. |
| `process_plan_line` | bid_version, seq, copied_from {work_card, version, op}, RCC, machine, skill, tool, gate, crew, setup_hrs, setup_basis (per lot / per unit / once), run_hrs_per_unit, labor_hrs, machine_hrs, description, internal_only | Labor hrs = run × crew; machine hrs = run per machine. 30 min run with 2 operators = 1.0 labor-hour and 0.5 machine-hour per unit (acceptance check 3). |
| `material_line` | bid_version, part#, NSN, qty, UI, UF% (usage factor), unit_cost, source (stock / receipt / purchase / supplier quote), availability_date, substitute {proposed, customer_decision, decided_at} | Storyboard Finance "Material" grid |
| `cost_element` | bid_version, category (raw material, sub-component, purchased part, consumable, direct labor, indirect labor, machining/forming, heat treat/finish, tooling & fixtures, machine depreciation, subcontract, other), recurring / non-recurring, basis (hours × rate, qty × unit cost, quote), amount, currency, rate_ref, lineage | Storyboard Cost Lookup tree; every cost traceable to its source (acceptance check 5) |
| `price_line` | bid_version, tender_line, quantity break, first_unit_price, additional_unit_price, total, margin, cost_elements[] | JOQ / first unit / additional units in the Job Process Plan Report |
| `approval` | subject (bid / bid_version), gate (bid-no-bid, review, pricing, final), approver, decision, comments, at | Return-for-change sends the version back to a named stage |
| `answer`, `content_library_item` | requirement → answer text, library item, version, approved_by, classification | Narrative responses (more common in commercial RFPs) |
| `bid_template` | name, kind, sections, layout | "Select a Bid Template" screen |
| `submission` | bid_version, channel (portal / email / manual), submitted_by, at, receipt/reference, status (pending / confirmed / failed), idempotency_key | Failed stays visible and retryable; a confirmed one is not duplicated (acceptance check 7) |
| `clarification` | tender, direction (asked / received), question, answer, affects (requirements[]), at | A clarification can trigger a new bid_version |
| `competitor`, `outcome`, `past_performance` | outcome: won/lost, reason, winning price if known, lessons | Bid History; win rate and price benchmarks in Phase 4 |

### 3.4 Buy side

| Entity | Key fields |
|---|---|
| `sourcing_event` | kind (RFQ / RFP / tender), title, owner, team, opens_at, **opening_at**, closes_at, state (draft / published / closed / opened / evaluating / awarded), linked bid_version (optional), sealed (true by default) |
| `event_line` | event, item / service, qty, UOM, need date, spec reference, linked material_line or process_plan_line (subcontract op) |
| `invited_supplier` | event, organisation, invited_at, acknowledged, declined |
| `supplier_bid` | event, supplier, version, received_at, document, mapping_profile, state (received / withdrawn / superseded) |
| `supplier_bid_line` | supplier_bid, event_line, unit_price {amount, currency, original}, converted {amount, base_currency, fx_rate_ref}, lead_time_days, MOQ, validity_until, Incoterm + place, UOM {original, normalised, factor}, notes, **sealed** |
| `evaluation_criterion` | event, name (price, lead time, quality, past performance…), weight, scale, mandatory |
| `score` | criterion, supplier_bid, evaluator, value, rationale |
| `coi_declaration` | event, evaluator, declared_at, conflicts (none / described), accepted_by |
| `award` | event, event_line(s), supplier_bid_line, quantity, approved_by, at, rationale |

### 3.5 Link

`cost_element.lineage` points at `supplier_bid_line {id, version}`. When a supplier bid is revised (new version), `link.py` recomputes the affected cost elements in every **unfrozen** bid_version and shows the margin change; a frozen (approved/submitted) version is not changed. Instead an alert offers a new revision.

### 3.6 Versions

Bids, supplier bids, tender documents, work cards and rates are versioned. A version is immutable once frozen. "Edit" means "create version n+1 from version n". The approved revision carries a snapshot of the rates, estimates and delivery commitment it used (acceptance check 6).

---

## 4. Storage

- **MongoDB** collections as in Maestro-SC (`raw` Bronze rows, `records` Silver/Gold, `studio_*`, `audit`, `governance_*`) plus one collection per Pioneer workflow entity that needs transactional updates (`bids`, `bid_versions`, `sourcing_events`, `supplier_bids`…). Workflow entities are still readable through the generic data API.
- **Object storage**: `gs://<bucket>/sha256/<aa>/<hash>`. The `document` record holds the hash; Bronze holds the hash, never the bytes. Bucket with uniform access, CMEK optional, object retention matching the retention rules. CUI/ITAR documents go to a separate bucket with tighter IAM.
- **Large documents**: text extracted page by page into `document_pages` (doc hash, page, text, layout blocks). Extraction runs in a background job, so an upload returns immediately.
- **Incremental loads**: unchanged files are skipped by hash; changed rows by Maestro's row fingerprint; supplier sheets re-loaded as a new `supplier_bid` version, never an overwrite.

---

## 5. Ingestion flows

All flows start the same way: file → hash → `document` (Bronze) → object store → staging → review → publish. The Mapping Studio pattern (suggest → person accepts / ignores / extends → saved profile → publish through the trust gate) is reused for every flow.

### 5.1 RFQ capture
1. Sources: shared RFQ queue file/API drop, matching hand-off ("Submit for Bid" on the matching screen), manual entry, later SAM.gov / e-procurement APIs and email intake.
2. Key = `issuer + rfq_number + revision`. A known key returns the existing opportunity for that facility; a new revision of a known RFQ creates a tender revision and flags changed lines and dates.
3. Response due date and requested delivery date are validated separately (due must be in the future and carry a time zone; delivery is a date or "N days ARO").

### 5.2 Document intake: the main ingestion path

Reading PDF files and drawings is the main way data enters Pioneer. It must work for **any industry** (aerospace, defense, automotive, industrial equipment, construction, life sciences…). It must also work for **any issuer**: government (federal agencies, defense logistics, state and local) or private companies.

**What arrives**

| Kind | Examples | What Pioneer extracts |
|---|---|---|
| Solicitation / RFQ / RFP | Government forms and sections (cover form, line items/CLINs, statement of work, instructions to offerors, evaluation criteria, clauses); private RFQ letters, RFP packs, buyer Excel line sheets | Issuer, buyer, RFQ number and revision, dates and times with time zone, line items (part, quantity, unit, delivery), delivery and inspection terms, evaluation criteria, submission instructions, mandatory clauses and certifications |
| Statement of work / specification | Narrative PDF or Word | One requirement per "shall/must", with section and page |
| **Engineering drawings** | Native (vector) PDF, scanned PDF, TIFF, multi-sheet drawings | Title block (part number, title, drawing number, revision, sheet x of y, CAGE/company code, scale, units, date); revision block; material and specification callouts; finish and heat treatment; general tolerances; notes (numbered notes become requirements); GD&T frames and critical dimensions; bill of materials / parts list on assembly drawings |
| Quality / inspection documents | QAP, inspection plans, first-article requirements | Applicable documents list, inspection and certification requirements |
| Supplier quotes | PDF quotes as well as spreadsheets | Feed `supplier_bid_line` through the same review screen |

**How it is read**

1. **Classify the file first**: native-text PDF, scanned PDF, image/TIFF, Word, Excel. Then classify each page as cover/form, text, table, or drawing sheet.
2. **Text layer**: `pdfplumber` (text with positions, tables) and `python-docx`. Positions are kept so every extracted value can point back to a page and a box on that page.
3. **OCR for scans and TIFF drawings** runs locally, so it works on CUI/ITAR files (Tesseract or an equivalent on the server). This moves OCR from Phase 4 into Phase 2.
4. **Drawing reading**: find the title block, revision block, notes and parts list by layout. Reading them with rules gives part number, revision and material. Reading notes and callouts uses AI vision where the classification allows it (section 6.5). For CUI/ITAR drawings, a local-only path is used (decision 10).
5. **Industry-neutral rules, industry packs for vocabulary**: the extraction engine is the same for every industry. Each pack supplies the spec families (e.g. MIL/ASTM/SAE/AMS for aerospace, ISO/DIN for industrial, ASME for pressure equipment), the requirement categories, and the issuer form layouts (e.g. government solicitation forms). A new industry is a new pack, not new code.
6. **Saved document profiles**, like Mapping Studio profiles: once a person has corrected the reading of a given issuer's RFQ layout or a given company's title block, the profile is reused next time.
7. **Requirement Review screen** (Mapping-Studio style): each extracted value or requirement is shown next to the highlighted region of the page or drawing, with its confidence and the method that produced it (rule, OCR, AI). The reviewer can Accept, Edit, Reject or Merge it. Nothing rule-, OCR- or AI-extracted reaches Gold until a person accepts it; the acceptance is the decision-gate record.
8. **Revisions**: a new drawing revision or RFQ amendment is matched to the earlier version by part/drawing number. The differences (changed notes, dimensions, dates, quantities) are shown, and any bid version that used the old revision is flagged.

### 5.3 Supplier bid spreadsheets
1. Upload into a sourcing event as a batch; Mapping Studio maps columns to `supplier_bid_line` fields.
2. A saved **profile per supplier** (keyed by supplier + column fingerprint) applies automatically next time; drift (new/missing columns) sends it back to review.
3. Normalisation, keeping the original next to the converted value: currency via effective-dated `fx_rate` (source and date recorded), units via `units.py` factors, Incoterms parsed into term + place.
4. Lines are stored **sealed** until the event's opening (section 6.3).

### 5.4 Reference data
Work cards, rates, materials/stock, capability profiles and capacity come in through the ordinary Maestro batch + Mapping Studio flow, with saved profiles per source system.

---

## 6. Governance

Kept from Maestro-SC: Bronze/Silver/Gold, trust score and grades A–D, quarantine with SLA, certification of data products by owners, lineage to the source row, audit log, AI decision gate, drift detection, guarded delete. Added for bids:

### 6.1 One policy point
`access.py` decides every read and write. The generic data API, governance drill-downs, record detail, exports, alerts, search and AI context-building all call it. No route reads Mongo for these entities without it; a test walks every registered route and checks this.

`can(user, action, record) → allow | deny | redact(fields)`

### 6.2 Need-to-know and classification
- User attributes added to `auth.py`: `clearances` (which classifications they may see), `us_person` (for ITAR), `cui_trained`, facility memberships.
- Access requires **all** of: module (from groups, as today) + scope membership (team on the opportunity or sourcing event, or org-wide role) + clearance for the record's classification.
- Admins manage users but do **not** get automatic access to scoped or sealed content.
- Lists and aggregates count only what the user may see, so totals do not leak.

### 6.3 Sealed bids
- Before `opening_at`, `supplier_bid_line` price, lead time and terms are redacted for everyone, in the API (`access.py`), including the event owner and admins. Suppliers' names and "bid received" are visible.
- After `opening_at`, an **opening** action by an authorised opener (optionally two people) unseals the event. The opening is audited (who, when, which bids).
- Prices are encrypted at rest with a key held in Secret Manager and only decrypted after opening (Phase 3), so database access alone does not reveal them.
- Late bids are recorded with their timestamp and flagged; accepting one is an audited decision.

### 6.4 Tamper-evident audit
`audit.py`: every entry stores `seq`, `prev_hash`, `hash = sha256(prev_hash + canonical JSON of the entry)`. `GET /api/audit/verify` walks the chain and reports the first break. The head hash is written daily to a retention-locked GCS object, so rewriting the whole chain is also detectable. Every Maestro `governance.audit()` call goes through it.

### 6.5 AI safeguards
- Before any external AI call, `access.py` checks the classification of everything in the prompt. **CUI and ITAR never go to an external model**; the call is refused and the rules-only path is used. Which other classifications may go out is a per-pack setting (default: Public and Internal only).
- Every AI call is logged: who, purpose, model, classification, the full payload sent and the response, stored at the payload's classification.
- AI outputs are suggestions; they pass the decision gate and need a person's acceptance before Gold.

### 6.6 Lineage
Answer → requirement → tender document page. Price line → cost elements → rate version / material item / supplier bid line version → supplier document. Exposed as `GET /api/lineage/{entity}/{id}`.

### 6.7 Retention, conflict of interest, journal
- Retention rules per customer and contract (e.g. FAR 4.703: keep 3 years after final payment), applied to records and documents; disposal is a reviewed, audited job, never automatic deletion.
- Evaluators sign a conflict-of-interest declaration per event before they can score; a declared conflict blocks scoring until an owner decides.
- Journal entries require the "no classified information" certification (storyboard).

---

## 7. Workflow rules (sell side)

| Gate | Rule |
|---|---|
| Review → Engineering | Every mandatory requirement has a disposition other than "unavailable" or open "clarification". Match score never overrides this. |
| No Bid (any stage) | Decision maker and reason required; reason from a list + free text. |
| Engineering → Production | Process plan has at least one line; every line comes from a work card or is marked "new" with an author. |
| Production → Finance | Earliest feasible delivery date and its driving constraint are computed; if it misses the requested date, a recorded customer decision on a substitute or permitted alternative exists. Changing quantity, material or routing clears this and re-runs the check. |
| Finance → Bid Approval | All required rates and costs present (missing rates block final approval); recurring / non-recurring rules applied where first-unit and additional-unit pricing is requested. |
| Approval | Approver may approve or return to a named stage; a return clears that stage's gate and every later one. |
| Package | Bid response and quotation generated from the same frozen version; machine assignments and internal costs stay in the internal Job Process Plan. Both agree on quantity, price and delivery (checked). |
| Submission | Idempotent per version; failed submissions stay listed and retryable. |

Status for the dashboard (on time / due soon / late / late start) is computed from each stage's target dates, configurable per facility.

---

## 8. Screens

Demo screens (simple HTML in `web/`, like Maestro-SC); the front-end developer builds the final ones from the API.

| Screen | From | Phase |
|---|---|---|
| Sign in, request access, admin users/groups | Maestro | 1 |
| Data loading: batches, Mapping Studio, profiles, publish runs | Maestro | 1 |
| Governance: trust, quarantine, certification, audit verify, AI call log | Maestro + new | 1 |
| Bid dashboard: KPI tiles (late starts, in progress, late, incomplete), RFQs by bid step with on-time/due-soon/late counts, RFQ list, status charts, Bid History | Storyboard p.4 | 2 |
| Bid workspace header: part, stage tabs (Review, Engineering, Production, Finance, Create Bid), No Bid / Journal / Close / Approve | Storyboard | 2 |
| Review: RFQ summary, item, technical requirements, certifications, compliance matrix | p.13 | 2 |
| Engineering: match details (met / possible / needed), manufacturing requirements by category, TDP file viewer | p.2, 5, 8 | 2 |
| Requirement Review (extraction acceptance) | new | 2 |
| Production: capabilities met + process plan grid (from work cards), material and capacity check | p.6–7 | 2 |
| Finance: cost lookup tree, process plan costed with machine/skill/tool rates, material grid | p.9–10 | 2 |
| Create Bid: template choice, Job Process Plan Report, quotation preview | p.12, 14 | 2 |
| Journal | p.11 | 2 |
| Sourcing events, supplier responses, sealed opening, comparison, scoring, award | new | 3 |
| Margin impact of supplier price change | new | 3 |
| Alert Center: deadlines, late stages, quote validity expiring, awaiting approval | Maestro | 4 |

---

## 9. API shape (for `docs/FRONTEND_API.md`)

Kept: `/api/auth/*`, `/api/admin/*`, `/api/batches*`, `/api/objects/*`, `/api/entities`, `/api/data/{entity}/records|summary|aggregate`, `/api/governance/*`, `/api/alerts*`.

Added (indicative):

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
/api/audit/verify
/api/ai/calls
```

---

## 10. Demo data set (all fictional)

The storyboard uses real organisation and person names (DLA, 76th CMXG, a named DLA buyer with an email address). The demo set uses **fictional** ones only:

- Our side: "Northfield Precision Works", two facilities (a machining facility and a fabrication facility), capability profiles, 40 work cards, effective-dated rates, stock.
- Customers: a fictional government agency ("Federal Logistics Agency"), a fictional air wing as end user, and two commercial customers.
- RFQs: ~90 across the six stages so the dashboard is populated, plus one fully worked example modelled on the storyboard's bracket assembly (fictional part number, NSN-format but made-up number, made-up drawing and QAP).
- Suppliers: a casting foundry, an NDT/radiography house, a raw-material distributor, a finishing/anodise shop; two to three quotes each in different spreadsheet layouts and currencies (USD, EUR, GBP), one revised quote to show the margin effect.
- Classification spread: Public, Internal, Commercially confidential and CUI examples, to show redaction and the AI block.

---

## 11. Phases

| Phase | Delivers | Done when |
|---|---|---|
| **1. Core** | Maestro foundation copied and stripped; `pioneer_core` + `defense` + `commercial` packs; `storage.py`; `access.py` (need-to-know, classification, sealed redaction); `audit.py` hash chain; AI classification gate + call log; demo data loader; tests | Tests green; a sealed price cannot be read through any route before opening; audit verify detects an edited entry; CUI text is refused by the AI gate |
| **2. Sell side** | RFQ capture with revision de-dup; document intake for RFQs, specifications and drawings (local OCR, title block and notes reading, revision diff) + review; capability review and dispositions; process plan from work cards; material and capacity feasibility; pricing with effective-dated rates; approvals and revisions; package generation; submission tracking; dashboard; journal | Every acceptance check in `Quote_Creation_Workflow.docx` is a passing test |
| **3. Buy side + link** | Sourcing events, invitations, supplier bid intake with per-supplier profiles, FX/units/Incoterms, sealed opening with encryption at rest, comparison, weighted scoring with COI, award, link to cost elements, margin impact | A revised supplier quote changes margin on an open bid version and raises an alert on a frozen one |
| **4. Analytics and alerts** | Alert rules (deadlines, late stages, quote validity, awaiting approval), win rate, price benchmarks, outcome capture, AI-assisted answer drafting from the content library (classification-gated), SAM.gov / portal and email intake | |

---

## 12. Decisions needed from you

From `Quote_Creation_Workflow.docx` ("business decisions for the first release") and from this design:

1. **Capacity data source.** Where do resource calendars and existing commitments come from (scheduling system export, ERP, or entered in Pioneer)? Proposed start: a dated availability check from a loaded capacity file, no capacity hold.
2. **Temporary capacity hold** when quoting: yes / no / later?
3. **Permitted delivery alternatives** per RFQ type, and who records the customer's decision on a substitute.
4. **Who approves quote revisions** (per facility? per value threshold?).
5. **How Pioneer records customer receipt** of a submission (portal reference, email confirmation, manual).
6. **Matching**: the storyboard's OIB Matching is a separate module that hands RFQs to Bid Management. Should Pioneer (a) only receive match results, or (b) also include a simple rules-based capability match of requirements against capability profiles? Proposed: (a) in Phase 2, (b) later.
7. **Which classifications may go to external AI** by default: proposed Public and Internal only; Commercially confidential opt-in per pack.
8. **Two-person sealed opening**: required, optional per event, or not needed?
9. **Base currency** for the demo and default FX source.
10. **Reading CUI/ITAR drawings.** These cannot go to an external AI. Options: (a) local OCR and rules only, with more human review; (b) an AI model hosted inside an accredited environment (e.g. a government cloud region); (c) both, chosen per deployment. Proposed: (a) now, with the design leaving room for (b).
11. **Sample documents.** A handful of real-shaped but non-sensitive RFQs and drawings from two or three industries (native and scanned) to build and test extraction against.
