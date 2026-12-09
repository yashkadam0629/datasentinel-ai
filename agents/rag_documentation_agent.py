"""Agent 4: RAG Documentation. Retrieves docs and similar incidents with source citations.

The concrete retriever (ChromaDB) is built in Phase 3; this agent depends only on the
`Retriever` / `IncidentMemory` protocols, so it works with any implementation.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Optional, Protocol

from agents.base_agent import BaseAgent
from agents.shared_state import RAGEvidence, RetrievedChunk, WorkflowState
from rag.injection_guard import sanitize


class Retriever(Protocol):
    def retrieve(self, query: str, k: int = 5, filters: Optional[dict] = None) -> list[dict[str, Any]]:
        """Return dicts: text, source, section (opt), page (opt), score (0-1, higher=better)."""


class IncidentMemory(Protocol):
    def find_similar(self, query: str, k: int = 3) -> list[dict[str, Any]]: ...


def format_citation(c: RetrievedChunk) -> str:
    loc = f", page {c.page}" if c.page is not None else ""
    sec = f", section '{c.section}'" if c.section else ""
    return f"[{c.source}{sec}{loc}]"


class RAGDocumentationAgent(BaseAgent):
    name = "rag_documentation"
    display_name = "RAG Agent"

    def __init__(self, retriever: Optional[Retriever] = None, memory: Optional[IncidentMemory] = None,
                 k: int = 5, min_relevance: float = 0.25, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.retriever, self.memory, self.k, self.min_relevance = retriever, memory, k, min_relevance

    def build_queries(self, state: WorkflowState) -> list[str]:
        anomaly = state.get("anomaly") or {}
        logs = state.get("log_findings") or {}
        execution = state.get("execution") or {}
        queries = []
        name = execution.get("pipeline_name", "")
        if anomaly:
            queries.append(f"{name} {anomaly.get('anomaly_type', '').replace('_', ' ')} troubleshooting".strip())
        if logs.get("failed_task"):
            queries.append(f"{logs['failed_task']} transformation documentation")
        if logs.get("error_message"):
            queries.append(logs["error_message"][:200])
        sql = state.get("artifacts", {}).get("sql_file")
        if sql and Path(sql).exists() and "join" in Path(sql).read_text(errors="replace").lower():
            queries.append(f"{name} join business rules unmatched records retained".strip())
        queries.append(f"{name} schema business rules".strip())
        return list(dict.fromkeys(q for q in queries if q))

    def build_memory_query(self, state: WorkflowState) -> str:
        """Describe THIS incident the way stored incidents are described: symptom, error, quality findings and
        the SQL join clauses. (The documentation queries are phrased as troubleshooting questions and share
        too little vocabulary with remembered incidents to match them.)"""
        anomaly = state.get("anomaly") or {}
        logs = state.get("log_findings") or {}
        dq = state.get("data_quality") or {}
        execution = state.get("execution") or {}
        parts = [execution.get("pipeline_name", ""), anomaly.get("anomaly_type", ""), logs.get("error_category", ""),
                 logs.get("failed_task") or "", (logs.get("error_message") or "")[:200]]
        parts += [c.get("name", "") for c in dq.get("failed_checks", [])[:3]]
        if (dq.get("row_loss") or {}).get("lost_rows"):
            parts.append("source rows missing from output")
        sql = (state.get("artifacts") or {}).get("sql_file")
        if sql and Path(sql).exists():
            parts += [ln.strip() for ln in Path(sql).read_text(errors="replace").splitlines() if "join" in ln.lower()][:4]
        return " ".join(p.replace("_", " ") for p in parts if p).strip()

    def _run(self, state: WorkflowState) -> dict[str, Any]:
        queries = self.build_queries(state)
        query_text = " | ".join(queries)
        similar: list[dict[str, Any]] = []
        if self.memory is not None:  # incident memory works even without a document index
            self.track_tool("incident_memory")
            similar = self.memory.find_similar(self.build_memory_query(state), k=3)

        if self.retriever is None:
            ev = RAGEvidence(query=query_text, similar_incidents=similar,
                             note="Knowledge base not configured; no documents retrieved.")
            return {"rag_evidence": ev.model_dump(mode="json"),
                    "_message": "Knowledge base not configured; skipped document retrieval"
                                + (f"; {len(similar)} similar past incident(s)" if similar else "")}

        seen: set[str] = set()
        chunks: list[RetrievedChunk] = []
        for q in queries:
            self.track_tool("retrieve")
            for r in self.retriever.retrieve(q, k=self.k):
                relevance = max(0.0, min(1.0, float(r.get("score", 0.0))))
                if relevance < self.min_relevance:
                    continue
                key = hashlib.md5(f"{r['source']}|{r['text'][:120]}".encode()).hexdigest()
                if key in seen:
                    continue
                seen.add(key)
                text, flagged = sanitize(r["text"])
                chunks.append(RetrievedChunk(text=text, source=r["source"], section=r.get("section"),
                                             page=r.get("page"), relevance=relevance, flagged=flagged))
        chunks = sorted(chunks, key=lambda c: c.relevance, reverse=True)[: self.k]

        ev = RAGEvidence(query=query_text, chunks=chunks, similar_incidents=similar)
        flagged_n = sum(c.flagged for c in chunks)
        msg = f"Retrieved {len(chunks)} chunk(s) from {len({c.source for c in chunks})} source(s)"
        if similar:
            msg += f"; {len(similar)} similar past incident(s)"
        if flagged_n:
            msg += f"; {flagged_n} chunk(s) had instruction-like content redacted"
        return {"rag_evidence": ev.model_dump(mode="json"), "_message": msg,
                "_data": {"sources": sorted({c.source for c in chunks})}}
