"""P2-140: 显式开关触发的 Meta-3D 离线验证演示配置包（demo_lab seeder）测试。"""
from __future__ import annotations

import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.hal import MockChannelEmulator
from app.models.chamber import ChamberConfiguration, ChamberType
from app.models.dut_profile import DUTProfile
from app.models.instrument import InstrumentCategory
from app.models.lab_profile import LabProfile
from app.models.sim_profile import SIMProfile
from app.models.switch_topology import SwitchTopology
from app.models.switch_topology_revision import SwitchTopologyRevision
from app.services.base_station_binding import resolve_base_station_binding
from app.services.bootstrap import (
    ALL_SEEDERS,
    DEMO_LAB_ENV_VAR,
    OPTIONAL_SEEDERS,
    demo_lab_seed_enabled,
    run_all,
    run_bootstrap_on_startup,
)
from app.services.bootstrap.demo_lab import (
    DEMO_CONDUCTED_LAB_NAME,
    DEMO_DUT_NAME,
    DEMO_OTA_LAB_NAME,
    DEMO_OTA_TOPOLOGY_NAME,
    DEMO_SIM_NAME,
    demo_lab_seeder,
)
from app.services.channel_emulator_binding import resolve_channel_emulator_binding
from app.services.road_test.asset_profiles import list_active_dut_and_sim_options
from tests.base_station_mock_factory import registered_mock_base_station


