"""P2-141: 校准换件同日时间篡改拦截 & 极化角色一致性硬门禁回归测试。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.database import Base
from app.models.route_calibration import CalibrationReplacement
from app.schemas.emquest_calibration import UpsertEmquestRouteReviewRequest
from app.services.calibration.emquest_calibration import (
    import_emquest_files,
    preview_emquest_adoption,
    upsert_emquest_route_review,
)
from app.services.calibration.replacement import preview_impact
from tests.test_p1_107_emquest_output_calibration import (
    _seed_lab_and_two_routes,
    _synthetic_output_csv,
)


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'p2_141.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _base_review_req(
    *,
    import_id,
    topology_id,
    chain_id: str,
    measured_at: datetime | None = None,
    measured_at_basis: str | None = None,
) -> UpsertEmquestRouteReviewRequest:
    return UpsertEmquestRouteReviewRequest(
        import_id=import_id,
        topology_id=topology_id,
        operating_mode="mimo_ota",
        chain_id=chain_id,
        file_port=1,
        frequency_mhz=1842.5,
        measured_at=measured_at,
        measured_at_basis=measured_at_basis,
        link_endpoints_verified=True,
        link_endpoints_note="已核对起点端口到参考天线输出接头",
        pa_state_verified=True,
        pa_state_note="功放正常开启，工作点已核对",
        reference_antenna_description="ETS 3164-08 SN-001",
        reference_antenna_position="静区中心垂直/水平朝向",
        loopback_correction_status="verified_deducted",
        loopback_correction_note="环回线已在 EMQuest 内扣除",
        validity_basis="现场台账确认该频点数据有效",
        reference_plane_alignment="already_at_reference_antenna_output",
        reference_plane_evidence="参考天线输出接头直接对齐",
        compensation_location="channel_engine_only",
        duplicate_compensation_checked=True,
        compensation_location_evidence="已核对 F64 工程未重复补偿",
        desired_status="approved",
    )


def test_same_day_measured_at_override_cannot_bypass_replacement_conflict(db_session):
    """原件测量后 1 小时登记换线，再把人工测量时间改为原件后 2 小时，仍必须被换线冲突阻断。"""
    chamber, lab, topology = _seed_lab_and_two_routes(db_session)
    csv_bytes = _synthetic_output_csv(
        filename="16V_1842.5.csv",
        start_time="2025/04/10 10:00:00",
        end_time="2025/04/10 10:05:00",
    )
    _, imported, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topology.id,
        operating_mode="mimo_ota",
        files=[("output_v", "16V_1842.5.csv", csv_bytes)],
        tz_offset_minutes=480,
    )
    imp = imported[0]
    assert imp.measured_at is not None

    # 原件测量后 1 小时登记换线（影响 chain-v）
    replaced_at = imp.measured_at + timedelta(hours=1)
    impact = preview_impact(
        db_session, lab.id, topology.id, topology.revision, "edge:chain-v"
    )
    db_session.add(
        CalibrationReplacement(
            id=uuid4(),
            lab_id=lab.id,
            chamber_id=chamber.id,
            topology_id=topology.id,
            request={
                "part": "edge:chain-v",
                "previous_part": "old-cable-v",
                "new_part": "new-cable-v",
                "effective_at": replaced_at.isoformat(),
            },
            impact=impact,
        )
    )
    db_session.commit()

    # 人工把测量时间改成原件后 2 小时（同一天内，相差仅 2 小时 < 24 小时）
    forged_time = imp.measured_at + timedelta(hours=2)
    review = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_base_review_req(
            import_id=imp.id,
            topology_id=topology.id,
            chain_id="chain-v",
            measured_at=forged_time,
            measured_at_basis="人工修改为换线后两小时",
        ),
    )
    assert review.status != "approved"
    assert review.replacement_blockers, "同一天修改测量时间绝不能绕过原件揭示的换线冲突"

    preview = preview_emquest_adoption(db_session, lab.id, review.id)
    assert preview.eligible_for_adoption is False
    assert preview.blockers


def test_explicit_polarization_role_blocks_mismatched_route_and_allows_mixed(db_session):
    """明确登记为 output_v 不能批准给水平通路 chain-h；output_h 不能给垂直通路；output_mixed 保留逐端口核对。"""
    _chamber, lab, topology = _seed_lab_and_two_routes(db_session)
    csv_v = _synthetic_output_csv(
        filename="16V_pol.csv",
        start_time="2025/04/10 10:00:00",
        end_time="2025/04/10 10:05:00",
    )
    csv_h = _synthetic_output_csv(
        filename="16H_pol.csv",
        start_time="2025/04/10 10:10:00",
        end_time="2025/04/10 10:15:00",
    )
    csv_mixed = _synthetic_output_csv(
        filename="mixed_pol.csv",
        start_time="2025/04/10 10:20:00",
        end_time="2025/04/10 10:25:00",
    )

    _, files_v, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topology.id,
        operating_mode="mimo_ota",
        files=[("output_v", "16V_pol.csv", csv_v)],
        tz_offset_minutes=480,
    )
    imp_v = files_v[0]
    review_v_to_h = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_base_review_req(
            import_id=imp_v.id, topology_id=topology.id, chain_id="chain-h"
        ),
    )
    assert review_v_to_h.status != "approved"
    assert any("垂直极化" in item for item in review_v_to_h.missing_items)
    preview_v_to_h = preview_emquest_adoption(db_session, lab.id, review_v_to_h.id)
    assert preview_v_to_h.eligible_for_adoption is False
    assert any("垂直极化" in item for item in preview_v_to_h.blockers)

    _, files_h, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topology.id,
        operating_mode="mimo_ota",
        files=[("output_h", "16H_pol.csv", csv_h)],
        tz_offset_minutes=480,
    )
    imp_h = files_h[0]
    review_h_to_v = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_base_review_req(
            import_id=imp_h.id, topology_id=topology.id, chain_id="chain-v"
        ),
    )
    assert review_h_to_v.status != "approved"
    assert any("水平极化" in item for item in review_h_to_v.missing_items)

    # 混合极化文件保留逐端口核对，允许批准给水平通路
    _, files_m, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topology.id,
        operating_mode="mimo_ota",
        files=[("output_mixed", "mixed_pol.csv", csv_mixed)],
        tz_offset_minutes=480,
    )
    imp_mixed = files_m[0]
    review_mixed = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_base_review_req(
            import_id=imp_mixed.id, topology_id=topology.id, chain_id="chain-h"
        ),
    )
    assert review_mixed.status == "approved"
    preview_mixed = preview_emquest_adoption(db_session, lab.id, review_mixed.id)
    assert preview_mixed.eligible_for_adoption is True
