# DataSentinel AI – Architecture

## 1. System architecture

```mermaid
flowchart TB
  subgraph UI["Frontend (HTML/CSS/vanilla JS)"]
    P[Pages] -->|fetch| API
    P <-->|WebSocket| WS
  end
  subgraph BE["FastAPI backend"]
    API[REST routers] --> SVC[Services layer]
    WS[/ws/events/] --- BUS[Event bus]
    SVC --> WF[LangGraph workflow]
    WF --> BUS
  end
  subgraph AG["Agents (one file each)"]
    A1[Monitor] --> A2[Data Quality] --> A3[Log Investigation] --> A4[RAG Docs]
    A4 --> A5[Root Cause] --> A6[Code Debugging] --> A7[Validation] --> A8[Human Approval] --> A9[Post-Execution]
  end
  WF --> AG
  AG --> LLM[LLM provider abstraction: Gemini / OpenAI]
  AG --> RAG[RAG: ChromaDB + embeddings]
  AG --> SBX[Sandbox executor: Docker, no network]
  AG --> DB[(SQLAlchemy: SQLite -> PostgreSQL)]
  SVC --> DB
  PIPE[Pipelines: Airflow client / local simulator] --> SVC
```

**Design rules**
- Numbers (anomalies, quality scores, record counts) come from deterministic Python. The LLM only interprets and explains.
- Routers call services; services call agents/repositories. Agents never import routers.
- Retrieved documents are data, never instructions (prompt-injection guard in the RAG layer).
- Nothing touches production files without a recorded human approval, and a backup is taken first.
- Simulated runs are always labelled `source="simulator"`; Airflow runs `source="airflow"`.

## 2. Agent interaction (LangGraph)

The authoritative graph, node names and routing are in [WORKFLOW.md](WORKFLOW.md); the diagram below is a simplified view.

```mermaid
flowchart TD
  S([Pipeline execution]) --> M[monitor]
  M -->|no anomaly| E1([Continue monitoring])
  M -->|anomaly| Q[data_quality] --> L[log_investigation] --> R[rag_docs] --> C[root_cause] --> D[debug_fix] --> V[validate]
  V -->|critical fail and retries left| D
  V -->|critical fail, retries exhausted| H[human_review: escalate]
  V -->|passed| H2[human_approval: INTERRUPT]
  H2 -->|reject| X([Rejected])
  H2 -->|regenerate| D
  H2 -->|approve| A[apply fix with backup] --> P[post_execution] --> F([Final report])
```

Shared state is a `TypedDict` of JSON-serialisable dicts, so it can be checkpointed. Each agent validates its own dict with a Pydantic schema. The approval node uses a LangGraph `interrupt`, so the workflow pauses and survives a restart. Fix lifecycle: `generated -> validated -> approved -> applied -> verified`. "Resolved" is only set at `verified`.

## 3. Database schema (SQLAlchemy, UUID string PKs)

| Table | Key columns |
|---|---|
| users | id, email, hashed_password, role (admin/engineer/viewer) |
| pipelines | id, name, source, destination, source_type, config(JSON), thresholds(JSON), owner_id |
| pipeline_dependencies | upstream_id, downstream_id |
| pipeline_executions | id, pipeline_id, run_source, status, records_in, records_out, duration_s, quality_score, logs, scenario |
| incidents | id, pipeline_id, execution_id, severity, problem_type, status, workflow_id, root_cause_summary, detected_at, resolved_at |
| anomalies | id, incident_id, type, severity, expected, actual, deviation_pct, method |
| agent_execution_logs | id, incident_id, workflow_id, agent, status, duration_ms, tokens_in/out, tool_calls, retries, error, output(JSON) |
| root_cause_reports | id, incident_id, root_cause, confidence, evidence(JSON), alternatives(JSON), facts vs hypotheses |
| generated_fixes | id, incident_id, version, stage, original_code, proposed_code, diff, explanation, what_if(JSON), confidence |
| validation_results | id, fix_id, passed, critical_failed, checks(JSON), before/after metrics |
| approval_history | id, fix_id, user_id, decision, reason, fix_version, validation_snapshot |
| documents | id, filename, doc_type, status, chunk_count, metadata(JSON) |
| post_execution_verifications | id, fix_id, execution_id, anomaly_resolved, checks(JSON), report |
| notifications | id, kind, title, body, read, incident_id |
| notification_preferences | user_id, per-kind channel toggles (in-app default on, email default off) |
| notification_deliveries | id, channel, status, error (delivery log; webhook URLs are never stored in errors) |

