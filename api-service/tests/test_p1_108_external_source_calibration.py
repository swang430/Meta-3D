"""P1-108 外部信号源半自动校准后端回归测试。

覆盖：
1. 正常全模拟流程（参考测量 → 停发确认 → 改接 → 被测通路测量，含正衰减与负净增益方向）；
2. 少一个端点（缺接头标识）拒绝；
3. 缺参考读数拒绝（不拿面板设定值顶替）；
4. 仪器占用（409）拒绝；
5. 取消并核对真实清理状态；
6. 停发无法确认（cleanup_unconfirmed，绝不提示可换线且阻断被测通路测量）；
7. 真实仪器入口在现场复测与手册核对前保持显式阻断。
"""
from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.database import Base
from app.models.chamber import ChamberConfiguration
from app.models.lab_profile import LabProfile
from app.models.switch_topology import SwitchTopology
from app.schemas.external_source_calibration import (
    CreateExternalSourceSessionRequest,
    RunExternalSourceStepRequest,
)
from app.services.calibration.external_source_calibration import (
    InstrumentBusyConflict,
    create_external_source_session,
    run_reference_measurement,
    run_route_measurement,
)


@pytest.fixture
def db_session(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'p1_108.sqlite'}",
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


def _seed_lab(db, *, missing_pin: bool = False, omit_pin_key: bool = False):
    chamber = ChamberConfiguration(
        id=uuid4(),
        name="P1-108 隔离暗室",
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
        name=f"P1-108 隔离实验室-{uuid4().hex[:6]}",
        chamber_config_id=chamber.id,
        is_active=True,
    )
    db.add(lab)
    db.flush()
    conn = {
        "id": "chain-v",
        "source": "ce-1",
        "target": "probe-v",
        "target_pin": "in",
        "modes": ["mimo_ota"],
    }
    if not omit_pin_key:
        conn["source_pin"] = "" if missing_pin else "out"
    topology = SwitchTopology(
        id=uuid4(),
        switch_category_id=uuid4(),
        name="P1-108 测试接线图",
        chamber_id=chamber.id,
        revision=1,
        is_active=True,
        is_default=True,
        nodes=[
            {"id": "ce-1", "type": "ce_port", "label": "F64 Out 1", "params": {"ce_port": "1"}},
            {"id": "probe-v", "type": "probe", "label": "探头1垂直", "params": {"probe_id": 1, "polarization": "V"}},
        ],
        connections=[conn],
        operating_modes=[
            {"id": "mimo_ota", "name": "MIMO OTA", "active_connections": ["chain-v"]},
            {"id": "calibration", "name": "校准", "active_connections": []},
        ],
    )
    db.add(topology)
    db.commit()
    return lab, topology


def _base_request(topo_id, *, use_mock: bool = True, rx_loss: float | None = 2.0, rx_src: str | None = "RX-CAL-01"):
    return CreateExternalSourceSessionRequest(
        topology_id=topo_id,
        operating_mode="mimo_ota",
        chain_id="chain-v",
        frequencies_mhz=[1842.5, 1880.0],
        requested_source_power_dbm=-15.0,
        external_source_label="R&S SMW200A (Mock)",
        receiver_label="R&S FSVA3000 (Mock)",
        injection_connector="F64-OUT-1 注入接头",
        reference_antenna_description="ETS 3126-1800",
        reference_antenna_position="静区中心 1.5m",
        receive_cable_loss_db=rx_loss,
        receive_cable_source=rx_src,
        use_mock=use_mock,
    )


def test_full_mock_workflow_positive_loss_and_negative_net_gain(db_session):
    lab, topo = _seed_lab(db_session)
    session = create_external_source_session(db_session, lab_id=lab.id, request=_base_request(topo.id))
    assert session.stage == "setup"
    assert session.cleanup_state.safe_to_rewire is False
    assert session.formal_adoption_eligible is False

    # 1. 参考测量：实测注入点功率不等于面板设定值，确认停发后允许改接
    after_ref = run_reference_measurement(
        db_session,
        lab_id=lab.id,
        session_id=session.id,
        request=RunExternalSourceStepRequest(),
    )
    assert after_ref.stage == "rewire_ready"
    assert after_ref.cleanup_state.output_stop_confirmed is True
    assert after_ref.cleanup_state.control_released is True
    assert after_ref.cleanup_state.safe_to_rewire is True
    ref_1842 = after_ref.reference_readings["1842.5"]
    assert ref_1842.injected_power_dbm != ref_1842.requested_source_power_dbm

    # 2. 被测通路测量（净衰减 +24.6 dB）
    done_loss = run_route_measurement(
        db_session,
        lab_id=lab.id,
        session_id=session.id,
        request=RunExternalSourceStepRequest(rewire_confirmed=True, simulated_path_loss_db=24.6),
    )
    assert done_loss.stage == "completed"
    assert done_loss.route_readings["1842.5"].net_loss_db == pytest.approx(24.6, abs=0.05)

    # 3. 净放大方向（-5.5 dB），绝不取绝对值
    done_gain = run_route_measurement(
        db_session,
        lab_id=lab.id,
        session_id=session.id,
        request=RunExternalSourceStepRequest(rewire_confirmed=True, simulated_path_loss_db=-5.5),
    )
    assert done_gain.route_readings["1842.5"].net_loss_db == pytest.approx(-5.5, abs=0.05)

    # 4. 重做参考测量（无论成功还是取消）必须清空依赖旧参考值的下游通路结果
    redo_cancel = run_reference_measurement(
        db_session,
        lab_id=lab.id,
        session_id=session.id,
        request=RunExternalSourceStepRequest(simulated_fault="cancel"),
    )
    assert redo_cancel.reference_readings == {}
    assert redo_cancel.route_readings == {}


