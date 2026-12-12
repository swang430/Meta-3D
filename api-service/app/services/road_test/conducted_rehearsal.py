"""已核实的模拟设备工程：每根物理电缆独立演练，不产生仪器读数或补偿。"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.vrt_conducted_rehearsal import VrtConductedRehearsal
from .scenario_reference import scenario_digest


class CableRehearsal(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    cable_id: str
    segment: Literal["tx", "rx"]
    source_port: int
    target_port: int
    source: Literal["topology", "manual", "missing"]
    input_loss_db: float | None
    samples_dbm: list[float]
    loss_db: float | None


class ConductedRehearsalPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    source: Literal["simulated_port_rehearsal"]
    mock_only: Literal[True]
    formal_eligible: Literal[False]
    algorithm: Literal["symmetric_dbm_mean_v1"]
    reference_dbm: float
    lab_id: str
    scope: dict
    frequency_mhz: float
    bandwidth_mhz: float
    rows: list[CableRehearsal]
    complete: bool
    sha256: str


class ConductedRehearsalRecord(ConductedRehearsalPreview):
    id: str
    created_at: str
    preview_sha256: str


def rehearsal_scope(snapshot, network):
    # 不把模拟证据塞进真实校准或接收功率计划。绑定中包含两台仪器的绑定摘要及工程工作点。
    scope = {key: snapshot.get(key) for key in (
        "scenario_id", "scenario_version", "scenario_sha256", "topology_id", "wiring_revision",
        "direction", "port_mapping", "binding", "asset", "road_project", "device_configuration_key",
        "dut_profile_id", "sim_profile_id", "diagnostic_mac_profile", "test_settings",
        "operating_frequency_mhz",
    )}
    # 同一档案编号可原地换件。仅摘要本次已解析的脱敏快照，未选档案不影响旧范围。
    for key in ("dut_profile_snapshot", "sim_profile_snapshot"):
        if snapshot.get(key) is not None:
            scope[key + "_sha256"] = scenario_digest(snapshot[key])
    scope["network"] = network.model_dump(mode="json")
    return scope


def _cables(reference):
    seen = {}
    for segment, start, end in (("tx", "tx", "input_port"), ("rx", "output_port", "rx")):
        for path in reference["ports"]:
            key = (segment, path[start], path[end])
            value = (path[segment + "_cable"], path[segment + "_loss_db"])
            if seen.setdefault(key, value) != value:
                raise HTTPException(409, "同一段电缆的接线或损耗不一致，请核对拓扑。")
    names = [name.strip() for name, _ in seen.values()]
    if len(seen) != 4 or len(set(names)) != 4 or not all(names):
        raise HTTPException(409, "请为两发两收的四根电缆分别登记唯一标识。")
    return seen


def preview_rehearsal(scope, reference, losses):
    cables = _cables(reference)
    if losses.keys() - {name for name, loss in cables.values() if loss is None}:
        raise HTTPException(409, "只能为当前接线中未登记损耗的电缆填写本次模拟值。请重新预览。")
    rows = []
    for (segment, start, end), (name, original) in cables.items():
        value = original if original is not None else losses.get(name)
        row = dict(cable_id=name, segment=segment, source_port=start, target_port=end,
                   input_loss_db=value, samples_dbm=[], loss_db=None, source="missing")
        if value is not None:
            # 虚拟参考功率 0 dBm，按 dBm 数值作算术平均；不包含模拟器内部信道。
            center = -Decimal(str(value))
            samples = [center + Decimal(i) / 100 for i in (-10, -5, 0, 5, 10)]
            raw = list(map(float, samples))
            if value < 0 or len(set(raw)) != 5:
                raise HTTPException(409, f"电缆 {name} 的损耗不能用于五点演练，请核对数值。")
            row.update(source="topology" if original is not None else "manual",
                       samples_dbm=raw, loss_db=float(-sum(samples) / 5))
        rows.append(row)
    data = dict(source="simulated_port_rehearsal", mock_only=True, formal_eligible=False,
                algorithm="symmetric_dbm_mean_v1", reference_dbm=0.0, scope=scope,
                lab_id=reference["lab_id"], frequency_mhz=reference["frequency_mhz"],
                bandwidth_mhz=reference["bandwidth_mhz"], rows=rows,
                complete=all(r["loss_db"] is not None for r in rows))
    return {**data, "sha256": scenario_digest(data)}


def load_rehearsal(db: Session, lab_id: UUID, record_id: UUID) -> dict:
    """只从指定实验室读原始记录；不加载现用拓扑，也不重新生成样本。"""
    row = db.query(VrtConductedRehearsal).filter_by(id=record_id, lab_id=lab_id).one_or_none()
    if row is None:
        raise HTTPException(404, "本实验室没有这条传导演练记录。")
    try:
        data = row.evidence
        result = {**data, "sha256": row.sha256}
        ConductedRehearsalRecord.model_validate(result)
        if (data["id"] == str(record_id) and data["lab_id"] == str(lab_id)
                and data["mock_only"] is True and data["formal_eligible"] is False
                and data["complete"] and len(data["rows"]) == 4
                and scenario_digest(data) == row.sha256):
            return result
    except (TypeError, ValueError) as exc:
        raise HTTPException(409, "传导演练记录格式损坏，无法核对。") from exc
    raise HTTPException(409, "传导演练记录不完整或摘要不一致，无法核对。")


def save_rehearsal(db: Session, preview, preview_sha256: str, key: UUID):
    if not preview["complete"] or preview_sha256 != preview["sha256"]:
        raise HTTPException(409, "线损未填齐或预览已变化，请重新预览。")
    lab_id = UUID(preview["lab_id"])
    now = datetime.now(timezone.utc)
    record_id = uuid4()
    evidence = {**preview, "id": str(record_id), "created_at": now.isoformat()}
    evidence["preview_sha256"] = evidence.pop("sha256")
    db.add(VrtConductedRehearsal(
        id=record_id, lab_id=lab_id, idempotency_key=key, created_at=now,
        evidence=evidence, sha256=scenario_digest(evidence),
    ))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(VrtConductedRehearsal).filter_by(lab_id=lab_id, idempotency_key=key).one_or_none()
        if existing is None:
            raise
        saved = load_rehearsal(db, lab_id, existing.id)
        if saved["preview_sha256"] != preview_sha256:
            raise HTTPException(409, "同一次保存已登记另一份预览，请核对原记录。")
        return saved
    return load_rehearsal(db, lab_id, record_id)
