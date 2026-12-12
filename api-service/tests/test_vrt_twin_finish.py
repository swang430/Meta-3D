"""数字孪生计时及归档：通过生产控制入口启动，不依赖浏览器请求推进。"""
import asyncio
from datetime import datetime, timedelta
from importlib import import_module
from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api import road_test as api
from app.db.database import Base
from app.models.report import TestReport as Report
from app.models.test_plan import TestExecution as Execution
from app.schemas.road_test import ExecutionControl, ExecutionCreate
from app.services.report_service import ReportService


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'twin.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


async def control(db, key, action):
    await api.control_execution(key, ExecutionControl(action=action), db)


async def start(db, speed=1):
    record = await api.create_execution(ExecutionCreate(
        mode="digital_twin", scenario_id="highway-high-speed-001",
        config={"acceleration_factor": speed},
    ), db)
    await control(db, record.execution_id, "start")
    return record.execution_id


async def test_finishes_and_archives_without_any_client_poll(db):
    key = await start(db, 10000)
    db.close()
    await asyncio.sleep(.1)
    row = db.get(Execution, UUID(key))
    assert row.status == "completed"
    assert 0 < row.duration_sec < 66
    report = db.query(Report).one()
    assert report.status == "completed" and report.road_test_execution_id == key
    assert report.content_data["twin_playback"]["finish_reason"] == "natural"
    assert len(report.content_data["simulation_timeline"]["points"]) == 40
    detail = await api.get_execution(key, db)
    assert detail.twin_playback.playback_s == pytest.approx(66.6)
    assert detail.twin_playback.wall_time_s == row.duration_sec
    assert detail.twin_archive.status == "completed"
    assert (await api.archive_execution_report(key.replace("-", ""), db))["id"] == str(report.id)
    second = await start(db)
    await control(db, second, "complete")
    assert (await api.get_execution(second, db)).twin_playback.finish_reason == "manual"
    assert db.query(Report).count() == 2


async def test_pause_resume_rejects_previous_interval_even_for_stale_session(db, monkeypatch):
    clock = datetime(2026, 12, 1)
    service = import_module("app.services.road_test.vrt_execution_service")
    for module in (service, api):
        monkeypatch.setattr(module, "_utcnow", lambda: clock)
    key = await start(db, 2)
    with Session(db.get_bind()) as stale:
        previous = stale.get(Execution, UUID(key))
        clock += timedelta(seconds=5)
        await control(db, key, "pause")
        clock += timedelta(seconds=90)
        assert (await api.get_execution_status(key, db)).current_time_s == 10
        await control(db, key, "resume")
        assert previous.vrt_runtime_status.get("twin_interval")
        await api._advance_twin(stale, key, previous.vrt_runtime_status["twin_interval"])
    db.expire_all()
    current = db.get(Execution, UUID(key))
    assert current.status == "running" and db.query(Report).count() == 0
    interval = current.vrt_runtime_status["twin_interval"]
    clock += timedelta(seconds=28)
    await api._advance_twin(db, key, interval)
    assert (await api.get_execution_status(key, db)).current_time_s == 66
    clock += timedelta(seconds=1)
    await api._advance_twin(db, key, interval)
    assert (await api.get_execution(key, db)).twin_playback.wall_time_s == 124
    assert db.query(Report).one().status == "completed"


async def test_stop_wins_and_does_not_generate_later_events(db):
    key = await start(db, 500)
    await control(db, key, "stop")
    await asyncio.sleep(.2)
    db.expire_all()
    row = db.get(Execution, UUID(key))
    assert row.status == "stopped"
    archive = db.query(Report).one().content_data
    assert archive["twin_playback"]["finish_reason"] == "stopped"
    assert archive["simulation_timeline"]["events"][-1]["status"] == "pending"


