"""P2-142: 离线演示实验室模拟驱动硬门禁测试（遇到真实驱动或 real 绑定立即阻断）。"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.hal import MockChannelEmulator
from app.models.instrument import InstrumentCategory, InstrumentConnection
from app.models.lab_profile import LabProfile
from app.services.base_station_binding import resolve_base_station_binding
from app.services.bootstrap import DEMO_LAB_ENV_VAR, run_bootstrap_on_startup
from app.services.bootstrap.demo_lab import DEMO_OTA_LAB_NAME
from app.services.channel_emulator_binding import resolve_channel_emulator_binding
from tests.base_station_mock_factory import registered_mock_base_station


@pytest.fixture()
def session_factory(monkeypatch):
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


class _FakeRealDriver:
    """非模拟驱动替身：is_mock_driver 返回 False。"""

    adapter_id = "uxm"


class _StubHal:
    def __init__(self, *, bs_driver, ce_driver):
        self.drivers = {
            "baseStation": bs_driver,
            "channelEmulator": ce_driver,
        }


def test_demo_lab_blocks_real_driver_mode_even_when_inherited_from_site_db(
    session_factory, monkeypatch
):
    """现场库已配真实仪器地址与 real 模式时，演示实验室在绑定解析入口必须立即阻断。"""
    assert run_bootstrap_on_startup(session_factory) is True

    db = session_factory()
    try:
        bs_cat = db.query(InstrumentCategory).filter_by(category_key="baseStation").first()
        ce_cat = db.query(InstrumentCategory).filter_by(category_key="channelEmulator").first()
        assert bs_cat is not None and ce_cat is not None
        bs_cat.driver_mode = "real"
        ce_cat.driver_mode = "real"
        bs_conn = db.query(InstrumentConnection).filter_by(category_id=bs_cat.id).first()
        ce_conn = db.query(InstrumentConnection).filter_by(category_id=ce_cat.id).first()
        bs_conn.endpoint = "TCPIP0::192.168.10.50::5025::SOCKET"
        ce_conn.endpoint = "TCPIP0::192.168.10.60::3334::SOCKET"
        db.add(
            LabProfile(
                name="Site-Real-Lab",
                is_active=True,
                instrument_bindings=[],
                created_by="operator",
            )
        )
        db.commit()

        monkeypatch.setenv(DEMO_LAB_ENV_VAR, "true")
        assert run_bootstrap_on_startup(session_factory) is True

        demo_lab = db.query(LabProfile).filter_by(name=DEMO_OTA_LAB_NAME).first()
        assert demo_lab is not None

        # 1) 绑定模式为 real 时，即使 HAL 装的是模拟驱动也必须拒绝
        mock_hal = _StubHal(
            bs_driver=registered_mock_base_station("mock-bs", {"model": "UXM 5G E7515B"}),
            ce_driver=MockChannelEmulator("mock-ce", {}),
        )
        with pytest.raises(ValueError, match="离线演示实验室仅允许在模拟驱动下运行"):
            resolve_base_station_binding(db, mock_hal, demo_lab)
        with pytest.raises(ValueError, match="离线演示实验室仅允许在模拟驱动下运行"):
            resolve_channel_emulator_binding(db, mock_hal, demo_lab)

        # 2) 即使品类/绑定为 auto，只要实际加载的驱动不是模拟驱动也必须拒绝
        bs_cat.driver_mode = "auto"
        ce_cat.driver_mode = "auto"
        for b in demo_lab.instrument_bindings:
            b["driver_mode"] = "auto"
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(demo_lab, "instrument_bindings")
        db.commit()

        real_hal = _StubHal(bs_driver=_FakeRealDriver(), ce_driver=_FakeRealDriver())
        with pytest.raises(ValueError, match="离线演示实验室仅允许在模拟驱动下运行"):
            resolve_base_station_binding(db, real_hal, demo_lab)
        with pytest.raises(ValueError, match="离线演示实验室仅允许在模拟驱动下运行"):
            resolve_channel_emulator_binding(db, real_hal, demo_lab)
    finally:
        db.close()