## 4. API design

All routes live under `/api`, use JWT bearer auth, and are role-checked (viewer < engineer < admin). Handlers in `api/routes.py` stay thin: they validate input, call a service and map domain errors to HTTP codes (`api/deps.py`).

| Area | Endpoints |
|---|---|
| auth / users | `POST /auth/register`, `/auth/login`; `GET /auth/me`; `GET /users`; `PATCH /users/{id}/role` (admin) |
| dashboard / analytics | `GET /dashboard/overview`, `/analytics/metrics` |
| agents | `GET /agents`, `/agents/events`, `/agents/logs` |
| pipelines | `GET/POST /pipelines`, `GET /pipelines/dependencies`, `GET /pipelines/{id}`, `PATCH /pipelines/{id}/thresholds`, `POST /pipelines/{id}/run`, `GET /pipelines/{id}/executions/{eid}` |
| real data | `GET /data/fields`, `POST /data/preview`, `POST /data/runs` |
| demo | `GET /demo/scenarios`, `POST /demo/scenarios/{key}/run`, `POST /demo/reset` (admin) |
| incidents | `GET /incidents`, `GET /incidents/{id}`, `POST /incidents/{id}/investigate`, `/verify`, `/rollback`, `GET /incidents/{id}/report?format=json\|csv\|pdf` |
| fixes | `GET /fixes/pending`, `GET /fixes/{id}`, `POST /fixes/{id}/approve`, `/reject`, `/regenerate`, `/edit`, `/revalidate` |
| knowledge | `GET/POST /documents`, `DELETE /documents/{id}`, `POST /knowledge/search`, `GET /knowledge/status` |
| notifications | `GET /notifications`, `POST /notifications/read`, `GET/PUT /notifications/preferences`, `GET /notifications/deliveries`, `POST /notifications/test` |
| system | `GET /api/health`, `GET /api/settings/status`, `WS /ws/events?token=<JWT>` |

Interactive docs: `/docs`.

## 5. Control flow in one picture

```
Browser --HTTP--> routes.py --> IncidentService --> WorkflowRunner --> LangGraph (9 agents) --> checkpoint (SQLite)
   ^                                  |                                     |
   |                                  +-- mirrors state into SQL tables     +-- events --> EventBus --> WebSocket --> browser
   +------------ decisions: POST /fixes/{id}/approve -> WorkflowRunner.decide -> graph resumes past the gate
```
The LangGraph checkpoint holds the *live* workflow state; `IncidentService.sync` copies it into the SQL tables so the UI, reports and analytics query ordinary rows.

## 6. The nine agents

Every agent subclasses `BaseAgent` (`agents/base_agent.py`), which wraps `run()` with timing, error capture, retry/tool-call/token counters, an audit-log row and a live event. Each agent reads parts of the shared state and returns a partial update, validated by a Pydantic schema from `agents/shared_state.py`.