@pytest.fixture()
def session_factory(monkeypatch):
    """每个测试用例独立的内存 SQLite 会话工厂，避免并行测试共享状态。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.delenv(DEMO_LAB_ENV_VAR, raising=False)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


class _StubHal:
    def __init__(self) -> None:
        self.drivers = {
            "baseStation": registered_mock_base_station(
                "mock-bs", {"model": "UXM 5G E7515B"}
            ),
            "channelEmulator": MockChannelEmulator("mock-ce", {}),
        }


def test_default_bootstrap_never_seeds_demo_lab(session_factory):
    assert demo_lab_seeder not in ALL_SEEDERS
    assert demo_lab_seeder in OPTIONAL_SEEDERS
    assert demo_lab_seed_enabled() is False

    ok = run_bootstrap_on_startup(session_factory)
    assert ok is True

    db = session_factory()
    try:
        assert db.query(LabProfile).count() == 0
        assert db.query(SwitchTopology).count() == 0
        assert db.query(DUTProfile).count() == 0
        assert db.query(SIMProfile).count() == 0
    finally:
        db.close()


def test_opt_in_env_var_seeds_resolvable_demo_pack_and_is_idempotent(
    session_factory, monkeypatch
):
    monkeypatch.setenv(DEMO_LAB_ENV_VAR, "true")
    assert demo_lab_seed_enabled() is True

    ok = run_bootstrap_on_startup(session_factory)
    assert ok is True

    db = session_factory()
    try:
        ota_lab = db.query(LabProfile).filter_by(name=DEMO_OTA_LAB_NAME).first()
        cond_lab = db.query(LabProfile).filter_by(name=DEMO_CONDUCTED_LAB_NAME).first()
        assert ota_lab is not None and ota_lab.is_active is True
        assert ota_lab.chamber_config_id is not None
        assert len(ota_lab.instrument_bindings or []) >= 6

        assert cond_lab is not None and cond_lab.is_active is True
        assert cond_lab.chamber_config_id is None

        # 端到端验证：两个演示实验室都能通过真实的基站与信道仿真器绑定解析契约
        hal = _StubHal()
        for lab in (ota_lab, cond_lab):
            bs_resolved = resolve_base_station_binding(db, hal, lab)
            ce_resolved = resolve_channel_emulator_binding(db, hal, lab)
            assert bs_resolved.status in {"configured", "not_applicable"}
            assert bs_resolved.execution_mode == "simulated"
            assert ce_resolved.status in {"configured", "not_applicable"}
            assert ce_resolved.execution_mode == "simulated"

        topo = db.query(SwitchTopology).filter_by(name=DEMO_OTA_TOPOLOGY_NAME).first()
        assert topo is not None
        assert topo.is_active is True
        assert topo.site_name == "Meta-3D Offline Demo"
        assert topo.chamber_id == ota_lab.chamber_config_id
        assert db.query(SwitchTopologyRevision).filter_by(topology_id=topo.id).count() == 1

        dut = db.query(DUTProfile).filter_by(name=DEMO_DUT_NAME).first()
        sim = db.query(SIMProfile).filter_by(name=DEMO_SIM_NAME).first()
        assert dut is not None and dut.is_active is True
        assert sim is not None and sim.is_active is True
        assert sim.card_kind == "test_sim"

        # 确认对外脱敏选项可见且绝不暴露 ki / opc
        opts = list_active_dut_and_sim_options(db)
        dut_opts = opts["dut_profiles"]
        sim_opts = opts["sim_profiles"]
        assert any(d["name"] == DEMO_DUT_NAME for d in dut_opts)
        matched_sim = [s for s in sim_opts if s["name"] == DEMO_SIM_NAME]
        assert len(matched_sim) == 1
        assert "ki" not in matched_sim[0]
        assert "opc" not in matched_sim[0]

        # 幂等性验证：强制重跑不应插入重复记录
        report = run_all(db, [demo_lab_seeder], force=True)
        assert len(report) == 1
        _, result, status = report[0]
        assert status == "ran"
        assert result is not None
        assert result.inserted == 0
        assert result.skipped == 5

        assert db.query(LabProfile).count() == 2
        assert db.query(SwitchTopology).count() == 1
        assert db.query(DUTProfile).count() == 1
        assert db.query(SIMProfile).count() == 1
    finally:
        db.close()


def test_demo_lab_seeder_fails_loudly_when_base_seeders_missing(session_factory):
    db = session_factory()
    try:
        report = run_all(db, [demo_lab_seeder])
        _, _, status = report[0]
        assert status.startswith("failed")
    finally:
        db.close()


def test_demo_topology_stays_inactive_when_chamber_already_has_user_active_topology(
    session_factory, monkeypatch
):
    assert run_bootstrap_on_startup(session_factory) is True

    db = session_factory()
    try:
        chamber = (
            db.query(ChamberConfiguration)
            .filter_by(chamber_type=ChamberType.TYPE_C.value)
            .order_by(ChamberConfiguration.created_at.asc())
            .first()
        )
        rf_cat = db.query(InstrumentCategory).filter_by(category_key="rfSwitch").first()
        assert chamber is not None and rf_cat is not None

        user_topo = SwitchTopology(
            name="User-Real-Chamber-Topology",
            chamber_id=chamber.id,
            switch_category_id=rf_cat.id,
            nodes=[],
            connections=[],
            operating_modes=[],
            is_active=True,
            is_default=False,
            revision=1,
            created_by="operator",
        )
        db.add(user_topo)
        db.commit()

        # 开启 demo_lab 后不应劫持已有用户活跃拓扑
        monkeypatch.setenv(DEMO_LAB_ENV_VAR, "true")
        assert run_bootstrap_on_startup(session_factory) is True

        demo_topo = db.query(SwitchTopology).filter_by(name=DEMO_OTA_TOPOLOGY_NAME).first()
        assert demo_topo is not None
        assert demo_topo.is_active is False

        refreshed_user = db.query(SwitchTopology).filter_by(
            name="User-Real-Chamber-Topology"
        ).first()
        assert refreshed_user is not None and refreshed_user.is_active is True
    finally:
        db.close()


def test_demo_lab_skips_topology_gracefully_when_template_missing(
    session_factory, monkeypatch
):
    assert run_bootstrap_on_startup(session_factory) is True
    monkeypatch.setattr("app.api.switch_topology.list_topology_templates", lambda: [])
    monkeypatch.setenv(DEMO_LAB_ENV_VAR, "true")

    assert run_bootstrap_on_startup(session_factory) is True
    db = session_factory()
    try:
        assert db.query(LabProfile).count() == 2
        assert db.query(SwitchTopology).count() == 0
        assert db.query(DUTProfile).count() == 1
        assert db.query(SIMProfile).count() == 1
    finally:
        db.close()


def test_bootstrap_cli_rejects_conflicting_only_and_with_demo_lab(monkeypatch):
    from scripts import bootstrap as bootstrap_cli

    monkeypatch.setattr(
        sys, "argv", ["bootstrap.py", "--only", "chamber_presets", "--with-demo-lab"]
    )
    assert bootstrap_cli.main() == 1


def test_existing_user_global_instrument_config_is_never_mutated(
    session_factory, monkeypatch
):
    assert run_bootstrap_on_startup(session_factory) is True

    db = session_factory()
    try:
        from app.models.instrument import InstrumentConnection

        bs_cat = db.query(InstrumentCategory).filter_by(category_key="baseStation").first()
        assert bs_cat is not None
        bs_cat.driver_mode = "auto"
        bs_conn = (
            db.query(InstrumentConnection).filter_by(category_id=bs_cat.id).first()
        )
        assert bs_conn is not None
        bs_conn.endpoint = "TCPIP0::192.168.10.50::5025::SOCKET"

        db.add(
            LabProfile(
                name="User-Existing-Lab",
                is_active=True,
                instrument_bindings=[],
                created_by="operator",
            )
        )
        db.commit()

        monkeypatch.setenv(DEMO_LAB_ENV_VAR, "true")
        assert run_bootstrap_on_startup(session_factory) is True

        db.refresh(bs_cat)
        db.refresh(bs_conn)
        assert bs_cat.driver_mode == "auto"
        assert bs_conn.endpoint == "TCPIP0::192.168.10.50::5025::SOCKET"
    finally:
        db.close()


def test_structured_controller_ip_without_labs_is_never_overwritten(
    session_factory, monkeypatch
):
    """空库无 LabProfile 但已配 controller_ip（endpoint 为空）时，绝不改写为 mock/回环。"""
    assert run_bootstrap_on_startup(session_factory) is True

    db = session_factory()
    try:
        from app.models.instrument import InstrumentConnection

        bs_cat = db.query(InstrumentCategory).filter_by(category_key="baseStation").first()
        assert bs_cat is not None
        bs_cat.driver_mode = "auto"
        bs_conn = (
            db.query(InstrumentConnection).filter_by(category_id=bs_cat.id).first()
        )
        assert bs_conn is not None
        bs_conn.endpoint = None
        bs_conn.controller_ip = "10.20.30.40"
        db.commit()

        monkeypatch.setenv(DEMO_LAB_ENV_VAR, "true")
        assert run_bootstrap_on_startup(session_factory) is True

        db.refresh(bs_cat)
        db.refresh(bs_conn)
        assert bs_cat.driver_mode == "auto"
        assert bs_conn.controller_ip == "10.20.30.40"
        assert bs_conn.endpoint is None
    finally:
        db.close()
