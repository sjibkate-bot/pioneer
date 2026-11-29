# Pioneer

Pioneer is a bid management platform for both sides of bidding:

- **Sell side**: answering customer RFQs and RFPs (government, defense and commercial), from capture through review, engineering, production, pricing, approval and submission.
- **Buy side**: running sourcing events with suppliers, with sealed opening, comparison, scoring and award.
- **The link**: supplier quotes become costs in our own bids, so a supplier price change shows its effect on bid margin.

It is built on a governed data foundation (ingestion, Mapping Studio, Bronze/Silver/Gold, trust, lineage, audit) adapted from Maestro-SC, with need-to-know access, data classification, sealed bids, a tamper-evident audit log and AI safeguards added.

See [`docs/DESIGN.md`](docs/DESIGN.md) for the design and [`docs/KICKOFF_BRIEF.md`](docs/KICKOFF_BRIEF.md) for the original brief. Front-end developers: [`docs/FRONTEND_API.md`](docs/FRONTEND_API.md). Deployment: [`docs/DEPLOY_GCP.md`](docs/DEPLOY_GCP.md).

**Status:** Phase 1 (core) is built. Phases 2 to 4 wait for the design review (DESIGN.md sections 11 and 12).

## Run it locally

```bash
pip install -r requirements.txt
MONGO_URI=mongomock:// AUTH_ENABLED=false uvicorn app.main:app --reload
```

Open http://localhost:8000, then **Admin → Packs & demo data → Load demo data** (all names in the demo data are fictional). With a real MongoDB, leave out `MONGO_URI` (default `mongodb://localhost:27017`) and load the demo with `python -m app.demo`.

## Tests

```bash
python -m pytest -q
```