| # | Agent (file) | Job | Deterministic part | LLM role |
|---|---|---|---|---|
| 1 | Pipeline Monitor (`pipeline_monitor_agent.py`) | Decide if a run is anomalous | Rolling average, Z-score and same-weekday baseline in `services/anomaly_detection.py`; failures; timeouts | none |
| 2 | Data Quality (`data_quality_agent.py`) | Check the output data | Rules engine (pandas or Great Expectations); row-loss analysis against the source; never edits data | none |
| 3 | Log Investigation (`log_investigation_agent.py`) | Explain failures from logs | `integrations/log_parser.py`: tracebacks, failed tasks, error categories | optional interpretation, schema-validated |
| 4 | RAG Documentation (`rag_documentation_agent.py`) | Fetch relevant docs and similar past incidents | Query building, retrieval, injection guard, citations | none |
| 5 | Root Cause (`root_cause_agent.py`) | Combine all evidence into a cause | Rule-based correlation producing candidates with confidence, facts vs hypotheses | only a low-confidence, labelled fallback hypothesis |
| 6 | Code Debugging (`code_debugging_agent.py`) | Propose a SQL/Python fix | Template fixes for known categories (e.g. INNER to LEFT JOIN, misspelled column) | optional fallback proposal; never writes files |
| 7 | Validation (`validation_agent.py`) | Prove the fix is safe | AST safety scan, SQL parse, sandbox run, before/after comparison, rules, what-if, confidence | none |
| 8 | Human Approval (`human_approval_agent.py`) | Gate | Checks role, fix version, validation result; records decision | none |
| 9 | Post-Execution (`post_execution_agent.py`) | Confirm the fix worked | Compares a REAL subsequent execution against the baseline | none |

Escalation is a first-class outcome: if the evidence points at bad data, or no safe fix can be produced, the workflow ends in `escalated` with the reasons, instead of guessing.

## 7. File-by-file guide

### Backend wiring
| File | Purpose |
|---|---|
| `backend/main.py` | FastAPI app: lifespan (init DB, seed demo pipelines, build container), `/api/health`, `/api/settings/status`, authenticated `/ws/events`, static mounts for the frontend |
| `backend/config.py` | One `Settings` class (pydantic-settings) reading env/.env; `public_summary()` exposes only safe booleans/values |
| `backend/container.py` | Builds long-lived objects once: LLM provider, knowledge base, simulator, workflow runner, notifier, event bus |
| `backend/security.py` | bcrypt hashing, JWT creation/verification, role dependencies, in-process rate limiter |
| `backend/dependencies.py`, `logging_config.py` | DB-session dependency; log format |
| `api/routes.py`, `api/deps.py` | All REST endpoints; container dependency and error mapping |

### Data layer
| File | Purpose |
|---|---|
| `database/models.py` | All ORM tables (section 3) |
| `database/schemas.py` | Request/response Pydantic models and threshold validation |
| `database/repositories.py` | Serialisers that turn ORM rows into API dictionaries |
| `database/database.py` | Engine/session factory; `init_db()` |

### Agents and workflow
| File | Purpose |
|---|---|
| `agents/shared_state.py` | `WorkflowState` TypedDict + per-agent Pydantic schemas |
| `agents/workflow_graph.py` | Builds the LangGraph `StateGraph`, nodes, conditional edges, retry logic, interrupt gate |
| `agents/*_agent.py` | The nine agents (section 6) and `base_agent.py` |
| `services/workflow_service.py` | `WorkflowRunner`: start / decide / verify / rollback over the compiled graph and its checkpointer |

### Services
| File | Purpose |
|---|---|
| `services/incident_service.py` | Runs a pipeline through the workflow, mirrors state into SQL, handles decisions, creates notifications |
| `services/monitoring_service.py` | Scenario run -> workflow (used by the simulator path) |
| `services/anomaly_detection.py` | Pure detection functions and `Thresholds` |
| `services/fix_service.py` | Applies an approved fix with backup + stale check; rollback |
| `services/pipeline_service.py` | Seeding, creation, dependency graph, at-risk propagation |
| `services/document_service.py` | Upload/index/delete documents in SQL and the vector store |
| `services/analytics_service.py`, `report_service.py` | Metrics from stored rows; JSON/CSV/PDF reports |
| `services/notification_service.py` | In-app notifications, email and webhook channels, delivery log |
| `services/event_bus.py` | In-process pub/sub feeding the WebSocket |

