# Pioneer

Pioneer is a bid management platform for both sides of bidding:

- **Sell side**: answering customer RFQs and RFPs (government, defense and commercial), from capture through review, engineering, production, pricing, approval and submission.
- **Buy side**: running sourcing events with suppliers, with sealed opening, comparison, scoring and award.
- **The link**: supplier quotes become costs in our own bids, so a supplier price change shows its effect on bid margin.

It is built on a governed data foundation (ingestion, Mapping Studio, Bronze/Silver/Gold, trust, lineage, audit) adapted from Maestro-SC, with need-to-know access, data classification, sealed bids, a tamper-evident audit log and AI safeguards added.

See [`docs/DESIGN.md`](docs/DESIGN.md) for the design and [`docs/KICKOFF_BRIEF.md`](docs/KICKOFF_BRIEF.md) for the original brief. Front-end developers: [`docs/FRONTEND_API.md`](docs/FRONTEND_API.md). Deployment: [`docs/DEPLOY_GCP.md`](docs/DEPLOY_GCP.md).

**Status:** Phase 1 (core) is built. Phases 2 to 4 wait for the design review (DESIGN.md sections 11 and 12).

## Run it on your computer (no Python needed)

1. Install **Docker Desktop** (Windows or Mac) from docker.com and start it.
2. Get the code: on GitHub, **Code → Download ZIP**, and unzip it (or `git clone` it).
3. Open a terminal (PowerShell on Windows, Terminal on Mac) in the unzipped `pioneer` folder and run:

```bash
docker compose up --build
```

4. The first start takes a few minutes. When the log shows `Application startup complete`, open http://localhost:8000.
5. Click **Admin → Packs & demo data → Load demo data**. All names in the demo data are fictional.

Stop it with **Ctrl+C**. Your data is kept for next time; `docker compose down -v` deletes it. Sign-in is off in this local setup; the top of `docker-compose.yml` says how to switch it on. For a server, see [`docs/DEPLOY_GCP.md`](docs/DEPLOY_GCP.md).

### With Python (developers)

```bash
pip install -r requirements.txt
MONGO_URI=mongomock:// AUTH_ENABLED=false uvicorn app.main:app --reload
```

## Tests

```bash
python -m pytest -q
```
