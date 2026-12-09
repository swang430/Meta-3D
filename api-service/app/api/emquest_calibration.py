"""EMQuest 历史输出校准导入、映射核对、采用与撤销接口。"""
from __future__ import annotations

import json
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.emquest_calibration import (
    ConfirmEmquestAdoptionRequest,
    EmquestAdoptionPreview,
    EmquestAdoptionRecord,
    EmquestBatchImportResponse,
    EmquestCoverageGapReport,
    EmquestImportDetail,
    EmquestImportSummary,
    EmquestRevocationRecord,
    EmquestRouteReviewSummary,
    RevokeEmquestAdoptionRequest,
    UpsertEmquestRouteReviewRequest,
)
from app.services.calibration.emquest_calibration import (
    build_emquest_coverage_gap_report,
    confirm_emquest_adoption,
    get_emquest_import_detail,
    import_emquest_files,
    list_emquest_adoptions,
    list_emquest_imports,
    list_emquest_route_reviews,
    preview_emquest_adoption,
    revoke_emquest_adoption,
    upsert_emquest_route_review,
)
from app.services.calibration.route_calibration import RouteApplicationConflict, RouteScopeConflict

router = APIRouter(prefix="/lab-profiles/{lab_profile_id}/emquest-calibrations", tags=["EMQuest 历史输出校准"])


@router.post("/imports", response_model=EmquestBatchImportResponse, status_code=201)
async def upload_emquest_imports(
    lab_profile_id: UUID,
    topology_id: UUID = Form(...),
    operating_mode: str = Form(...),
    roles_json: str = Form(..., description="与上传文件一一对应的角色列表 JSON"),
    tz_offset_minutes: int | None = Form(None),
    batch_key: UUID | None = Form(None),
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    """导入同批 EMQuest 输出 CSV 与关联原件；仅解析输出表的 External Gain。"""
    try:
        roles = json.loads(roles_json)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, f"文件角色列表不是合法 JSON：{exc}") from exc
    if not isinstance(roles, list) or len(roles) != len(files):
        raise HTTPException(422, "文件角色列表长度必须与上传文件数量一致")

    payload_files: list[tuple[str, str, bytes]] = []
    for role, upload in zip(roles, files):
        raw = await upload.read()
        payload_files.append((str(role), upload.filename or "", raw))

    try:
        effective_batch, summaries, duplicate_notices = import_emquest_files(
            db,
            lab_id=lab_profile_id,
            topology_id=topology_id,
            operating_mode=operating_mode,
            files=payload_files,
            tz_offset_minutes=tz_offset_minutes,
            batch_key=batch_key,
        )
        return EmquestBatchImportResponse(
            batch_key=effective_batch,
            files=summaries,
            duplicate_notices=duplicate_notices,
        )
    except RouteScopeConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/imports", response_model=list[EmquestImportSummary])
def get_emquest_imports(
    lab_profile_id: UUID,
    topology_id: UUID | None = Query(None),
    operating_mode: str | None = Query(None),
    db: Session = Depends(get_db),
):
    try:
        return list_emquest_imports(
            db,
            lab_profile_id,
            topology_id=topology_id,
            operating_mode=operating_mode,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/imports/{import_id}", response_model=EmquestImportDetail)
def get_emquest_import(
    lab_profile_id: UUID,
    import_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        return get_emquest_import_detail(db, lab_profile_id, import_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/reviews", response_model=EmquestRouteReviewSummary)
def save_emquest_review(
    lab_profile_id: UUID,
    body: UpsertEmquestRouteReviewRequest,
    db: Session = Depends(get_db),
):
    try:
        return upsert_emquest_route_review(db, lab_id=lab_profile_id, request=body)
    except RouteScopeConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/reviews", response_model=list[EmquestRouteReviewSummary])
def get_emquest_reviews(
    lab_profile_id: UUID,
    topology_id: UUID | None = Query(None),
    operating_mode: str | None = Query(None),
    import_id: UUID | None = Query(None),
    db: Session = Depends(get_db),
):
    try:
        return list_emquest_route_reviews(
            db,
            lab_profile_id,
            topology_id=topology_id,
            operating_mode=operating_mode,
            import_id=import_id,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/reviews/{review_id}/adoption-preview", response_model=EmquestAdoptionPreview)
def get_emquest_adoption_preview(
    lab_profile_id: UUID,
    review_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        return preview_emquest_adoption(db, lab_profile_id, review_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/adoptions", response_model=EmquestAdoptionRecord, status_code=201)
def create_emquest_adoption(
    lab_profile_id: UUID,
    body: ConfirmEmquestAdoptionRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    try:
        record, created = confirm_emquest_adoption(db, lab_profile_id, body)
        response.status_code = 201 if created else 200
        return record
    except RouteApplicationConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/adoptions", response_model=list[EmquestAdoptionRecord])
def get_emquest_adoptions(
    lab_profile_id: UUID,
    topology_id: UUID | None = Query(None),
    chain_id: str | None = Query(None),
    db: Session = Depends(get_db),
):
    try:
        return list_emquest_adoptions(db, lab_profile_id, topology_id=topology_id, chain_id=chain_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/adoptions/{adoption_id}/revocation", response_model=EmquestRevocationRecord, status_code=201)
def create_emquest_revocation(
    lab_profile_id: UUID,
    adoption_id: UUID,
    body: RevokeEmquestAdoptionRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    try:
        record, created = revoke_emquest_adoption(db, lab_profile_id, adoption_id, body)
        response.status_code = 201 if created else 200
        return record
    except RouteApplicationConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/coverage-gaps", response_model=EmquestCoverageGapReport)
def get_emquest_coverage_gaps(
    lab_profile_id: UUID,
    topology_id: UUID = Query(...),
    operating_mode: str = Query(...),
    target_frequency_mhz: float = Query(..., gt=0, allow_inf_nan=False),
    db: Session = Depends(get_db),
):
    try:
        return build_emquest_coverage_gap_report(
            db,
            lab_id=lab_profile_id,
            topology_id=topology_id,
            operating_mode=operating_mode,
            target_frequency_mhz=target_frequency_mhz,
        )
    except RouteScopeConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
