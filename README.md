# DataSentinel AI

**An agentic data-pipeline monitoring and self-healing platform.** Nine cooperating agents watch pipeline runs,
detect anomalies, investigate logs and documentation, find the root cause, propose a fix, test it in a sandbox, and
then **stop and wait for a human**. Nothing is changed in production without a recorded approval, a backup and a
post-fix verification run.

Demo company: **TechNova Retail** (synthetic data, clearly labelled). Everything in the UI comes from the real
backend; there are no hard-coded statistics.

* Backend: Python 3.11+ (tested on 3.13), FastAPI, Pydantic, SQLAlchemy (SQLite, PostgreSQL-compatible), pandas
* Agents: LangGraph (9 agents, checkpointed, human-in-the-loop interrupt)
* RAG: ChromaDB + pluggable embedder (offline hashing, or sentence-transformers), prompt-injection guard, incident memory
* LLM: optional Gemini or OpenAI behind one interface. The platform works fully **without** an LLM
* Quality rules: built-in pandas engine or Great Expectations
* Frontend: vanilla HTML/CSS/JS (no React/Vue/Angular, no build step), 9 pages, dark theme
* Orchestrator integration: Apache Airflow REST client + 2 DAGs, and a clearly separate local simulator

Documentation: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (design, every file, every agent, RAG, data flow, LLM-to-tool flow)
and [`docs/WORKFLOW.md`](docs/WORKFLOW.md) (the LangGraph graph in detail).

---

