# How agents communicate through LangGraph

## The idea
Agents never call each other. Each agent is a **node**. Every node receives the shared `WorkflowState`
(a `TypedDict` in `agents/shared_state.py`), does its job, and returns a **partial update**. LangGraph merges
that update into the state and then follows an **edge** to the next node. Evidence flows through the state:

| State key | Written by | Read by |
|---|---|---|
| `anomaly`, `anomalies` | Monitor | everyone downstream |
| `data_quality` (incl. `row_loss`) | Data Quality | Root Cause |
| `log_findings` | Log Investigation | RAG (query building), Root Cause, Debugging |
| `rag_evidence` (chunks + similar incidents) | RAG | Root Cause, Debugging, Validation (confidence) |
| `root_cause` (`category`, facts vs hypotheses) | Root Cause | Debugging, Approval |
| `fix` | Debugging (and Validation, Approval, apply step) | Validation, Approval, Post-Execution |
| `validation` | Validation | Approval, routing |
| `approval` | Human decision | routing, apply step |
| `next_execution`, `post_execution` | run-next step, Post-Execution | final outcome |
| `events`, `errors` | all (appended via reducers) | live UI feed, audit trail |

## The graph
```mermaid
flowchart TD
  S([start]) --> M[monitor_pipeline]
  M -->|healthy| F[finalize]
  M -->|anomaly| Q[check_data_quality] --> L[investigate_logs] --> D[retrieve_docs] --> R[analyze_root_cause]
  R -->|ok| G[generate_fix]
  G -->|fix_generated| V[validate_fix]
  G -->|no fix / unsafe| E[escalate]
  V -->|validated| RQ[request_approval]
  V -->|failed, retries left| RT[retry_fix] --> G
  V -->|failed, no retries| E
  RQ --> GATE{{decision_gate: PAUSE}}
  GATE -->|approved| A[apply_fix] --> N[run_next_execution] --> VR[verify_execution] --> F
  GATE -->|rejected| F
  GATE -->|regenerate| G
  GATE -->|manual edit| V
  GATE -->|no decision| GATE
  A -->|stale file / error| E
  E --> F
  F --> X([end])
```

## Routing, retries, pausing
* **Conditional edges** are pure functions (`route_after_*` in `agents/workflow_graph.py`) that read the state.
* **Retry limit:** `retry_count` / `max_retries` (default 2) are shared by automatic validation retries and human
  "regenerate" requests. When exhausted the workflow **escalates** instead of looping.
* **Graceful degradation:** Data Quality, Log, and RAG agents are evidence providers; if one fails its error is recorded
  and the workflow continues with less evidence. Failures of Monitor, Root Cause, Debugging, Validation or the apply
  step escalate.
* **Human-in-the-loop:** the graph is compiled with `interrupt_before=["decision_gate"]`. It stops there and saves
  its state. `WorkflowRunner.decide()` validates the decision (role, fix version, validation passed), writes it into
  the state *as the output of the gate*, and resumes. If the graph is resumed with no decision it routes back to
  the gate and pauses again, so nothing can be applied by accident.
* **Persistence:** a LangGraph checkpointer (SQLite, `CHECKPOINT_DB`) stores the state after every step, keyed by
  `workflow_id` (the LangGraph `thread_id`). A paused workflow survives an application restart.
* **Fix lifecycle:** `generated -> validated -> approved -> applied -> verified` (or `rejected` / `rolled_back`).
  Only `verify_execution` can set `verified`, after observing a real subsequent run.

## Using it
```python
runner = WorkflowRunner(llm=get_llm_provider(), kb=kb, checkpoint_path="checkpoints.db",
                        pipeline_runner=my_runner, event_sink=publish_to_websocket)
snap = runner.start(pipeline_id=..., execution_id=..., execution=..., history=..., artifacts=..., quality_rules=...)
if snap["awaiting_decision"]:
    runner.decide(snap["workflow_id"], ApprovalDecision(decision="approve", user_id=uid,
                  fix_version=snap["state"]["fix"]["version"]), user_role="engineer")
runner.verify(workflow_id, next_execution)   # if no run was observable at apply time
runner.rollback(workflow_id, user_id, "engineer")
```
