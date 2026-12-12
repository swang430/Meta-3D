"""数字孪生计时及归档：通过生产控制入口启动，不依赖浏览器请求推进。"""
import asyncio
from datetime import datetime, timedelta
from importlib import import_module
from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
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
    status = await api.get_execution_status(key, db)
    summary = (await api.list_executions(db=db))[0]
    assert status.elapsed_time_s is None and status.remaining_time_s is None
    assert status.progress_percent == summary.progress_percent
    if checkpoint is None:
        assert status.progress_percent is None
    else:
        assert status.progress_percent == pytest.approx(100 * 21 / 66.6)
    timeline = archive["simulation_timeline"]
    assert [e["status"] for e in timeline["events"]].count("triggered") == (1 if checkpoint else 0)
    if checkpoint is None:
        assert timeline["points"] == []
    second = await start(db)
    await control(db, second, "pause")
    await api.recover_twin_runs(db)
    assert db.get(Execution, UUID(second)).status == "paused"


async def test_terminal_twin_without_report_can_archive_after_restart(db, monkeypatch):
    # 模拟进程在终态提交后、归档入口创建报告前退出，不经过归档异常处理。
    async def interrupted(*args):
        raise asyncio.CancelledError

    key = await start(db)
    with monkeypatch.context() as patch:
        patch.setattr(api, "_archive_execution_report", interrupted)
        with pytest.raises(asyncio.CancelledError):
            await control(db, key, "complete")
    with Session(db.get_bind()) as fresh:
        await api.recover_twin_runs(fresh)
        assert fresh.get(Execution, UUID(key)).vrt_runtime_status["twin_archive_pending"]
        assert fresh.query(Report).count() == 0
        detail = await api.get_execution(key, fresh)
        assert detail.status == "completed" and detail.twin_archive.status == "missing"
        receipt = await api.archive_execution_report(key, fresh)
        assert (await api.get_execution(key, fresh)).twin_archive.status == "completed"
        assert (await api.archive_execution_report(key, fresh))["id"] == receipt["id"]
        assert fresh.query(Report).count() == 1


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


@pytest.mark.parametrize("action,original", [
    ("start", "idle"), ("resume", "paused"), ("natural", "running"), ("restart", "running"),
])
async def test_log_write_failure_cannot_strand_a_twin_transition(db, monkeypatch, action, original):
    record = await api.create_execution(ExecutionCreate(
        mode="digital_twin", scenario_id="highway-high-speed-001",
    ), db)
    key = record.execution_id
    if action != "start":
        await control(db, key, "start")
    if action == "resume":
        await control(db, key, "pause")
    if action == "restart":
        monkeypatch.setattr(api.twin_playback, "owner_gone", lambda owner: bool(owner))
    if action == "natural":
        now = datetime.now() + timedelta(days=1)
        for module in (api, import_module("app.services.road_test.vrt_execution_service")):
            monkeypatch.setattr(module, "_utcnow", lambda: now)

    async def attempt():
        if action == "natural":
            interval = db.get(Execution, UUID(key)).vrt_runtime_status["twin_interval"]
            await api._advance_twin(db, key, interval)
        elif action == "restart":
            await api.recover_twin_runs(db)
        else:
            await control(db, key, action)

    # 只拒绝日志写入，检验状态是否在同一事务里回滚。
    db.execute(text("""CREATE TRIGGER reject_log BEFORE UPDATE OF execution_logs ON test_executions
                       BEGIN SELECT RAISE(ABORT, 'log rejected'); END"""))
    db.commit()
    with pytest.raises(IntegrityError, match="log rejected"):
        await attempt()
    db.rollback()
    assert db.get(Execution, UUID(key)).status == original
    db.execute(text("DROP TRIGGER reject_log"))
    await attempt()
    if action in ("start", "resume"):
        await control(db, key, "stop")
    assert db.query(Report).one().status == "completed"


async def test_status_and_summary_use_live_clock_and_terminal_time(db, monkeypatch):
    now = datetime(2026, 12, 1)
    for module in (api, import_module("app.services.road_test.vrt_execution_service")):
        monkeypatch.setattr(module, "_utcnow", lambda: now)
    key = await start(db, 2)
    now += timedelta(seconds=5)
    state = await api.get_execution_status(key, db)
    assert state.elapsed_time_s == 5 and state.current_time_s == 10
    assert state.remaining_time_s == pytest.approx(28.3)
    assert (await api.list_executions(db=db))[0].progress_percent == pytest.approx(100 * 10 / 66.6)
    await control(db, key, "pause")
    now += timedelta(seconds=30)
    state = await api.get_execution_status(key, db)
    assert state.elapsed_time_s == 35 and state.current_time_s == 10
    await control(db, key, "stop")
    now += timedelta(days=1)
    state = await api.get_execution_status(key, db)
    assert state.elapsed_time_s == 35 and state.remaining_time_s is None
    assert state.current_time_s == 10


@pytest.mark.parametrize("status", ["completed", "failed", "pending"])
async def test_unverified_twin_archive_can_only_rebuild_from_matching_execution(db, status):
    key = await start(db)
    await control(db, key, "complete")
    report = db.query(Report).one()
    report.status = status
    report.content_data = {"execution_id": key, "mode": "digital_twin"}
    db.commit()
    if status == "pending":
        assert (await api.get_execution(key, db)).twin_archive.status == "generating"
        with pytest.raises(HTTPException):
            await api.archive_execution_report(key, db)
        report.error_message = "旧版生成失败"
        db.commit()
    assert (await api.get_execution(key, db)).twin_archive.status == "rebuild"
    assert (await api.archive_execution_report(key, db))["id"] == str(report.id)
    assert (await api.get_execution(key, db)).twin_archive.status == "completed"


async def test_archive_with_conflicting_execution_identity_is_not_rebuilt(db):
    key = await start(db)
    await control(db, key, "complete")
    report = db.query(Report).one()
    report.content_data = {"execution_id": "another", "mode": "digital_twin"}
    db.commit()
    assert (await api.get_execution(key, db)).twin_archive.status == "unknown"
    with pytest.raises(HTTPException) as rejected:
        await api.archive_execution_report(key, db)
    assert rejected.value.status_code == 409
    await api._archive_execution_report(key, db)
    assert report.content_data["execution_id"] == "another"