## 1. Quick start (local, no Docker, no API key)

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # Windows: copy .env.example .env
#   edit .env: set SECRET_KEY to a long random string
python -m scripts.initialize_db
uvicorn backend.main:app --reload
```
Open <http://localhost:8000>. **The first account you register becomes the admin.** API docs: `/docs`.

Then try the demo: **Pipelines → sales_pipeline → run scenario "record_drop_40"**. Watch **Live Agent Activity**, open the
incident, review the proposed fix on **Fix Review**, approve it, and see the incident become *resolved* only after the
verification run succeeds.

## 2. Quick start (Docker)

```bash
cp .env.example .env                       # set SECRET_KEY
docker compose up --build                  # http://localhost:8000
docker build -f docker/sandbox.Dockerfile -t datasentinel-sandbox:latest .   # only if you want Python-fix sandboxing
docker compose --profile airflow up        # optional Airflow on :8080 with both DAGs mounted
docker compose build --build-arg INSTALL_LLM=true app   # include Gemini/OpenAI/sentence-transformers
```
The app container runs as a non-root user, keeps all state in the `app_state` volume (`/app/var`) and has a health check
on `/api/health`.

> **Honest status:** the Docker files were validated statically (`docker compose config`) and the same dependency set
> was installed and run in a clean virtualenv, but `docker build` / `docker compose up` / the Airflow profile were
> **not executed** in the development environment (no Docker daemon). CI (`.github/workflows/ci.yml`) performs those
> steps. Run them once on your machine before relying on them.
>
> **Compose limitation:** the app image does not contain Docker, so *Python* (non-SQL) fixes cannot be executed in the
> isolated sandbox from inside Compose and are refused. SQL fixes use the built-in SQLite sandbox and work.
> Mounting `/var/run/docker.sock` would lift this but gives the container control of the host, so it is deliberately
> not done. To sandbox Python fixes, run the app on a host that has Docker.

## 3. Configuration

All settings come from environment variables / `.env` (see `.env.example`; keys are never sent to the browser).

| Variable | Default | Meaning |
|---|---|---|
| `SECRET_KEY` | insecure dev default | signs JWTs. **Always set it**; Compose refuses to start without it |
| `LLM_PROVIDER` | `none` | `none`, `gemini` or `openai` (needs `requirements-llm.txt` and the key) |
| `GEMINI_API_KEY` / `OPENAI_API_KEY` | empty | provider credentials |
| `EMBEDDING_MODEL` | `hashing` | `hashing` (offline, lexical) or `sentence-transformers/all-MiniLM-L6-v2` (semantic). Changing it needs a re-ingest |
| `QUALITY_ENGINE` | `pandas` | `pandas` or `great_expectations` |
| `DATABASE_URL` | SQLite file | any SQLAlchemy URL (PostgreSQL works) |
| `AIRFLOW_ENABLED`, `AIRFLOW_BASE_URL`, `AIRFLOW_USERNAME`, `AIRFLOW_PASSWORD` | disabled | real Airflow integration |
| `EMAIL_ENABLED`, `SMTP_*`, `NOTIFY_WEBHOOK_URL`, `APP_BASE_URL` | off | optional notification channels |
| `RECORD_DROP_*`, `DURATION_INCREASE_PCT`, `ZSCORE_THRESHOLD` | see file | default anomaly thresholds (overridable per pipeline) |
| `WORKFLOW_MAX_RETRIES`, `SANDBOX_TIMEOUT_SECONDS` | 2, 30 | retry budget and sandbox time limit |

## 4. The eight demo scenarios

| Scenario | What is injected | Detected as | Root cause | Outcome |
|---|---|---|---|---|
| `normal` | nothing | no anomaly | | healthy |
| `record_drop_40` | `INNER JOIN` silently drops ~40% of sales | record count drop | inner-join row loss | fix proposed, awaits approval |
| `sql_error` | misspelled column in the deployed SQL | task failure | SQL transformation error | fix proposed, awaits approval |
| `missing_customer_ids` | ~8% of rows without `customer_id` | data-quality drop | missing key values | escalated (data problem, not code) |
| `duplicate_transactions` | ~3% of rows re-ingested (duplicate ids) | data-quality drop | duplicate records | escalated |
| `unexpected_nulls` | ~15% NULL `order_amount` | data-quality drop | missing key values | escalated |
| `schema_mismatch` | source renames `customer_id` to `cust_id` | task failure | schema mismatch | escalated |
| `pipeline_timeout` | runaway recursive query hits the time limit | execution timeout | execution timeout | escalated |

Escalation is deliberate: when the evidence shows bad *data* rather than bad *code*, the system will not invent a code change.
All scenario runs use the simulator and are labelled `run_source="simulator"`.

## 4b. Run on your own real data

**Pipelines page > "Run on your own data".** Upload a sales CSV, check the suggested column mapping, click run.

1. Get a real dataset, for example **UCI "Online Retail II"** (CSV from Kaggle, ~1M rows), or any sales export with an id, a customer, a product, a quantity, a date and a price or amount.
2. The importer reads it (UTF-8 or Latin-1, comma or semicolon), suggests which column is which (it recognises the Online Retail layout automatically) and lets you change it. A transaction id can combine two columns (e.g. invoice + product).
3. The **real** sales pipeline (extract, SQL transform, quality checks, load) runs on it. The run is labelled `REAL DATA` (`run_source="uploaded_data"`); nothing is injected.
4. The agents monitor it like any other run. **Real problems are never cleaned away**: blank customer ids, negative quantities (returns), duplicate lines all stay so they can be found.
   * First upload has no history, so history-free checks apply: quality score below 95 and more than 5% input rows lost.
   * Later uploads are also compared with earlier ones (row count, duration, quality), so a half-sized batch is flagged as a record drop.
5. Typical outcome on real data is **Escalated**: the evidence says the *data* is bad, so no code change is invented. Approve/regenerate flows apply when the cause is in the SQL.

`sample_data/online_retail_format_SYNTHETIC_sample.csv` is a small **synthetic** file in the Online Retail layout (3,060 rows with deliberate blank customer ids, returns and duplicates) so you can try the flow before downloading a real dataset.
Limits: 1.1M rows / 100 MB per file (about 2 GB RAM at the top end; a 550k-row file took ~11 s here). Derived customer/product lookups come from the same file, so the join cannot lose rows by itself.
API: `POST /api/data/preview`, `POST /api/data/runs` (multipart `file` + JSON `mapping`), `GET /api/data/fields`.

## 5. How to test each feature

```bash
python -m pytest -q                                  # whole suite (~45 s, no network, no API key)
python -m pytest tests/test_scenarios.py -q          # the 8 scenarios end to end
python -m pytest tests/test_approval.py -q           # approve / reject / regenerate / stale-fix / rollback rules
python -m pytest tests/test_ge_adapter.py -q         # Great Expectations parity with pandas
python -m pytest tests/test_docker_sandbox.py -q     # sandbox isolation (skips without Docker)
python scripts/api_smoke_test.py                     # HTTP end-to-end against a running app (fresh database)
DS_URL=http://localhost:8000 python scripts/e2e_ui_smoke.py   # browser test (pip install playwright; playwright install chromium)
```

| Feature | How to see / test it |
|---|---|
| Detection (rolling avg, Z-score, same-weekday baseline) | Run `record_drop_40`; Pipelines > detail to change thresholds or switch methods off. `tests/test_anomaly_patterns.py` |
| Root cause with evidence | Incident page, Root cause tab: facts vs hypotheses, confidence, alternatives |
| Fix, diff, what-if | Fix Review: unified diff, current/proposed/expected rows from a real sandbox run |
| Approval gate | Approve/Reject/Regenerate/Edit; viewers cannot decide; stale fixes are refused |
| Rollback | Incident page > Rollback restores the backup and marks the fix `rolled_back` |
| Incident memory | Resolve an incident, run the same scenario again: the similar verified incident appears in Evidence |
| RAG | Knowledge Base page: upload a document, use the retrieval tester |
| Notifications | Settings > preferences; SMTP/webhook tested against real local servers in `tests/test_notifications.py` |
| Reports | Incident page: JSON / CSV / PDF |
| Auth and roles | viewer < engineer < admin; admins promote users in Settings |
| Real data | Pipelines > Run on your own data; `tests/test_real_data.py` |
| Airflow | Mocked-API tests only; for a real instance use the compose `airflow` profile (untested here) |

## 6. Project layout

```
agents/        the 9 agents, shared state and the LangGraph graph
api/           REST routes and dependency helpers
backend/       FastAPI app, config, container (wiring), security
database/      SQLAlchemy models, schemas, repositories
integrations/  Airflow client, log parser, SQL executor, Docker sandbox
llm/           provider interface + Gemini / OpenAI implementations
pipelines/     real pipeline code, synthetic data, simulator, scenarios, real-data importer and runner
rag/           loaders, chunking, embeddings, Chroma store, retriever, memory, injection guard
services/      business logic (incidents, workflow, detection, notifications, reports, analytics)
validation/    code safety scan, quality rules (pandas + Great Expectations), regression checks
frontend/      index.html, css/, js/ (ES modules) and js/pages/ (9 pages)
airflow/dags/  sales_pipeline and customer_pipeline DAGs
documents/     sample knowledge-base documents
scripts/       init db, seed data, ingest documents, smoke tests
tests/         ~200 tests
docker/        sandbox image
```
A file-by-file explanation is in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#7-file-by-file-guide).

## 7. Security model

* **Human approval is mandatory.** The graph is compiled with an interrupt before the decision gate; the only way past it is a validated decision by an engineer/admin.
* **Backups, stale-file guard and rollback** around every applied change; an incident is "resolved" only after a real verification run.
* **Sandboxing:** SQL fixes run on a copy in SQLite; Python fixes run in a Docker container with no network, read-only filesystem, dropped capabilities and CPU/memory/pid limits, after an AST safety scan. If Docker is missing, Python fixes are refused (never run unsafely).
* **Prompt-injection guard:** retrieved documents are sanitised and wrapped as untrusted data; LLM output is only ever parsed into Pydantic schemas.
* **Auth:** bcrypt passwords, JWT, role checks, in-process rate limiting on login and run endpoints, authenticated WebSocket. Audit trail of agent logs and approvals.
* **Secrets** stay server-side; `/api/settings/status` exposes booleans only.
* Known demo-grade choices: JWT in `localStorage` (use an HttpOnly cookie in production), in-process rate limiter (use a gateway/Redis for multiple workers).

## 8. Known limitations

* Real-data upload supports one sales-style CSV with the fixed pipeline (the SQL transform and rules are the demo's); arbitrary schemas/pipelines are not yet supported.
* Docker build/run and live Airflow, Gemini, OpenAI and sentence-transformers paths were not exercised in the development environment.
* The simulator is not Airflow; with `AIRFLOW_ENABLED=true` real DAG runs are read through the REST client (mocked-API tested).
* Fix confidence is an evidence-based estimate, not a probability.
* SQLite is the default; PostgreSQL compatibility comes from SQLAlchemy but was not run against a server.
* Hashing embeddings are lexical, not semantic; use sentence-transformers for better retrieval.