def test_missing_endpoint_and_real_mode_rejected(db_session):
    lab_bad, topo_bad = _seed_lab(db_session, missing_pin=True)
    with pytest.raises(ValueError, match="缺少起点或终点接头标识"):
        create_external_source_session(db_session, lab_id=lab_bad.id, request=_base_request(topo_bad.id))

    # 缺少 source_pin 键本身（而非空串）同样拒绝，不被默认 out 兜底绕过
    lab_omit, topo_omit = _seed_lab(db_session, omit_pin_key=True)
    with pytest.raises(ValueError, match="缺少起点或终点接头标识"):
        create_external_source_session(db_session, lab_id=lab_omit.id, request=_base_request(topo_omit.id))

    lab_ok, topo_ok = _seed_lab(db_session, missing_pin=False)
    with pytest.raises(ValueError, match="真机半自动采集尚未开放"):
        create_external_source_session(
            db_session, lab_id=lab_ok.id, request=_base_request(topo_ok.id, use_mock=False)
        )


def test_missing_reference_busy_cancel_and_stop_unconfirmed(db_session):
    lab, topo = _seed_lab(db_session)
    session = create_external_source_session(db_session, lab_id=lab.id, request=_base_request(topo.id))

    # 1. 未做参考测量直接测被测通路 → 明确报缺少目标频点注入点参考读数
    with pytest.raises(ValueError, match="缺少目标频点"):
        run_route_measurement(
            db_session,
            lab_id=lab.id,
            session_id=session.id,
            request=RunExternalSourceStepRequest(rewire_confirmed=True),
        )

    # 2. 仪器被占用 → 409 对应异常
    with pytest.raises(InstrumentBusyConflict, match="占用"):
        run_reference_measurement(
            db_session,
            lab_id=lab.id,
            session_id=session.id,
            request=RunExternalSourceStepRequest(simulated_fault="busy"),
        )

    # 3. 中途取消 → 核对真实清理状态（已停发、已归还控制权，但不可改接）
    cancelled = run_reference_measurement(
        db_session,
        lab_id=lab.id,
        session_id=session.id,
        request=RunExternalSourceStepRequest(simulated_fault="cancel"),
    )
    assert cancelled.stage == "cancelled"
    assert cancelled.cleanup_state.output_stop_confirmed is True
    assert cancelled.cleanup_state.control_released is True
    assert cancelled.cleanup_state.safe_to_rewire is False

    # 4. 停发无法确认 → cleanup_unconfirmed，绝不允许改接或测被测通路
    unconfirmed = run_reference_measurement(
        db_session,
        lab_id=lab.id,
        session_id=session.id,
        request=RunExternalSourceStepRequest(simulated_fault="stop_unconfirmed"),
    )
    assert unconfirmed.stage == "cleanup_unconfirmed"
    assert unconfirmed.cleanup_state.output_stop_confirmed is False
    assert unconfirmed.cleanup_state.control_released is False
    assert unconfirmed.cleanup_state.safe_to_rewire is False

    with pytest.raises(ValueError, match="尚未确认外部信号源停发"):
        run_route_measurement(
            db_session,
            lab_id=lab.id,
            session_id=session.id,
            request=RunExternalSourceStepRequest(rewire_confirmed=True),
        )


def test_training_waveform_uses_exact_route_and_frequency(db_session):
    from app.services.mimo_ota.route_calibration_freeze import resolve_effective_route_compensation
    from app.hal.base_station_compatibility import canonical_payload_digest
    from app.services.mimo_ota.training_calibration import select_training_calibration, waveform_entries

    db = db_session
    lab, topology = _seed_lab(db)
    chamber = db.get(ChamberConfiguration, lab.chamber_config_id)
    chamber.num_polarizations = 1
    db.commit()
    request = _base_request(topology.id)
    created = create_external_source_session(db, lab_id=lab.id, request=request)
    run_reference_measurement(db, lab_id=lab.id, session_id=created.id, request=RunExternalSourceStepRequest())
    measured = run_route_measurement(db, lab_id=lab.id, session_id=created.id, request=RunExternalSourceStepRequest(
        rewire_confirmed=True))
    frozen = resolve_effective_route_compensation(db, lab.id, 'mimo_ota', request.frequencies_mhz[0])
    frozen['digest'] = canonical_payload_digest(frozen)
    assert all(e['source_kind'] == 'unavailable' for e in frozen['route_entries'])
    selection = select_training_calibration(db, frozen)
    entry, = selection['entries']
    reading, *_ = measured.route_readings.values()
    assert (entry['source_id'], entry['port_id'], entry['cable_loss_db']) == (
        str(created.id), 1, reading.net_loss_db)
    assert selection['formal_eligible'] is False
    assert select_training_calibration(db, {**frozen, 'frequency_mhz': 1234}) is None
    saved = {**selection, 'digest': canonical_payload_digest(selection)}
    current = [dict(port_id=1, cable_phase_deg=12.0)]
    old = {key: value for key, value in selection.items() if key != 'reference_antenna_position'}
    with pytest.raises(ValueError, match="参考位置"):
        waveform_entries(db, {**old, 'digest': canonical_payload_digest(old)}, frozen, current)
    applied, = waveform_entries(db, saved, frozen, current)
    assert applied == dict(port_id=1, chain_id=entry['chain_id'], source_id=str(created.id),
                           cable_loss_db=reading.net_loss_db, cable_phase_deg=12.0, probe_gain_dbi=0.0)
    with pytest.raises(ValueError, match="端口"):
        waveform_entries(db, saved, frozen, [])
    chamber.num_polarizations = 2
    db.commit()
    with pytest.raises(ValueError, match="端口"):
        waveform_entries(db, saved, frozen, current)
    assert select_training_calibration(db, frozen) is None
