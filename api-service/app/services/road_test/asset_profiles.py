"""虚拟路测（传导 / OTA）共享的 DUT 与 SIM 卡资产列表与冻结快照解析。

严格脱敏：绝不暴露 SIMProfile.ki / opc 等鉴权凭据。
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from app.models.dut_profile import DUTProfile
from app.models.sim_profile import SIMProfile


def _dut_snapshot(row: DUTProfile) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "manufacturer": row.manufacturer,
        "model_name": row.model_name,
        "ue_category": row.ue_category,
        "supported_bands": list(row.supported_bands) if isinstance(row.supported_bands, list) else [],
    }


def _sim_snapshot(row: SIMProfile) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "imsi": row.imsi,
        "iccid": row.iccid,
        "card_kind": row.card_kind,
        "sim_form": row.sim_form,
    }


def list_active_dut_and_sim_options(db: Session) -> dict[str, list[dict]]:
    duts = (
        db.query(DUTProfile)
        .filter(DUTProfile.is_active.is_(True))
        .order_by(DUTProfile.name.asc(), DUTProfile.id.asc())
        .all()
    )
    sims = (
        db.query(SIMProfile)
        .filter(SIMProfile.is_active.is_(True))
        .order_by(SIMProfile.name.asc(), SIMProfile.id.asc())
        .all()
    )
    return {
        "dut_profiles": [_dut_snapshot(row) for row in duts],
        "sim_profiles": [_sim_snapshot(row) for row in sims],
    }


def resolve_dut_and_sim(
    db: Session,
    dut_profile_id: UUID | None,
    sim_profile_id: UUID | None,
) -> tuple[dict | None, dict | None, list[str]]:
    reasons: list[str] = []
    dut_snap: dict | None = None
    sim_snap: dict | None = None

    if dut_profile_id is not None:
        dut = db.get(DUTProfile, dut_profile_id)
        if dut is None or not dut.is_active:
            reasons.append("所选被测设备（DUT）档案不存在或已停用，请重新选择。")
        else:
            dut_snap = _dut_snapshot(dut)

    if sim_profile_id is not None:
        sim = db.get(SIMProfile, sim_profile_id)
        if sim is None or not sim.is_active:
            reasons.append("所选 SIM 卡档案不存在或已停用，请重新选择。")
        else:
            sim_snap = _sim_snapshot(sim)

    return dut_snap, sim_snap, reasons
