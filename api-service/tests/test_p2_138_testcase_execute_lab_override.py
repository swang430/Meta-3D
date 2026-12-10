"""P2-138: 常规测试用例执行支持临时指定实验室（不回写原用例，不跨实验室沿用校准证书）。"""
from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.chamber import ChamberType, create_chamber_from_preset
from app.models.instrument import InstrumentCategory, InstrumentConnection
from app.models.lab_profile import LabProfile
from app.models.test_plan import TestCase, TestExecution
from app.services import test_case_runner as tcr
from app.services.test_execution.executor_base import (
    StepExecutionResult,
    StepExecutionStatus,
)
from tests.base_station_mock_factory import registered_mock_base_station

engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(autouse=True)
def _db_schema(monkeypatch):
    Base.metadata.create_all(bind=engine)
    from app.hal import MockChannelEmulator, MockPositioner
    from app.services.instrument_hal_service import get_hal_service

    hal = get_hal_service()
    saved_bs = hal.drivers.get("baseStation")
    saved_pos = hal.drivers.get("positioner")
    saved_ce = hal.drivers.get("channelEmulator")
    hal.drivers["baseStation"] = registered_mock_base_station(
        "mock-bs", {"model": "UXM 5G E7515B"}
    )
    hal.drivers["positioner"] = MockPositioner("mock-positioner", {})
    hal.drivers["channelEmulator"] = MockChannelEmulator("mock-ce", {})
    prev = app.dependency_overrides.get(get_db)

    def _override():
        s = TestingSessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override
    monkeypatch.setattr(tcr, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(
        "app.services.execution_failure_alerts.SessionLocal",
        TestingSessionLocal,
    )
    yield
    for key, saved in (
        ("baseStation", saved_bs),
        ("positioner", saved_pos),
        ("channelEmulator", saved_ce),
    ):
        if saved is None:
            hal.drivers.pop(key, None)
        else:
            hal.drivers[key] = saved
    if prev is None:
        app.dependency_overrides.pop(get_db, None)
    else:
        app.dependency_overrides[get_db] = prev
    tcr._RUNNING_TASKS.clear()
    Base.metadata.drop_all(bind=engine)


def _ensure_categories(db) -> dict[str, InstrumentCategory]:
    cats = {}
    for key, label in (
        ("baseStation", "基站仿真器"),
        ("positioner", "转台"),
        ("channelEmulator", "信道仿真器"),
    ):
        cat = db.query(InstrumentCategory).filter_by(category_key=key).first()
        if cat is None:
            cat = InstrumentCategory(
                category_key=key,
                category_name=label,
                driver_mode="mock",
                is_active=True,
            )
            db.add(cat)
            db.flush()
            if key == "baseStation":
                db.add(
                    InstrumentConnection(
                        category_id=cat.id,
                        endpoint=None,
                        connection_params=None,
                        created_by="pytest",
                    )
                )
                db.flush()
        cats[key] = cat
    return cats


def _seed_lab(
    db,
    name: str,
    *,
    is_active: bool = True,
    cert_id: uuid.UUID | None = None,
) -> uuid.UUID:
    cats = _ensure_categories(db)
    chamber = create_chamber_from_preset(ChamberType.TYPE_C.value, name=f"{name}-chamber")
    db.add(chamber)
    db.flush()
    lab = LabProfile(
        id=uuid.uuid4(),
        name=name,
        is_active=is_active,
        chamber_config_id=chamber.id,
        active_calibration_certificate_id=cert_id,
        instrument_bindings=[
            {
                "category_id": str(cats[role].id),
                "instrument_model_id": None,
                "connection_endpoint": None,
                "driver_mode": "mock",
                "role": role,
            }
            for role in ("baseStation", "positioner", "channelEmulator")
        ],
    )
    db.add(lab)
    db.commit()
    return lab.id


def _seed_case(
    db,
    name: str,
    *,
    lab_profile_id: uuid.UUID | None,
    calibration_certificate_id: uuid.UUID | None = None,
) -> uuid.UUID:
    tc = TestCase(
        id=uuid.uuid4(),
        name=name,
        test_type="MIMO_OTA",
        configuration={},
        is_template=True,
        created_by="pytest",
        lab_profile_id=lab_profile_id,
        calibration_certificate_id=calibration_certificate_id,
    )
    db.add(tc)
    db.commit()
    return tc.id


def _ok_dispatch():
    async def _fake_dispatch(step_type, ctx):
        return StepExecutionResult(
            step_type=step_type,
            status=StepExecutionStatus.COMPLETED,
            message="ok",
        )

    return patch.object(tcr, "dispatch_step", side_effect=_fake_dispatch)


def test_execute_default_without_body_keeps_source_lab():
    db = TestingSessionLocal()
    cert_a = uuid.uuid4()
    lab_a_id = _seed_lab(db, "Lab-A", cert_id=cert_a)
    _seed_lab(db, "Lab-B", cert_id=uuid.uuid4())
    tc_id = _seed_case(
        db,
        "Default Lab Case",
        lab_profile_id=lab_a_id,
        calibration_certificate_id=cert_a,
    )
    db.close()

    client = TestClient(app)
    with _ok_dispatch():
        resp = client.post(f"/api/v1/test-plans/cases/{tc_id}/execute")
    assert resp.status_code == 202, resp.text
    data = resp.json()
    assert data["effective_lab_profile_id"] == str(lab_a_id)
    assert data["lab_profile_overridden"] is False

    db = TestingSessionLocal()
    snap = db.get(TestCase, uuid.UUID(data["snapshot_test_case_id"]))
    assert snap is not None
    assert snap.lab_profile_id == lab_a_id
    assert snap.calibration_certificate_id == cert_a
    db.close()


def test_execute_with_lab_override_does_not_mutate_source_or_leak_cert():
    db = TestingSessionLocal()
    cert_a = uuid.uuid4()
    cert_b = uuid.uuid4()
    lab_a_id = _seed_lab(db, "Lab-A", cert_id=cert_a)
    lab_b_id = _seed_lab(db, "Lab-B", cert_id=cert_b)
    tc_id = _seed_case(
        db,
        "Override Lab Case",
        lab_profile_id=lab_a_id,
        calibration_certificate_id=cert_a,
    )
    db.close()

    client = TestClient(app)
    with _ok_dispatch():
        resp = client.post(
            f"/api/v1/test-plans/cases/{tc_id}/execute",
            json={"lab_profile_id": str(lab_b_id)},
        )
    assert resp.status_code == 202, resp.text
    data = resp.json()
    assert data["effective_lab_profile_id"] == str(lab_b_id)
    assert data["lab_profile_overridden"] is True

    db = TestingSessionLocal()
    refreshed_source = db.get(TestCase, tc_id)
    assert refreshed_source is not None
    assert refreshed_source.lab_profile_id == lab_a_id
    assert refreshed_source.calibration_certificate_id == cert_a

    snap = db.get(TestCase, uuid.UUID(data["snapshot_test_case_id"]))
    assert snap is not None
    assert snap.lab_profile_id == lab_b_id
    # 临时切换实验室必须使用目标实验室证书，不能沿用原实验室证书
    assert snap.calibration_certificate_id == cert_b

    execution = db.get(TestExecution, uuid.UUID(data["execution_id"]))
    assert execution is not None
    assert execution.config["source_lab_profile_id"] == str(lab_a_id)
    assert execution.config["effective_lab_profile_id"] == str(lab_b_id)
    assert execution.config["lab_profile_overridden"] is True
    db.close()


def test_execute_rejects_inactive_or_missing_override_lab():
    db = TestingSessionLocal()
    lab_a_id = _seed_lab(db, "Lab-Active")
    lab_inactive_id = _seed_lab(db, "Lab-Inactive", is_active=False)
    tc_id = _seed_case(db, "Reject Bad Lab Case", lab_profile_id=lab_a_id)
    db.close()

    client = TestClient(app)
    with _ok_dispatch():
        r_inactive = client.post(
            f"/api/v1/test-plans/cases/{tc_id}/execute",
            json={"lab_profile_id": str(lab_inactive_id)},
        )
        assert r_inactive.status_code == 422

        r_missing = client.post(
            f"/api/v1/test-plans/cases/{tc_id}/execute",
            json={"lab_profile_id": str(uuid.uuid4())},
        )
        assert r_missing.status_code == 422

    db = TestingSessionLocal()
    assert db.query(TestExecution).count() == 0
    refreshed_source = db.get(TestCase, tc_id)
    assert refreshed_source is not None
    assert refreshed_source.lab_profile_id == lab_a_id
    db.close()


def test_unbound_case_with_multiple_labs_succeeds_when_override_specified():
    db = TestingSessionLocal()
    _seed_lab(db, "Lab-A")
    lab_b_id = _seed_lab(db, "Lab-B")
    tc_id = _seed_case(db, "Unbound Case", lab_profile_id=None)
    db.close()

    client = TestClient(app)
    with _ok_dispatch():
        # 两个活动实验室且用例未绑定：不指定会 422
        r_ambiguous = client.post(f"/api/v1/test-plans/cases/{tc_id}/execute")
        assert r_ambiguous.status_code == 422

        # 临时指定 Lab-B 后成功启动
        r_ok = client.post(
            f"/api/v1/test-plans/cases/{tc_id}/execute",
            json={"lab_profile_id": str(lab_b_id)},
        )
    assert r_ok.status_code == 202, r_ok.text
    data = r_ok.json()
    assert data["effective_lab_profile_id"] == str(lab_b_id)
    assert data["lab_profile_overridden"] is True
