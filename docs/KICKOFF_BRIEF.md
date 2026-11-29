# Pioneer: kickoff brief for a new Claude Code session

Paste everything below the line into the first message of the new session.

---

We're building **Pioneer**, a bid management platform, in this repository (`sjibkate-bot/pioneer`). It is a separate product from Maestro-SC (`sjibkate-bot/maestro`), but it should reuse Maestro-SC's data foundation: ingestion, storage and data governance. Read the Maestro-SC repository for that code; copy what we need into Pioneer and own it here. Don't change the Maestro-SC repository.

## What Pioneer does: both sides of bidding

1. **Sell side: our bids to customers.** Opportunity pipeline, bid / no-bid decision, tender documents, requirements and compliance matrix, answers from a content library, pricing and cost build-up, review and approval gates, submission, clarification questions, revisions and best-and-final offers, win/loss and lessons learned.
2. **Buy side: supplier bids to us.** Sourcing events (RFQ, RFP, tender), line items, invited suppliers, supplier responses (price, lead time, minimum order quantity, validity, currency, Incoterms), sealed opening, side-by-side comparison, weighted scoring, clarifications, award.
3. **The link between them.** Supplier quotes from a sourcing event roll up into the cost of our own bid, so a price change from a supplier shows its effect on our bid margin.

Customers range from government and defense tenders (for example Air Force) to commercial. Industry-neutral, like Maestro-SC.

## Reuse from Maestro-SC (copy, then adapt)

| Maestro-SC file | What it gives Pioneer |
|---|---|
| `app/studio.py` | Load batches of files (CSV, Excel sheets, JSON, PDF), source objects, field profiles, Mapping Studio (accept / ignore / extension), saved mapping profiles, drift, validate-govern-publish runs, delete a batch or a table |
| `app/registry.py`, `app/packs.py`, `app/packs/*.json` | Entities as data (fields, keys, synonyms, allowed values, versions), industry packs, governance labels per pack |
| `app/governance.py` | Bronze / Silver / Gold layers, trust score and grades A–D, quarantine, certification by data owners, lineage to the source row, audit log, AI decision gate |
| `app/dataapi.py` | One generic data API for every entity (records, summary, aggregate) |
| `app/auth.py` | Sign-in, request access, admin-issued passcode resets, groups → modules, lockout, sign-in log |
| `app/alerts.py` | Alert Center pattern: computed alerts, acknowledge / assign / resolve, rules, Teams/Slack/email notifications |
| `app/ai/provider.py`, `app/ai/claude.py` | Column classification with rules first and Claude optional; Claude with server-side refusal fallbacks |
| `app/connectors/` | File, API pull and MQTT ingestion |
| `deploy/gcp/`, `docs/DEPLOY_GCP.md` | One-VM Google Cloud deployment with HTTPS and Secret Manager |
| `tests/` | Test style: mongomock, sign-in off by default (`tests/conftest.py`) |

**Don't copy** the supply-chain and MRO modules: `supply_risk.py`, `amxg.py`, `pdm.py`, `risk_feeds.py`, and the Maestro screens (`web/maestro.html`, `supply.html`, `amxg.js`). Remove Maestro-specific entities from the core model.

## Data model to start from (refine it in the design)

- **Shared:** organisation (customer or supplier), contact, document (every file kept in Bronze, with hash and version), user, team.
- **Sell side:** opportunity, tender, tender_document, requirement (one row per "shall" statement; feeds the compliance matrix), answer and content_library_item, bid, bid_version (draft, review, BAFO), cost_element and price_line, approval (bid/no-bid, pricing, final), submission, clarification, competitor, outcome (won/lost, reason, winning price if known), past_performance.
- **Buy side:** sourcing_event, event_line, invited_supplier, supplier_bid, supplier_bid_line, evaluation_criterion, score, award.
- **Link:** supplier_bid_line → cost_element of our bid.

## Ingestion: what is harder than in Maestro-SC

- **Tender documents (PDF and Word)** must become structured requirements. Use AI to extract the "shall" statements, sections and deadlines, but always with human review in a Mapping-Studio-style screen. Nothing AI-extracted reaches Gold without a person accepting it (the decision gate).
- **Supplier bid spreadsheets** arrive in different layouts. Mapping Studio and saved profiles per supplier handle this. Normalise currency (keep the original and the converted value), units and Incoterms.
- **Versions:** bids and supplier responses are revised. Keep every version; never overwrite one.
- **Later:** tender portal and e-procurement APIs (for example SAM.gov) and email intake.

## Governance: what bids need beyond Maestro-SC

- **Sealed bids:** nobody can see supplier prices before the event's opening date and time. Enforce it in the API, not just the screen, and audit every opening.
- **Need-to-know access** per opportunity and per sourcing event, not only per module.
- **Data classification** on every record and document: Public, Internal, Commercially confidential, CUI, ITAR / export-controlled. Classification controls who sees what and what may go to the AI.
- **Tamper-evident audit:** hash-chain the audit log so edits to it can be detected.
- **Lineage** from each answer and each price back to the requirement, the source document and the supplier quote.
- **Retention rules** per customer and contract, and a conflict-of-interest declaration for evaluators.
- **AI safeguards:** CUI or ITAR content never goes to an external AI. Log every AI call with what was sent.

## Storage

MongoDB as in Maestro-SC, plus object storage (Google Cloud Storage) for original documents, referenced by hash from Bronze. Plan for incremental loads and large documents.

## How to work

1. **Design first.** Write `docs/DESIGN.md` covering the data model, ingestion flows, governance rules, screens and phases. Show me before building beyond the core.
2. **Phase 1:** core platform copied from Maestro-SC, the Pioneer data model as an entity pack, sealed-bid access control, a demo data set (a fictional company and fictional suppliers), tests.
3. **Phase 2:** sell side: pipeline, bid / no-bid, compliance matrix, pricing, approvals.
4. **Phase 3:** buy side: sourcing events, sealed opening, bid comparison and scoring, award, link to our bid cost.
5. **Phase 4:** analytics and alerts: deadlines, win rate, price benchmarks, AI-assisted answer drafting from the content library.

A front-end developer will build the final UI, so keep a clean API with a guide like Maestro-SC's `docs/FRONTEND_API.md`. Simple working screens are fine for demos.

Commit as `sjibkate-bot` (`sjibkate-bot@users.noreply.github.com`). Never commit secrets or `.env` files.
