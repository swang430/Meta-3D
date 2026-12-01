"""无须连接仪器，按保存接线的一段登记网络分析仪原始记录。"""
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import PurePath
from typing import Annotated, Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BeforeValidator, WithJsonSchema, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.switch_topology import SwitchTopology
from app.models.vna_sweep import VnaSweep
from app.services.calibration.vna_sweep import FREQUENCY_PATTERN, MAX_BYTES, compare_sweeps, frequency_text, parse_frequency, read_s21
from app.services.chamber_resolution import resolve_current_chamber

router = APIRouter(prefix="/lab-profiles/{lab_id}/vna-sweeps", tags=["网络分析仪扫频记录"])
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]

FrequencyText = Annotated[str, BeforeValidator(lambda v: frequency_text(v) if isinstance(v, Decimal) else v)]


class Measurement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    connection_id: Label
    direction: Literal["forward", "reverse"]
    source: Literal["instrument_export", "instrument_direct", "simulated", "unknown"]
    instrument: Label
    reference_planes: Label | None = None
    calibration_reference: Label | None = None
    applied_corrections: Label | None = None
    measured_at: AwareDatetime
    reference_ohms: float | None = Field(None, gt=0, allow_inf_nan=False)


class ImportedMeasurement(Measurement):
    source: Literal["instrument_export", "simulated", "unknown"]


class SweepSummary(BaseModel):
    id: UUID
    lab_id: UUID
    topology_id: UUID
    chamber_id: UUID
    revision: int
    connection_id: str
    filename: str
    sha256: str
    registered_at: datetime
    measurement: Measurement
    endpoints: list[tuple[str, str]]
    count: int
    start_hz: FrequencyText
    end_hz: FrequencyText
    phase_count: int
    status: Literal["待审阅"]


class SweepSample(BaseModel):
    frequency_hz: FrequencyText
    gain_db: float | None
    phase_deg: float | None


class SweepDetail(BaseModel):
    record: SweepSummary
    samples: list[SweepSample]
    review_notes: list[str]


class SweepDifference(BaseModel):
    frequency_hz: FrequencyText
    gain_change_db: float | None
    phase_change_deg: float | None


class SweepComparison(BaseModel):
    samples: list[SweepDifference]
    formal_verdict: None


def _record(db, lab_id, sweep_id):
    row = db.query(VnaSweep).filter_by(id=sweep_id, lab_id=lab_id).one_or_none()
    if row is None:
        raise HTTPException(404, "当前实验室找不到这份扫频记录")
    return row


def _saved_samples(row):
    legacy = not isinstance(row.details["start_hz"], str)
    return read_s21(row.filename, row.raw, legacy=legacy)


def _summary(row, samples=None):
    details = row.details
    if not isinstance(details["start_hz"], str) or not isinstance(details["end_hz"], str):
        # 旧版摘要使用浮点数。频点以保存的原始文件为准。
        if samples is None:
            samples = _saved_samples(row)
        details = dict(details, start_hz=frequency_text(samples[0]["frequency_hz"]),
                       end_hz=frequency_text(samples[-1]["frequency_hz"]))
    return dict(id=row.id, lab_id=row.lab_id, topology_id=row.topology_id, revision=row.revision,
                connection_id=row.connection_id, filename=row.filename, sha256=row.sha256,
                registered_at=row.created_at, **details)


@router.post("", response_model=SweepSummary)
def import_sweep(lab_id: UUID, topology_id: UUID, file: Annotated[UploadFile, File(), WithJsonSchema({"type":"string","format":"binary"})],
                 measurement: str = Form(..., max_length=8192), db: Session = Depends(get_db)):
    try:
        spec = ImportedMeasurement.model_validate_json(measurement)
        raw = file.file.read(MAX_BYTES + 1)
        filename = PurePath((file.filename or "").replace(chr(92), "/")).name
        if not filename.lower().endswith((".s2p", ".csv")):
            raise ValueError("导入文件须为两端口 .s2p 或逐频 CSV")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return save_sweep(db, lab_id, topology_id, spec, filename, raw)