### Pipelines, integrations, validation
| File | Purpose |
|---|---|
| `pipelines/sales_pipeline.py`, `customer_pipeline.py` | The real pipeline code (extract, SQL transform, quality checks, load), shared with Airflow |
| `pipelines/demo_data.py` | Synthetic TechNova Retail data generator |
| `pipelines/pipeline_simulator.py` | Local simulator: runs the real code with an injected fault; labelled `simulator` |
| `pipelines/data_import.py` | Real-data importer: column-mapping suggestion/validation, builds sales + derived lookup tables, never cleans data |
| `pipelines/data_runner.py` | Runs the real pipeline on uploaded data (`run_source="uploaded_data"`), own deployed SQL file, verification re-run |
| `pipelines/scenarios.py` | The 8 scenarios with expected detection, root cause and outcome |
| `airflow/dags/*.py` | Two real Airflow DAGs calling the same pipeline code |
| `integrations/airflow_client.py` | REST client for Airflow 2.x |
| `integrations/log_parser.py` | Deterministic log parsing |
| `integrations/sql_executor.py` | SELECT-only, authorizer-enforced, time-limited SQLite execution |
| `integrations/sandbox_executor.py` | Syntax check and Docker-isolated Python execution |
| `validation/code_safety.py` | AST scan for forbidden constructs; approved-path enforcement |
| `validation/quality_rules.py`, `ge_adapter.py` | Rule engine; Great Expectations adapter and engine switch |
| `validation/regression_tests.py`, `schema_validator.py` | Before/after comparison; schema comparison |

### RAG and LLM
| File | Purpose |
|---|---|
| `rag/document_loader.py` | Safe loading (extension allow-list, size limit, filename sanitising) |
| `rag/text_splitter.py` | Structure-aware chunking (markdown headings, SQL statements, Python functions) |
| `rag/embeddings.py` | Hashing (offline) and sentence-transformers embedders |
| `rag/vector_store.py` | ChromaDB store and an in-memory store for tests |
| `rag/retriever.py` | Similarity search + metadata filters + light lexical re-rank, 0-1 relevance |
| `rag/ingestion.py`, `knowledge_base.py` | Load, chunk, embed, store; facade built from settings |
| `rag/incident_memory.py` | Verified-incident memory |
| `rag/injection_guard.py` | Sanitises and fences retrieved text as untrusted data |
| `llm/base.py`, `factory.py`, `gemini_provider.py`, `openai_provider.py` | Provider interface (`generate_text`, `generate_structured`), `NullProvider`, retry/backoff, vendors |

### Frontend, scripts, ops
| File | Purpose |
|---|---|
| `frontend/index.html`, `css/main.css` | Shell and dark theme |
| `frontend/js/app.js`, `api.js`, `ui.js`, `live.js` | Router/auth, fetch wrapper, escaping `html` template helper and widgets, shared WebSocket |
| `frontend/js/pages/*.js` | The nine pages |
| `scripts/*.py` | DB init, seeding, ingestion, HTTP smoke test, browser smoke test |
| `Dockerfile`, `docker-compose.yml`, `docker/sandbox.Dockerfile`, `.github/workflows/ci.yml` | Packaging and CI |
| `tests/` | One test module per area; `conftest.py` isolates state in temp directories |

## 8. LangGraph coordination

Agents never call each other. Each is a graph node that receives the shared state and returns a partial update; LangGraph merges it and follows a conditional edge chosen by a pure routing function. Retries share one budget (`WORKFLOW_MAX_RETRIES`). The graph pauses at `decision_gate` (`interrupt_before`), the checkpointer persists state after every step keyed by `workflow_id`, and resuming after a human decision writes that decision as the gate's output. Details, state-key table and the full graph: [WORKFLOW.md](WORKFLOW.md).

## 9. RAG: how knowledge reaches the agents

1. **Ingest** (`document_service` / `scripts.ingest_documents`): load the file safely, split by structure, embed each chunk, store text + vector + metadata (source file, type, section) in Chroma, and record a row in `documents`.
2. **Query** (`RAGDocumentationAgent.build_queries`, plus `build_memory_query` for incident memory): built from the anomaly, the root-cause hints in the logs and the failing table/column names, not from a generic string.
3. **Retrieve** (`Retriever.retrieve`): nearest chunks, filtered by metadata, lightly re-ranked on shared terms, with a 0-1 relevance; chunks under the minimum relevance (0.25 by default in the agent) are dropped.
4. **Guard** (`injection_guard`): instruction-like text is neutralised and each chunk is fenced as *untrusted data* with its source.
5. **Use**: the chunks become cited evidence in the state (`rag_evidence`). Root Cause weighs documented business rules, the Debugging agent reads them when choosing a fix, and Validation counts them in the confidence estimate.
6. **Memory**: when a fix is *verified*, the incident (cause, fix, outcome) is stored in a separate collection. Later runs retrieve similar **verified** incidents only; rejected or rolled-back ones are never offered as precedent.