@pytest.mark.parametrize("checkpoint", [21, None])
async def test_restart_only_stops_confirmed_dead_owner_at_saved_progress(db, monkeypatch, checkpoint):
    key = await start(db)
    row = db.get(Execution, UUID(key))
    saved = dict(row.vrt_runtime_status)
    assert saved.get("twin_owner")
    await api.recover_twin_runs(db)
    assert row.status == "running"
    row.vrt_runtime_status = {**saved, "twin_owner": None}
    db.commit()
    await api.recover_twin_runs(db)
    assert row.status == "running"
    row.started_at = datetime(2026, 1, 1)
    row.vrt_runtime_status = {**saved, "twin_checkpoint_s": checkpoint,
                              "twin_running_since": row.started_at.isoformat()}
    db.commit()
    monkeypatch.setattr(api.twin_playback, "owner_gone", lambda owner: bool(owner))
    await api.recover_twin_runs(db)
    assert row.status == "stopped"
    archive = db.query(Report).one().content_data
    assert archive["twin_playback"]["finish_reason"] == "interrupted"
    assert archive["twin_playback"]["playback_s"] == checkpoint
    timeline = archive["simulation_timeline"]
    assert [e["status"] for e in timeline["events"]].count("triggered") == (1 if checkpoint else 0)
    if checkpoint is None:
        assert timeline["points"] == []
    second = await start(db)
    await control(db, second, "pause")
    await api.recover_twin_runs(db)
    assert db.get(Execution, UUID(second)).status == "paused"


async def test_before_report_failure_visible_and_recoverable(db, monkeypatch):
    async def unavailable(*args):
        raise RuntimeError("报告内容生成失败")

    with monkeypatch.context() as patch:
        patch.setattr(api, "_generate_execution_report", unavailable)
        key = await start(db, 10000)
        await asyncio.sleep(.1)
    db.expire_all()
    detail = await api.get_execution(key, db)
    assert detail.status == "completed" and detail.twin_archive.status == "missing"
    assert "报告内容" in detail.twin_archive.error and db.query(Report).count() == 0
    receipt = await api.archive_execution_report(key, db)
    assert (await api.get_execution(key, db)).twin_archive.report_id == receipt["id"]


async def test_pdf_failure_requires_existing_report_retry_and_blocks_other_writer(db, monkeypatch):
    def failed(*args, **kwargs):
        raise OSError("报告文件写入失败")

    with monkeypatch.context() as patch:
        patch.setattr(ReportService, "generate_report", failed)
        key = await start(db, 10000)
        await asyncio.sleep(.1)
    db.expire_all()
    detail = await api.get_execution(key, db)
    assert detail.status == "completed" and detail.twin_archive.status == "failed"
    report = db.query(Report).one()
    assert detail.twin_archive.report_id == str(report.id)
    assert "写入" in detail.twin_archive.error
    report.status = "generating"
    db.commit()
    with pytest.raises(HTTPException) as exc:
        await api.archive_execution_report(key, db)
    assert exc.value.status_code == 409
    assert (await api.get_execution(key, db)).twin_archive.status == "generating"


async def test_competing_start_after_busy_check_cannot_claim_second_execution(db):
    # 两次启动都已通过最初的空闲检查；以落库时的占用为准。
    data = ExecutionCreate(mode="digital_twin", scenario_id="highway-high-speed-001")
    second = await api.create_execution(data, db)
    first = await start(db)
    assert api.vrt_execution_service.start(db, second.execution_id) is None
    await control(db, first, "stop")
    await control(db, second.execution_id, "start")
    await control(db, second.execution_id, "stop")


async def test_invalid_clock_cannot_complete_or_claim_elapsed_time(db):
    key = await start(db)
    row = db.get(Execution, UUID(key))
    runtime = dict(row.vrt_runtime_status)
    row.vrt_runtime_status = {**runtime, "twin_running_since": "not-a-time"}
    db.commit()
    await api._advance_twin(db, key, runtime["twin_interval"])
    assert row.status == "running"
    assert (await api.get_execution(key, db)).twin_playback.playback_s is None
    await control(db, key, "stop")
    assert db.query(Report).one().content_data["simulation_timeline"]["points"] == []
