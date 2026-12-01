"""登记物理换件，保留操作者确认的接线及时间。"""
from uuid import UUID
from typing import Literal
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.hal.base_station_compatibility import canonical_payload_digest
from app.models.route_calibration import CalibrationReplacement
from app.models.switch_topology import SwitchTopology
from app.services.calibration.replacement import lock_chamber, preview_impact
from app.services.chamber_resolution import resolve_current_chamber

router = APIRouter(prefix='/lab-profiles/{lab_id}/calibration-replacements', tags=['换件复校'])


class ReplacementRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    topology_id: UUID
    revision: int = Field(ge=0)
    part: str = Field(min_length=6, max_length=500)
    previous_part: str = Field(min_length=1, max_length=250)
    new_part: str = Field(min_length=1, max_length=250)
    effective_at: AwareDatetime
    request_id: UUID
    confirmed: StrictBool
    preview_digest: str = Field(pattern='^[0-9a-f]{64}$')


class ReplacementSource(BaseModel):
    application_id: UUID
    frequency_mhz: float | None
    reference: str | None
    deducted_db: float | None


class ReplacementRoute(BaseModel):
    mode: str
    chain_id: str
    digest: str
    ce_port: str
    probe_id: int
    polarization: str
    status: Literal['affected', 'unaffected', 'unknown']
    reason: str
    sources: list[ReplacementSource]


class ReplacementPreview(BaseModel):
    routes: list[ReplacementRoute]
    warnings: list[str]
    digest: str


class ReplacementRecord(BaseModel):
    id: UUID
    request: ReplacementRequest
    impact: ReplacementPreview


@router.get('', response_model=list[ReplacementRecord])
def history(lab_id: UUID, topology_id: UUID, part: str, db: Session = Depends(get_db)):
    rows = db.query(CalibrationReplacement).filter_by(lab_id=lab_id, topology_id=topology_id)
    return sorted((dict(id=row.id, request=row.request, impact=row.impact) for row in rows
                   if row.request['part']==part),
                  key=lambda r: datetime.fromisoformat(r['request']['effective_at']), reverse=True)


def _preview(db, lab_id, topology_id, revision, part):
    impact = preview_impact(db, lab_id, topology_id, revision, part)
    return dict(**impact, digest=canonical_payload_digest(impact))


@router.get('/preview', response_model=ReplacementPreview)
def preview(lab_id: UUID, topology_id: UUID, revision: int, part: str, db: Session = Depends(get_db)):
    try:
        return _preview(db, lab_id, topology_id, revision, part)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('', status_code=201, response_model=ReplacementRecord)
def register(lab_id: UUID, body: ReplacementRequest, response: Response, db: Session = Depends(get_db)):
    if not body.confirmed or body.effective_at > datetime.now(timezone.utc):
        raise HTTPException(422, '请确认实际换件已经完成，并填写生效时间')
    data = body.model_dump(mode='json')
    try:
        chamber = resolve_current_chamber(db, lab_id)
        lock_chamber(db, chamber.id, writing=True)
        prior = db.get(CalibrationReplacement, body.request_id)
        if prior is not None:
            if prior.lab_id != lab_id or prior.request != data:
                raise ValueError('该登记编号已用于另一项换件操作')
            response.status_code = 200
            return dict(id=prior.id, request=prior.request, impact=prior.impact)
        db.query(SwitchTopology).filter_by(id=body.topology_id,chamber_id=chamber.id).with_for_update().first()
        impact = _preview(db, lab_id, body.topology_id, body.revision, body.part)
        if impact['digest'] != body.preview_digest:
            raise ValueError('通路影响范围已变，请重新预览')
        db.add(CalibrationReplacement(id=body.request_id, lab_id=lab_id, chamber_id=chamber.id,
                                      topology_id=body.topology_id, request=data, impact=impact))
        db.commit()
        return dict(id=body.request_id, request=data, impact=impact)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