Embeddings: `hashing` works offline but is lexical; `sentence-transformers` is semantic. Vectors from different embedders are incompatible, so changing the model requires re-ingesting.

## 10. Data flow for one incident

1. A run finishes (simulator or Airflow) and is stored as a `pipeline_execution` with its logs and artifacts.
2. Monitor compares it with history; no anomaly -> `healthy`, done.
3. Data Quality, Log Investigation and RAG add evidence; Root Cause builds a ranked, evidence-backed cause.
4. Debugging produces a proposed file change and diff; Validation runs it in the sandbox, compares before/after, runs the rules and computes what-if and confidence.
5. Failed validation retries (bounded) or escalates; passed validation creates an approval request, a notification, and pauses.
6. A human approves, rejects, regenerates or edits. Approval backs up the target file, applies the change (after a stale check) and triggers a real next execution.
7. Post-Execution compares that run with the baseline. Only now the fix is `verified` and the incident `resolved`; the incident is written to memory.
8. Every step is in the audit tables, the live feed and, on request, the PDF/CSV/JSON report.

### Real-data path
`POST /data/runs` -> `data_import.build_frames` -> `IncidentService.run_uploaded` (history = earlier uploaded runs from the DB) -> `DataRunner.run` -> the same `WorkflowRunner.start` as a demo run. Because a first upload has no history, `anomaly_detection.detect_absolute` adds history-free checks (minimum quality score, maximum input-row loss; both off by default and enabled for the uploaded pipeline). Verification re-runs are routed by `Container.pipeline_runner` to the simulator or the data runner based on `artifacts["run_source"]`.

## 11. How the LLM talks to Python tools

The LLM never executes anything and never receives a shell. The interaction is deliberately one-directional:

* **Python decides what to ask.** An agent builds a prompt from facts it already computed (anomaly numbers, parsed log lines, cited documents). Retrieved text is fenced as untrusted data.
* **The LLM answers in a schema.** `generate_structured(prompt, schema)` asks the provider for JSON matching a Pydantic model (`LogInterpretation`, `LLMRootCause`, `CodeFix`). Output that does not validate is retried, then rejected with an `LLMError`.
* **Python decides what to trust.** LLM root-cause output enters only as a labelled hypothesis with confidence capped at 0.4. LLM-proposed code is a *proposal*: it must pass the AST safety scan (no imports such as os, sys, subprocess, shutil, socket, requests, urllib, pickle or ctypes; no eval/exec/open/`__import__`; SQL limited to SELECT-style statements; writes only inside approved paths), then run in the sandbox, then pass before/after checks, and only then reach a human.
* **No provider configured?** `NullProvider` raises `LLMNotConfiguredError`; agents catch it and proceed deterministically. Tokens, retries and API errors are counted per agent and shown on the analytics page.

So the "tools" the model can influence are Python functions the platform already controls (parsers, retriever, validators). It can suggest; only validated, human-approved changes are applied.

## 12. Extending the system

* **New LLM provider:** subclass `LLMProvider` (`_generate_text`, `_generate_structured`), register in `llm/factory.py`.
* **New notification channel:** subclass `Channel` in `notification_service.py`.
* **New quality rule:** add a branch in `quality_rules.py` (and a mapping in `ge_adapter.py`, or let it fall back to pandas).
* **New scenario:** add to `pipelines/scenarios.py` with its expected detection/root cause/outcome; the scenario test and smoke test pick it up.
* **New pipeline:** `POST /api/pipelines` or add a definition in `pipelines/demo_pipelines.py`.
* **PostgreSQL:** set `DATABASE_URL=postgresql+psycopg://...` and install the driver.
