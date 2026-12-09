"""P1-108 外部信号源半自动校准接口。"""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.external_source_calibration import (
    CreateExternalSourceSessionRequest,
    ExternalSourceSessionSummary,
    RunExternalSourceStepRequest,
)
from app.services.calibration.external_source_calibration import (
    InstrumentBusyConflict,
    create_external_source_session,
    get_external_source_session,
    list_external_source_sessions,
    run_reference_measurement,
    run_route_measurement,
)
from app.services.calibration.route_calibration import RouteScopeConflict

router = APIRouter(
    prefix="/lab-profiles/{lab_profile_id}/external-source-calibrations",
    tags=["外部信号源半自动校准"],
)


@router.post("/sessions", response_model=ExternalSourceSessionSummary, status_code=201)
def create_session(
    lab_profile_id: UUID,
    body: CreateExternalSourceSessionRequest,
    db: Session = Depends(get_db),
):
    try:
        return create_external_source_session(db, lab_id=lab_profile_id, request=body)
    except RouteScopeConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/sessions", response_model=list[ExternalSourceSessionSummary])
def list_sessions(
    lab_profile_id: UUID,
    topology_id: UUID | None = Query(None),
    operating_mode: str | None = Query(None),
    db: Session = Depends(get_db),
):
    try:
        return list_external_source_sessions(
            db,
            lab_profile_id,
            topology_id=topology_id,
            operating_mode=operating_mode,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/sessions/{session_id}", response_model=ExternalSourceSessionSummary)
def get_session(
    lab_profile_id: UUID,
    session_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        return get_external_source_session(db, lab_profile_id, session_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/sessions/{session_id}/reference", response_model=ExternalSourceSessionSummary)
def start_reference_step(
    lab_profile_id: UUID,
    session_id: UUID,
    body: RunExternalSourceStepRequest,
    db: Session = Depends(get_db),
):
    try:
        return run_reference_measurement(db, lab_id=lab_profile_id, session_id=session_id, request=body)
    except InstrumentBusyConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/sessions/{session_id}/route", response_model=ExternalSourceSessionSummary)
def start_route_step(
    lab_profile_id: UUID,
    session_id: UUID,
    body: RunExternalSourceStepRequest,
    db: Session = Depends(get_db),
):
    try:
        return run_route_measurement(db, lab_id=lab_profile_id, session_id=session_id, request=body)
    except InstrumentBusyConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
