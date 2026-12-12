"""模拟演练的只读入口，与历史证书及正式校准分开。"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.lab_profile import LabProfile
from app.services.calibration import rehearsal_reports as reports

router = APIRouter(prefix="/lab-profiles/{lab_id}/calibration-rehearsals", tags=["模拟校准演练"])
ITEM = "/{kind}/{record_id}"


@router.get("", response_model=reports.RehearsalPage)
def list_rehearsals(lab_id: UUID, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                    db: Session = Depends(get_db)):
    if db.get(LabProfile, lab_id) is None:
        raise HTTPException(404, "实验室不存在。")
    return reports.history(db, lab_id, offset, limit)


@router.get(ITEM, response_model=reports.RehearsalDetail)
def rehearsal(lab_id: UUID, kind: reports.Kind, record_id: UUID, db: Session = Depends(get_db)):
    return reports.detail(db, lab_id, kind, record_id)


def _download(db, lab_id, kind, record_id, extension, media_type, render):
    report = reports.detail(db, lab_id, kind, record_id)
    if not report.complete:
        raise HTTPException(409, report.reason)
    filename = f"simulation-{kind}-{record_id}.{extension}"
    return Response(content=render(report), media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store",
    })


def _binary(media_type):
    return {200: {"content": {media_type: {"schema": {"type": "string", "format": "binary"}}}},
            404: {"description": "本实验室没有这条记录"}, 409: {"description": "演练证据不完整"}}


@router.get(ITEM + "/pdf", response_class=Response, responses=_binary("application/pdf"))
def rehearsal_pdf(lab_id: UUID, kind: reports.Kind, record_id: UUID, db: Session = Depends(get_db)):
    return _download(db, lab_id, kind, record_id, "pdf", "application/pdf", reports.pdf_bytes)


@router.get(ITEM + "/csv", response_class=Response, responses=_binary("text/csv"))
def rehearsal_csv(lab_id: UUID, kind: reports.Kind, record_id: UUID, db: Session = Depends(get_db)):
    return _download(db, lab_id, kind, record_id, "csv", "text/csv", reports.csv_bytes)
