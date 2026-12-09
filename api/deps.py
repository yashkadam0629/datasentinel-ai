"""API-level dependencies: the application container and common error mapping."""
from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request

from backend.container import Container
from services.incident_service import IncidentConflict
from services.pipeline_service import PipelineError
from services.workflow_service import WorkflowNotFound, WorkflowStateError
from agents.human_approval_agent import ApprovalError, ApprovalNotAllowed


def get_container(request: Request) -> Container:
    c = getattr(request.app.state, "container", None)
    if c is None:
        raise HTTPException(503, "Application is still starting")
    return c


AppContainer = Annotated[Container, Depends(get_container)]


def http_error(exc: Exception) -> HTTPException:
    """Translate domain exceptions into HTTP errors (no stack traces leak to clients)."""
    if isinstance(exc, ApprovalNotAllowed):
        return HTTPException(403, str(exc))
    if isinstance(exc, (IncidentConflict, WorkflowStateError, ApprovalError)):
        return HTTPException(409, str(exc))
    if isinstance(exc, (WorkflowNotFound, LookupError)):
        return HTTPException(404, str(exc) or "Not found")
    if isinstance(exc, PipelineError):
        return HTTPException(400, str(exc))
    return HTTPException(500, "Internal error")
