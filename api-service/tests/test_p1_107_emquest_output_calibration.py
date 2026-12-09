"""P1-107 EMQuest 历史输出校准导入、核对、采用、换件失效、冻结与补偿回归测试。

所有测试样本均为基于 20250410(5G n3) 输出 CSV 格式构造的可提交合成小样，不含客户原件。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.database import Base
from app.models.chamber import ChamberConfiguration
from app.models.lab_profile import LabProfile
from app.models.route_calibration import CalibrationReplacement
from app.models.switch_topology import SwitchTopology
from app.models.test_plan import TestCase, TestExecution
from app.services.calibration.emquest_calibration import (
    build_emquest_coverage_gap_report,
    confirm_emquest_adoption,
    import_emquest_files,
    preview_emquest_adoption,
    revoke_emquest_adoption,
    upsert_emquest_route_review,
)
from app.services.calibration.emquest_parser import parse_emquest_output_csv
from app.services.calibration.replacement import preview_impact
from app.services.mimo_ota.calibration_traceability import build_calibration_traceability
from app.services.mimo_ota.path_loss_application import (
    build_frozen_path_loss_application,
    path_loss_application_message,
)
from app.services.mimo_ota.route_calibration_freeze import (
    FREEZE_KEY,
    freeze_execution_route_compensation,
    frozen_route_identity_error,
    read_execution_route_compensation,
    resolve_effective_route_compensation,
)
from app.schemas.emquest_calibration import (
    ConfirmEmquestAdoptionRequest,
    RevokeEmquestAdoptionRequest,
    UpsertEmquestRouteReviewRequest,
)


@pytest.fixture
def db_session(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'p1_107.sqlite'}",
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


def _synthetic_output_csv(
    *,
    filename: str = "synthetic_16V_1842.5_1880.csv",
    start_time: str = "2025/04/10 19:31:36",
    end_time: str = "2025/04/10 19:33:16",
    ports: tuple[int, ...] = (1, 3),
    ext_1842: tuple[float, ...] = (-24.6293, -25.5437),
    ext_1880: tuple[float, ...] = (-23.9567, -24.9993),
    internal: float = -21.0206,
    include_external: bool = True,
) -> bytes:
    """可提交合成小样（格式参照 20250410 5G n3 EMQuest 输出 CSV）。"""
    port_cols = ",".join(str(p) for p in ports)
    gain_cols = ",".join("Gain  (dB)" for _ in ports)
    tot_1842 = ",".join(f"{internal + v:.4f}" for v in ext_1842)
    tot_1880 = ",".join(f"{internal + v:.4f}" for v in ext_1880)
    int_row = ",".join(f"{internal:.4f}" for _ in ports)
    ext_1842_row = ",".join(f"{v:.4f}" for v in ext_1842)
    ext_1880_row = ",".join(f"{v:.4f}" for v in ext_1880)
    lines = [
        f'"File Name:        {filename}\n'
        f"Test Method:      RF Channel Emulator Output Calibration Measurement\n"
        f"Test Start Time:  {start_time}\n"
        f"Test End Time:    {end_time}\n"
        f'Comments:         synthetic sample for P1-107 tests"',
        "DataType,,,,",
        f"Total Gain,Output Port,{port_cols},",
        f",Frequency  (MHz),{gain_cols},",
        f",1842.5,{tot_1842},",
        f",1880,{tot_1880},",
        ",,,,",
        f"Internal Gain,Output Port,{port_cols},",
        f",Frequency  (MHz),{gain_cols},",
        f",1842.5,{int_row},",
        f",1880,{int_row},",
        ",,,,",
    ]
    if include_external:
        lines.extend(
            [
                f"External Gain,Output Port,{port_cols},",
                f",Frequency  (MHz),{gain_cols},",
                f",1842.5,{ext_1842_row},",
                f",1880,{ext_1880_row},",
                ",,,,",
            ]
        )
    lines.extend(
        [
            "Reference Gain,Frequency  (MHz),Gain  (dB),,",
            f",1842.5,{min(ext_1842):.4f},,",
            f",1880,{min(ext_1880):.4f},,",
        ]
    )
    return "\n".join(lines).encode("utf-8")


def _seed_lab_and_two_routes(db):
    chamber = ChamberConfiguration(
        id=uuid4(),
        name="P1-107 隔离暗室",
        chamber_radius_m=5.0,
        quiet_zone_diameter_m=2.0,
        num_probes=1,
        num_polarizations=2,
        probe_gain_dbi=6.0,
        typical_cable_loss_db=10.0,
    )
    db.add(chamber)
    db.flush()

    lab = LabProfile(
        id=uuid4(),
        name="P1-107 隔离实验室",
        chamber_config_id=chamber.id,
        is_active=True,
    )
    db.add(lab)
    db.flush()

    topology = SwitchTopology(
        id=uuid4(),
        switch_category_id=uuid4(),
        name="P1-107 双极化接线图",
        chamber_id=chamber.id,
        revision=1,
        is_active=True,
        is_default=True,
        nodes=[
            {"id": "ce-1", "type": "ce_port", "label": "F64 Out 1", "params": {"ce_port": "1"}},
            {"id": "ce-2", "type": "ce_port", "label": "F64 Out 2", "params": {"ce_port": "2"}},
            {"id": "probe-v", "type": "probe", "label": "探头1垂直", "params": {"probe_id": 1, "polarization": "V"}},
            {"id": "probe-h", "type": "probe", "label": "探头1水平", "params": {"probe_id": 1, "polarization": "H"}},
        ],
        connections=[
            {"id": "chain-v", "source": "ce-1", "source_pin": "out", "target": "probe-v", "target_pin": "in", "modes": ["mimo_ota"]},
            {"id": "chain-h", "source": "ce-2", "source_pin": "out", "target": "probe-h", "target_pin": "in", "modes": ["mimo_ota"]},
        ],
        operating_modes=[
            {"id": "mimo_ota", "name": "MIMO OTA", "active_connections": ["chain-v", "chain-h"]},
            {"id": "calibration", "name": "校准", "active_connections": []},
        ],
    )
    db.add(topology)
    db.commit()
    return chamber, lab, topology


def _approved_review_request(
    *,
    import_id,
    topology_id,
    chain_id: str,
    file_port: int,
    frequency_mhz: float = 1842.5,
    measured_at: datetime | None = None,
    plane_alignment: str = "already_at_reference_antenna_output",
    ant_gain_db: float | None = None,
    ant_sign: str | None = None,
    comp_location: str = "channel_engine_only",
    dup_checked: bool = True,
    desired_status: str = "approved",
) -> UpsertEmquestRouteReviewRequest:
    return UpsertEmquestRouteReviewRequest(
        import_id=import_id,
        topology_id=topology_id,
        operating_mode="mimo_ota",
        chain_id=chain_id,
        file_port=file_port,
        frequency_mhz=frequency_mhz,
        measured_at=measured_at,
        link_endpoints_verified=True,
        link_endpoints_note="已核对 F64 输出口至参考偶极子输出接头实物接线",
        pa_state_verified=True,
        pa_state_note="功放开启，增益档位与 2025-04-10 校准一致",
        reference_antenna_description="ETS 3126-1800 SN 00271041",
        reference_antenna_position="暗室中心静区 1.5m 高度",
        loopback_correction_status="verified_deducted",
        loopback_correction_note="已核对 Loopback cable.csv 损耗并扣除",
        validity_basis="现场复核未改动射频链路，适用于 1842.5 MHz 复查",
        reference_plane_alignment=plane_alignment,
        reference_plane_evidence="已核对原件参考面与参考天线输出接头对应关系",
        reference_antenna_gain_db=ant_gain_db,
        reference_antenna_correction_sign=ant_sign,
        reference_antenna_gain_source="3126-1800_00271041_Gain.rsp" if ant_gain_db is not None else None,
        compensation_location=comp_location,
        duplicate_compensation_checked=dup_checked,
        compensation_location_evidence="已查 F64 输出损耗为 0 dB，仅由本系统信道引擎施加一次",
        desired_status=desired_status,
    )


def test_parser_extracts_external_gain_and_preserves_sign():
    raw = _synthetic_output_csv(ports=(1, 3), ext_1842=(-24.6293, 5.5000))
    parsed = parse_emquest_output_csv("sample.csv", raw, tz_offset_minutes=480)
    eg = parsed["external_gain"]
    assert eg["ports"] == [1, 3]
    assert eg["frequencies_mhz"] == [1842.5, 1880.0]
    # 基准衰减：-24.6293 dB
    assert eg["values"]["1"]["1842.5"] == pytest.approx(-24.6293)
    # 净放大方向：+5.5 dB（不得取绝对值）
    assert eg["values"]["3"]["1842.5"] == pytest.approx(5.5)


def test_parser_rejects_missing_external_gain_without_fallback():
    raw = _synthetic_output_csv(include_external=False)
    with pytest.raises(ValueError) as exc_info:
        parse_emquest_output_csv("no_ext.csv", raw)
    assert "no_ext.csv" in str(exc_info.value)
    assert "External Gain" in str(exc_info.value)


def test_duplicate_import_detected_and_gap_report_identifies_missing_port_and_freq(db_session):
    _, lab, topo = _seed_lab_and_two_routes(db_session)
    raw = _synthetic_output_csv(ports=(1, 3), ext_1842=(-24.6293, 5.5))
    _, files1, notices1 = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        files=[("output_v", "synthetic_16V.csv", raw)],
        tz_offset_minutes=480,
    )
    assert len(files1) == 1
    assert notices1 == []
    assert files1[0].sha256 == hashlib.sha256(raw).hexdigest()

    # 再次导入同一原件应识别重复
    _, files2, notices2 = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        files=[("output_v", "copy_16V.csv", raw)],
        tz_offset_minutes=480,
    )
    assert files2[0].id == files1[0].id
    assert len(notices2) == 1

    # 仅映射 chain-v，故意留空 chain-h
    review_v = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=files1[0].id,
            topology_id=topo.id,
            chain_id="chain-v",
            file_port=1,
            frequency_mhz=1842.5,
        ),
    )
    assert review_v.status == "approved"
    assert review_v.net_loss_db == pytest.approx(24.6293)

    # 1842.5 MHz 缺口检查：明确指出 chain-h 缺端口映射
    gap_1842 = build_emquest_coverage_gap_report(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        target_frequency_mhz=1842.5,
    )
    by_chain = {r.chain_id: r for r in gap_1842.rows}
    assert by_chain["chain-v"].status == "approved_not_adopted"
    assert by_chain["chain-h"].status == "missing_port_mapping"

    # 样本外 2565 MHz 缺口检查：明确指出 chain-v 缺 2565 MHz 频点
    gap_2565 = build_emquest_coverage_gap_report(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        target_frequency_mhz=2565.0,
    )
    by_chain_2565 = {r.chain_id: r for r in gap_2565.rows}
    assert by_chain_2565["chain-v"].status == "missing_frequency"
    assert "2565" in by_chain_2565["chain-v"].recommendation


def test_net_gain_direction_and_antenna_gain_restoration_and_duplicate_comp_block(db_session):
    _, lab, topo = _seed_lab_and_two_routes(db_session)
    # 端口 3 为净放大 +5.5 dB
    raw = _synthetic_output_csv(ports=(1, 3), ext_1842=(-24.6293, 5.5))
    _, files, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        files=[("output_mixed", "gain_test.csv", raw)],
        tz_offset_minutes=480,
    )

    # 1. 净放大 +5.5 dB 对应净损耗 -5.5 dB（绝不取绝对值）
    rev_gain = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=files[0].id,
            topology_id=topo.id,
            chain_id="chain-h",
            file_port=3,
            frequency_mhz=1842.5,
        ),
    )
    assert rev_gain.status == "approved"
    assert rev_gain.external_gain_db == pytest.approx(5.5)
    assert rev_gain.net_loss_db == pytest.approx(-5.5)

    # 2. 有据参考天线增益还原（EMQuest 减过 2.15 dB → 还原加回 +2.15 → external=-22.4793 → net_loss=22.4793）
    rev_restored = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=files[0].id,
            topology_id=topo.id,
            chain_id="chain-v",
            file_port=1,
            frequency_mhz=1842.5,
            plane_alignment="restored_with_antenna_gain",
            ant_gain_db=2.15,
            ant_sign="subtracted_in_emquest",
        ),
    )
    assert rev_restored.status == "approved"
    assert rev_restored.net_loss_db == pytest.approx(22.4793)

    # 3. 补偿施加位置不明或他处已补 → 强制保持 pending_review 且不能采用
    rev_dup = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=files[0].id,
            topology_id=topo.id,
            chain_id="chain-v",
            file_port=1,
            frequency_mhz=1880.0,
            comp_location="f64_output_loss",
            dup_checked=False,
            desired_status="approved",
        ),
    )
    assert rev_dup.status == "pending_review"
    preview = preview_emquest_adoption(db_session, lab.id, rev_dup.id)
    assert preview.eligible_for_adoption is False


def test_adopt_freeze_trace_and_replacement_before_and_after(db_session):
    chamber, lab, topo = _seed_lab_and_two_routes(db_session)
    raw = _synthetic_output_csv(
        ports=(1, 3),
        start_time="2025/04/10 19:31:36",
        end_time="2025/04/10 19:33:16",
        ext_1842=(-24.6293, -25.5437),
    )
    _, files, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        files=[("output_mixed", "full_2port.csv", raw)],
        tz_offset_minutes=480,
    )
    imp = files[0]

    # 两条路径均审核有效并确认采用
    adoptions = {}
    for chain_id, port in (("chain-v", 1), ("chain-h", 3)):
        rev = upsert_emquest_route_review(
            db_session,
            lab_id=lab.id,
            request=_approved_review_request(
                import_id=imp.id,
                topology_id=topo.id,
                chain_id=chain_id,
                file_port=port,
                frequency_mhz=1842.5,
            ),
        )
        assert rev.status == "approved"
        rec, created = confirm_emquest_adoption(
            db_session,
            lab.id,
            ConfirmEmquestAdoptionRequest(
                review_id=rev.id,
                review_version=rev.version,
                route_digest=rev.route_digest,
                expected_current_adoption_id=None,
                idempotency_key=uuid4(),
                confirmed=True,
                adoption_valid_until=datetime.now(timezone.utc) + timedelta(days=30),
            ),
        )
        assert created is True
        adoptions[chain_id] = rec

    # 执行创建并冻结：应选中两路 emquest_output_import，携带原件摘要与审阅版本
    test_case = TestCase(
        id=uuid4(),
        name="P1-107 冻结验证用例",
        test_type="MIMO_OTA",
        lab_profile_id=lab.id,
        configuration={
            "switch_mode_id": "mimo_ota",
            "frequency_hz": 1842.5e6,
            "bandwidth_mhz": 20.0,
            "subcarrier_spacing_khz": 15,
            "component_carriers": [
                {
                    "cc_index": 0,
                    "frequency_hz": 1842.5e6,
                    "bandwidth_mhz": 20.0,
                    "subcarrier_spacing_khz": 15,
                    "band": "N3",
                }
            ],
        },
        created_by="p1-107-test",
    )
    db_session.add(test_case)
    db_session.flush()

    execution = TestExecution(
        id=uuid4(),
        test_case_id=test_case.id,
        status="pending",
        config={},
    )
    db_session.add(execution)
    db_session.flush()

    frozen = freeze_execution_route_compensation(db_session, execution, test_case)
    assert len(frozen["route_entries"]) == 2
    by_chain = {r["chain_id"]: r for r in frozen["route_entries"]}
    assert by_chain["chain-v"]["source_kind"] == "emquest_output_import"
    assert by_chain["chain-v"]["value_db"] == pytest.approx(24.6293)
    assert by_chain["chain-h"]["value_db"] == pytest.approx(25.5437)

    # 校验冻结快照里保存了同一原件摘要与版本
    snap_v = next(s["snapshot"] for s in frozen["source_records"] if s["source_id"] == str(adoptions["chain-v"].id))
    assert snap_v["import_sha256"] == imp.sha256
    assert snap_v["review_version"] == 1

    # 校验应用快照与追溯投影
    app_snapshot = build_frozen_path_loss_application(frozen, gate_mode="mock_not_applicable", applied=True)
    assert "EMQuest" in path_loss_application_message(app_snapshot)
    trace = build_calibration_traceability(app_snapshot)
    assert all(r["application_state"] == "applied" for r in trace["routes"])

    # 校验实际补偿端：只施加一次，符号正确，probe_gain_dbi=0.0 不重复叠加探头增益
    from app.services.channel_engine_client import ChannelEngineClient
    ce_client = ChannelEngineClient(db_session)
    entries = ce_client._query_calibration_entries(
        chamber_id=chamber.id,
        frequency_hz=1842.5e6,
        chamber=chamber,
        operating_mode="mimo_ota",
        path_loss_calibration=None,
        route_compensation=frozen,
    )
    assert len(entries) == 2
    by_port = {e["port_id"]: e for e in entries}
    assert by_port[1]["cable_loss_db"] == pytest.approx(24.6293)
    assert by_port[1]["probe_gain_dbi"] == 0.0
    assert by_port[2]["cable_loss_db"] == pytest.approx(25.5437)
    assert by_port[2]["probe_gain_dbi"] == 0.0

    # 校验报告审计包如实取回导入原件摘要与审阅版本，不伪造仪器交互索引
    from app.models.report import TestReport
    from app.services.calibration.report_audit import build_report_calibration_audit
    execution.measurements = {"phases": {"measure": {"path_loss_application": app_snapshot}}}
    report = TestReport(
        id=uuid4(),
        title="P1-107 审计验证报告",
        report_type="mimo_ota",
        test_execution_ids=[str(execution.id)],
        content_data={"summary": {"validation_pass": None}},
        generated_by="p1-107-test",
    )
    db_session.add(report)
    db_session.flush()
    audit = build_report_calibration_audit(db_session, report)
    assert len(audit.sources) == 2
    assert all(s.availability == "available" for s in audit.sources)
    assert all(s.retrieved_sha256 == imp.sha256 for s in audit.sources)
    assert all(s.checked_exchange_indices == [] for s in audit.sources)
    assert audit.current_revocation.status == "not_detected"

    # 在导入之后对 chain-v 登记换件（生效时间晚于 2025-04-10 原始测量时间）
    impact = preview_impact(db_session, lab.id, topo.id, topo.revision, "edge:chain-v")
    rep = CalibrationReplacement(
        id=uuid4(),
        lab_id=lab.id,
        chamber_id=chamber.id,
        topology_id=topo.id,
        request={
            "part": "edge:chain-v",
            "previous_part": "old-cable-v",
            "new_part": "new-cable-v",
            "effective_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        },
        impact=impact,
    )
    db_session.add(rep)
    db_session.commit()

    # 1. 新选源中 chain-v 因换件被阻断，未受影响的 chain-h 仍可沿用
    resolved_after = resolve_effective_route_compensation(db_session, lab.id, "mimo_ota", 1842.5, lock_sources=False)
    after_by_chain = {r["chain_id"]: r for r in resolved_after["route_entries"]}
    assert after_by_chain["chain-v"]["source_kind"] == "unavailable"
    assert after_by_chain["chain-v"]["reason"] == "component_replaced"
    assert after_by_chain["chain-h"]["source_kind"] == "emquest_output_import"

    # 2. 旧执行读取已冻结记录仍完整保留原版本与原件摘要；但执行前复核会拦截换件冲突
    saved_frozen = read_execution_route_compensation(execution)
    assert saved_frozen["digest"] == frozen["digest"]
    assert frozen_route_identity_error(db_session, saved_frozen) is not None

    # 3. 测量后换线再导入旧文件：即使导入和核对在换件之后，仍被阻断不得采用
    old_rev_1880 = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=imp.id,
            topology_id=topo.id,
            chain_id="chain-v",
            file_port=1,
            frequency_mhz=1880.0,
        ),
    )
    assert old_rev_1880.status == "pending_review"
    assert old_rev_1880.replacement_blockers

    # 4. 撤销未换件路径 chain-h 的采用后，新选源不再选用，且报告审计包可检出撤销记录
    rev_rec, created_rev = revoke_emquest_adoption(
        db_session,
        lab.id,
        adoptions["chain-h"].id,
        RevokeEmquestAdoptionRequest(confirmed=True, reason="现场安排重新测量"),
    )
    assert created_rev is True
    assert rev_rec.adoption_id == adoptions["chain-h"].id
    resolved_revoked = resolve_effective_route_compensation(db_session, lab.id, "mimo_ota", 1842.5, lock_sources=False)
    revoked_by_chain = {r["chain_id"]: r for r in resolved_revoked["route_entries"]}
    assert revoked_by_chain["chain-h"]["source_kind"] == "unavailable"
    assert revoked_by_chain["chain-h"]["reason"] == "emquest_adoption_revoked"
    audit_after_revoke = build_report_calibration_audit(db_session, report)
    assert audit_after_revoke.current_revocation.status == "revoked"
    assert len(audit_after_revoke.current_revocation.items) == 1


def test_db_flag_tampering_cannot_bypass_review(db_session):
    """直接改数据库标志位与净损耗数值不得绕过现场审核完成采用。"""
    from app.models.emquest_calibration import EmquestRouteReview

    _, lab, topo = _seed_lab_and_two_routes(db_session)
    raw = _synthetic_output_csv(ports=(1, 3), ext_1842=(-24.6293, -25.5437))
    _, files, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        files=[("output_v", "tamper_test.csv", raw)],
        tz_offset_minutes=480,
    )
    # 故意保存一条缺少参考面对齐与查重依据的待核对记录
    pending = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=UpsertEmquestRouteReviewRequest(
            import_id=files[0].id,
            topology_id=topo.id,
            operating_mode="mimo_ota",
            chain_id="chain-v",
            file_port=1,
            frequency_mhz=1842.5,
            desired_status="pending_review",
        ),
    )
    assert pending.status == "pending_review"

    # 模拟直接篡改数据库记录的 status、reviewed_at、net_loss_db 和 missing_items
    row = db_session.get(EmquestRouteReview, pending.id)
    row.status = "approved"
    row.reviewed_at = datetime.now(timezone.utc)
    row.net_loss_db = 24.6293
    row.review_payload = {**row.review_payload, "missing_items": []}
    db_session.commit()

    preview = preview_emquest_adoption(db_session, lab.id, pending.id)
    assert preview.eligible_for_adoption is False
    assert preview.blockers

    with pytest.raises(ValueError):
        confirm_emquest_adoption(
            db_session,
            lab.id,
            ConfirmEmquestAdoptionRequest(
                review_id=pending.id,
                review_version=row.version,
                route_digest=pending.route_digest,
                expected_current_adoption_id=None,
                idempotency_key=uuid4(),
                confirmed=True,
                adoption_valid_until=datetime.now(timezone.utc) + timedelta(days=30),
            ),
        )


def test_high_precision_frequencies_do_not_collide_or_match_rounded_freq(db_session):
    """精细频点 1842.501 与 1842.504 互不覆盖，且不会误匹配不存在的 1842.5 MHz。"""
    csv_raw = (
        '"File Name:        fine.raw\n'
        "Test Method:      RF Channel Emulator Output Calibration Measurement\n"
        "Test Start Time:  2025/04/10 19:31:36\n"
        'Test End Time:    2025/04/10 19:33:16"\n'
        "DataType,,,\n"
        "External Gain,Output Port,1,\n"
        ",Frequency  (MHz),Gain  (dB),\n"
        ",1842.501,-20.0,\n"
        ",1842.504,-30.0,\n"
    ).encode("utf-8")
    parsed = parse_emquest_output_csv("fine.csv", csv_raw, tz_offset_minutes=480)
    vals = parsed["external_gain"]["values"]["1"]
    assert vals["1842.501"] == pytest.approx(-20.0)
    assert vals["1842.504"] == pytest.approx(-30.0)
    assert "1842.5" not in vals

    _, lab, topo = _seed_lab_and_two_routes(db_session)
    _, files, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        files=[("output_v", "fine.csv", csv_raw)],
        tz_offset_minutes=480,
    )
    rev1 = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=files[0].id,
            topology_id=topo.id,
            chain_id="chain-v",
            file_port=1,
            frequency_mhz=1842.501,
        ),
    )
    assert rev1.external_gain_db == pytest.approx(-20.0)
    assert rev1.net_loss_db == pytest.approx(20.0)

    with pytest.raises(ValueError, match="缺少 1842.5 MHz"):
        upsert_emquest_route_review(
            db_session,
            lab_id=lab.id,
            request=_approved_review_request(
                import_id=files[0].id,
                topology_id=topo.id,
                chain_id="chain-v",
                file_port=1,
                frequency_mhz=1842.5,
            ),
        )


def test_measured_at_override_cannot_bypass_replacement_and_audit_verifies_raw_bytes(db_session):
    """人工覆盖测量时间无法绕过换件阻断；采用快照保留完整审核原文；审计包按实际 raw 字节校验摘要。"""
    from app.models.emquest_calibration import EmquestOutputImport
    from app.models.report import TestReport
    from app.services.calibration.report_audit import build_report_calibration_audit

    chamber, lab, topo = _seed_lab_and_two_routes(db_session)
    raw = _synthetic_output_csv(ports=(1, 3), ext_1842=(-24.6293, -25.5437))
    _, files, _ = import_emquest_files(
        db_session,
        lab_id=lab.id,
        topology_id=topo.id,
        operating_mode="mimo_ota",
        files=[("output_mixed", "raw_check.csv", raw)],
        tz_offset_minutes=480,
    )
    imp_summary = files[0]

    # 先采用 chain-v v1 并验证不可变快照中保留完整审核原文
    rev_v1 = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=imp_summary.id,
            topology_id=topo.id,
            chain_id="chain-v",
            file_port=1,
            frequency_mhz=1842.5,
        ),
    )
    adopted_v1, _ = confirm_emquest_adoption(
        db_session,
        lab.id,
        ConfirmEmquestAdoptionRequest(
            review_id=rev_v1.id,
            review_version=rev_v1.version,
            route_digest=rev_v1.route_digest,
            expected_current_adoption_id=None,
            idempotency_key=uuid4(),
            confirmed=True,
            adoption_valid_until=datetime.now(timezone.utc) + timedelta(days=30),
        ),
    )
    snap_payload = adopted_v1.adoption_evidence_snapshot["review_payload_snapshot"]
    assert snap_payload["link_endpoints_note"] == "已核对 F64 输出口至参考偶极子输出接头实物接线"
    assert snap_payload["pa_state_note"] == "功放开启，增益档位与 2025-04-10 校准一致"

    # 登记 chain-h 换件（晚于原件 2025-04-10 时间），尝试传一个未来的 measured_at 绕过换件
    impact = preview_impact(db_session, lab.id, topo.id, topo.revision, "edge:chain-h")
    db_session.add(
        CalibrationReplacement(
            id=uuid4(),
            lab_id=lab.id,
            chamber_id=chamber.id,
            topology_id=topo.id,
            request={
                "part": "edge:chain-h",
                "previous_part": "old-h",
                "new_part": "new-h",
                "effective_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
            },
            impact=impact,
        )
    )
    db_session.commit()

    bypass_attempt = upsert_emquest_route_review(
        db_session,
        lab_id=lab.id,
        request=_approved_review_request(
            import_id=imp_summary.id,
            topology_id=topo.id,
            chain_id="chain-h",
            file_port=3,
            frequency_mhz=1842.5,
            measured_at=datetime.now(timezone.utc),
            desired_status="approved",
        ),
    )
    assert bypass_attempt.status == "pending_review"
    assert bypass_attempt.review_payload["measured_at_basis"] != "CSV 文件头原始测量时间"
    assert any("24 小时" in msg for msg in bypass_attempt.missing_items)
    assert bypass_attempt.replacement_blockers

    # 模拟 raw 字节损坏但 sha256 列未变，审计包必须标 unavailable
    test_case = TestCase(
        id=uuid4(),
        name="raw 篡改验证",
        test_type="MIMO_OTA",
        lab_profile_id=lab.id,
        configuration={
            "switch_mode_id": "mimo_ota",
            "frequency_hz": 1842.5e6,
            "bandwidth_mhz": 20.0,
            "subcarrier_spacing_khz": 15,
            "component_carriers": [
                {"cc_index": 0, "frequency_hz": 1842.5e6, "bandwidth_mhz": 20.0, "subcarrier_spacing_khz": 15, "band": "N3"}
            ],
        },
        created_by="p1-107-test",
    )
    db_session.add(test_case)
    db_session.flush()
    execution = TestExecution(id=uuid4(), test_case_id=test_case.id, status="pending", config={})
    db_session.add(execution)
    db_session.flush()
    frozen = freeze_execution_route_compensation(db_session, execution, test_case)
    # 仅 chain-v 有效采用（chain-h 换件），构造含 chain-v 快照的报告
    app_snapshot = build_frozen_path_loss_application(frozen, gate_mode="mock_not_applicable", applied=False)
    execution.measurements = {"phases": {"measure": {"path_loss_application": app_snapshot}}}
    report = TestReport(
        id=uuid4(),
        title="raw 损坏审计测试",
        report_type="mimo_ota",
        test_execution_ids=[str(execution.id)],
        content_data={"summary": {"validation_pass": None}},
        generated_by="p1-107-test",
    )
    db_session.add(report)
    db_session.flush()

    imp_row = db_session.get(EmquestOutputImport, imp_summary.id)
    imp_row.raw = b"corrupted-bytes"
    db_session.commit()

    audit = build_report_calibration_audit(db_session, report)
    src_v = next(s for s in audit.sources if s.chain_id == "chain-v")
    assert src_v.availability == "unavailable"
    assert src_v.retrieved_sha256 is None
