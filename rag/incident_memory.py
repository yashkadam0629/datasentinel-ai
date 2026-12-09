"""Incident memory (Feature A): past incidents, causes and fixes, searchable by similarity.

Only VERIFIED incidents are returned by default, so unproven diagnoses never reinforce
themselves. Implements the `IncidentMemory` protocol used by RAGDocumentationAgent.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from rag.embeddings import Embedder
from rag.vector_store import VectorStore

logger = logging.getLogger(__name__)


class IncidentMemory:
    def __init__(self, store: VectorStore, embedder: Embedder, min_similarity: Optional[float] = None) -> None:
        self.store, self.embedder = store, embedder
        self.min_similarity = embedder.recommended_min_relevance if min_similarity is None else min_similarity

    def record(self, *, incident_id: str, title: str, category: str, root_cause: str, fix_summary: str = "",
               outcome: str = "unverified", pipeline: str = "", facts: Optional[list[str]] = None) -> None:
        """Store (or replace) an incident. outcome: verified | rejected | unverified | rolled_back."""
        text = f"{title}. Category: {category}. Root cause: {root_cause}. ".replace("_", " ") + " ".join(facts or [])
        self.store.delete({"incident_id": incident_id})
        self.store.add(
            ids=[f"incident:{incident_id}"], texts=[text], embeddings=self.embedder.embed([text]),
            metadatas=[{"incident_id": incident_id, "category": category, "root_cause": root_cause[:500],
                        "fix_summary": fix_summary[:500], "outcome": outcome, "pipeline": pipeline,
                        "recorded_at": datetime.now(timezone.utc).isoformat()}])

    def record_from_state(self, state: dict[str, Any], title: str = "") -> None:
        """Build a memory entry from a finished workflow state."""
        rc, fix = state.get("root_cause") or {}, state.get("fix") or {}
        stage = fix.get("stage")
        outcome = {"verified": "verified", "rejected": "rejected", "rolled_back": "rolled_back"}.get(stage, "unverified")
        anomaly = state.get("anomaly") or {}
        self.record(incident_id=state["incident_id"], title=title or anomaly.get("anomaly_type", "incident"),
                    category=rc.get("category", "unknown"), root_cause=rc.get("root_cause", ""),
                    fix_summary=fix.get("explanation", ""), outcome=outcome,
                    pipeline=(state.get("execution") or {}).get("pipeline_name", ""),
                    facts=rc.get("confirmed_facts"))

    def forget(self, incident_id: str) -> None:
        """Remove an incident from memory (used when its record is deleted, e.g. a demo reset)."""
        self.store.delete({"incident_id": incident_id})

    def find_similar(self, query: str, k: int = 3, verified_only: bool = True) -> list[dict[str, Any]]:
        where = {"outcome": "verified"} if verified_only else None
        hits = self.store.query(self.embedder.embed([query])[0], k=k, where=where)
        return [{"incident_id": h.metadata.get("incident_id"), "category": h.metadata.get("category"),
                 "root_cause": h.metadata.get("root_cause"), "fix_summary": h.metadata.get("fix_summary"),
                 "outcome": h.metadata.get("outcome"), "pipeline": h.metadata.get("pipeline"),
                 "similarity": round(h.similarity, 3)}
                for h in hits if h.similarity >= self.min_similarity]