def sweep_endpoints(db, lab_id, topology_id, spec):
    """导入和直接采集共用实际接头；采集前核一次，保存时重新加锁核对。"""
    try:
        chamber = resolve_current_chamber(db, lab_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    graph = db.query(SwitchTopology).filter_by(id=topology_id, chamber_id=chamber.id).with_for_update().one_or_none()
    if graph is None or graph.revision != spec.revision:
        raise HTTPException(409, "所选接线与服务器版本不符，请重新读取接线图")
    edge = next((e for e in graph.connections if e["id"] == spec.connection_id), None)
    if not edge or not all(edge.get(k) for k in ("source", "source_pin", "target", "target_pin")):
        raise HTTPException(422, "所选物理接线缺少起止节点或接头，请在拓扑中补全")
    endpoints = [[edge["source"], edge["source_pin"]], [edge["target"], edge["target_pin"]]]
    if spec.direction == "reverse":
        endpoints.reverse()
    return chamber, graph, endpoints


def save_sweep(db, lab_id, topology_id, spec, filename, raw, *, commit=True):
    try:
        samples = read_s21(filename, raw)
        if filename.lower().endswith(".s2p"):
            header = next(line for line in raw.decode("utf-8-sig").splitlines() if line.lstrip().startswith("#"))
            ohms = float(header.partition("!")[0].split()[-1])
            if spec.reference_ohms is not None and spec.reference_ohms != ohms:
                raise ValueError("填写的阻抗与原始文件不一致")
            spec.reference_ohms = ohms
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    chamber, graph, endpoints = sweep_endpoints(db, lab_id, topology_id, spec)
    signature = sha256(raw).hexdigest()
    measured = dict(measurement=spec.model_dump(mode="json"), chamber_id=str(chamber.id), endpoints=endpoints)
    identity = json.dumps([str(lab_id), str(topology_id), filename, signature, measured], sort_keys=True)
    identifier = uuid5(NAMESPACE_URL, identity)
    # 按原件、接线和测量条件辨认旧编号，解析器显示精度的变化不会产生第二份档案。
    candidates = db.query(VnaSweep).filter_by(lab_id=lab_id, topology_id=topology_id, filename=filename,
                                               revision=graph.revision, connection_id=spec.connection_id,
                                               sha256=signature)
    for existing in candidates:
        if all(existing.details.get(key) == value for key, value in measured.items()):
            return _summary(existing, samples)
    details = dict(measured, count=len(samples), start_hz=frequency_text(samples[0]["frequency_hz"]),
                   end_hz=frequency_text(samples[-1]["frequency_hz"]),
                   phase_count=sum(s["phase_deg"] is not None for s in samples), status="待审阅")
    row = VnaSweep(id=identifier, lab_id=lab_id, topology_id=topology_id, revision=graph.revision,
                   connection_id=spec.connection_id, filename=filename, sha256=signature, raw=raw, details=details)
    db.add(row)
    try:
        db.flush()
        if commit:
            db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(VnaSweep, identifier)
        if existing is None:
            raise
        return _summary(existing)
    return _summary(row)


@router.get("", response_model=list[SweepSummary])
def list_sweeps(lab_id: UUID, topology_id: UUID, connection_id: str, skip: int = Query(0, ge=0),
                db: Session = Depends(get_db)):
    rows = db.query(VnaSweep).filter_by(lab_id=lab_id, topology_id=topology_id, connection_id=connection_id)
    return [_summary(row) for row in rows.order_by(VnaSweep.created_at.desc(), VnaSweep.id.desc()).offset(skip).limit(50)]


@router.get("/{sweep_id}/raw", response_class=Response, responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
def raw_sweep(lab_id: UUID, sweep_id: UUID, db: Session = Depends(get_db)):
    row = _record(db, lab_id, sweep_id)
    return Response(row.raw, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{row.id}{PurePath(row.filename).suffix.lower()}"'})


def _target_frequency(frequency_hz: Annotated[str, StringConstraints(pattern=FREQUENCY_PATTERN)] | None = None):
    if frequency_hz is None:
        return None
    try:
        return parse_frequency(frequency_hz)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/{sweep_id}", response_model=SweepDetail)
def view_sweep(lab_id: UUID, sweep_id: UUID, frequency_hz: Decimal | None = Depends(_target_frequency),
               purpose: Literal["gain", "phase", "field", "system"] = "gain",
               db: Session = Depends(get_db)):
    row = _record(db, lab_id, sweep_id)
    samples = _saved_samples(row)
    summary = _summary(row, samples)
    if frequency_hz is not None:
        samples = [s for s in samples if s["frequency_hz"] == frequency_hz]
    notes = []
    record = row.details["measurement"]
    graph = db.get(SwitchTopology, row.topology_id)
    try:
        chamber = resolve_current_chamber(db, lab_id)
    except ValueError:
        chamber = None
    if not graph or not chamber or chamber.id != graph.chamber_id or graph.revision != row.revision:
        notes.append("接线或暗室已变更，只能按原接头回放历史测量。")
    if record["source"] not in ("instrument_export", "instrument_direct"):
        notes.append("来源为模拟或待核对，只能用于查看和演练。")
    if not record["reference_planes"] or not record["calibration_reference"] or not record["applied_corrections"]:
        notes.append("校准参考面、参考件记录或已扣除的补偿尚未填全。")
    if record.get("reference_ohms") is None:
        notes.append("缺少测量参考阻抗，请从仪器设置或原始导出记录核对。")
    if purpose in ("field", "system"):
        notes.append("两个接头之间的传输记录无法确认测试区场强、整机对齐或空间均匀性。")
    if frequency_hz is None:
        notes.append("请指定目标频点核对实测覆盖。")
    elif not samples:
        notes.append("目标频点没有实测记录，未作插值。")
    elif purpose == "phase" and samples[0]["phase_deg"] is None:
        notes.append("目标频点缺少相位，本记录不能用于相位核对。")
    elif purpose == "gain" and samples[0]["gain_db"] is None:
        notes.append("目标频点没有有限幅度读数。")
    if not notes:
        notes.append("可按记录中的端点和频点审阅这段传输；正式采用仍需另行确认。")
    return dict(record=summary, samples=samples, review_notes=notes)


@router.get("/{sweep_id}/compare/{before_id}", response_model=SweepComparison)
def compare(lab_id: UUID, sweep_id: UUID, before_id: UUID,
            frequency_hz: Decimal | None = Depends(_target_frequency),
            db: Session = Depends(get_db)):
    new, old = [_record(db, lab_id, key) for key in (sweep_id, before_id)]
    left, right = old.details, new.details
    if (old.id == new.id or old.topology_id != new.topology_id or old.connection_id != new.connection_id
            or any(left[k] != right[k] for k in ("endpoints", "chamber_id"))):
        raise HTTPException(422, "请选择同一接线、同一方向和端点的另一份记录")
    for key, label in (("reference_planes", "参考面"), ("instrument", "仪器"),
                       ("calibration_reference", "校准依据"), ("applied_corrections", "已扣除补偿"),
                       ("source", "测量来源"), ("reference_ohms", "参考阻抗")):
        a, b = (detail["measurement"].get(key) for detail in (left, right))
        if key == "source" and {a, b} == {"instrument_export", "instrument_direct"}:
            continue  # 可审阅同一仪器的导出与直接读回，其他条件仍须逐项一致。
        if not a or a != b or (key == "source" and a == "unknown"):
            raise HTTPException(422, f"两次测量的{label}缺失或不一致，暂不能对照。")
    return {"samples": compare_sweeps(_saved_samples(old), _saved_samples(new), frequency_hz),
            "formal_verdict": None}
