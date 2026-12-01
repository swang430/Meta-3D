"""从所选实验室的网络分析仪采集，把逐频原件存入同一测段的扫频历史。"""
import asyncio
from time import monotonic
from datetime import datetime, timezone
from threading import Event
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.vna_sweep import Label, Measurement, save_sweep, sweep_endpoints
from app.db.database import SessionLocal, get_db
from app.hal.base import resolve_configured_tcpip_connection
from app.hal.rs_zna import RealRsZnaDriver
from app.hal.vna import MockVNA
from app.hal.zna_s21_capture import SweepCancelled, SweepStopUnknown
from app.models.diagnostic_run import DiagnosticRun
from app.models.instrument import InstrumentCategory, InstrumentConnection, InstrumentModel
from app.models.lab_profile import LabProfile
from app.schemas.diagnostic_evidence import SequenceEvidence
from app.services.execution_exclusion_guard import release_unsafe_diagnostic, try_acquire_unsafe_diagnostic
from app.services.instrument_hal_service import get_hal_service, get_real_driver_class, is_mock_driver
from app.services.instrument_test_lease import await_completion_despite_cancellation, instrument_test_lease
from app.services.test_case_runner import has_active_case_run, has_running_case_run_row

router = APIRouter(prefix="/lab-profiles/{lab_id}/vna-captures", tags=["网络分析仪直接采集"])
TARGET = "zna_passive_s21"
_running: dict[UUID, tuple[asyncio.Task, Event]] = {}


class CaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topology_id: UUID
    revision: int = Field(ge=0)
    connection_id: Label
    direction: Literal["forward", "reverse"]
    mode: Literal["simulated", "real"]
    passive_cable_confirmed: Literal[True]
    reference_planes: Label
    calibration_reference: Label
    applied_corrections: Label
    reference_ohms: float | None = Field(None, gt=0, allow_inf_nan=False)


class CaptureStatus(BaseModel):
    id: UUID
    status: Literal["running", "cancelled", "failed", "stop_unknown", "completed", "stop_checked"]
    message: str
    sweep_id: UUID | None = None
    topology_id: UUID
    connection_id: str


def _configuration(db, lab_id, request, hal):
    chamber, graph, endpoints = sweep_endpoints(db, lab_id, request.topology_id, request)
    nodes = {node["id"]: node["type"] for node in graph.nodes}
    for node, pin in endpoints:
        if node not in nodes or nodes[node] in {"amplifier", "air_path"}:
            raise HTTPException(422, f"接头 {node} / {pin} 的测量边界不适用，请选择已断开两端的无源线缆")
    lab = db.get(LabProfile, lab_id)
    category = db.query(InstrumentCategory).filter_by(category_key="vna", is_active=True).one_or_none()
    if not lab.is_active or not category:
        raise HTTPException(409, "请在仪器资源页启用网络分析仪并同步到当前实验室")
    model = db.get(InstrumentModel, category.selected_model_id) if category.selected_model_id else None
    connection = db.query(InstrumentConnection).filter_by(category_id=category.id).one_or_none()
    bindings = [b for b in lab.instrument_bindings or [] if isinstance(b, dict) and b.get("category_id") == str(category.id)]
    if not model or not connection or len(bindings) != 1:
        raise HTTPException(409, "实验室缺少唯一的网络分析仪型号、连接或绑定")
    binding = bindings[0]
    if (binding.get("instrument_model_id") != str(model.id) or binding.get("connection_endpoint") != connection.endpoint
            or binding.get("driver_mode") != category.driver_mode):
        raise HTTPException(409, "网络分析仪资源与实验室登记不一致，请同步配置")
    driver = hal.drivers.get("vna")
    if not isinstance(driver, (MockVNA, RealRsZnaDriver)) or get_real_driver_class("vna", model.model) is not RealRsZnaDriver:
        raise HTTPException(409, "该方法需要已核对型号的 ZNA，或该型号的模拟驱动")
    simulated = is_mock_driver(driver)
    if simulated != (request.mode == "simulated") or category.driver_mode == ("real" if simulated else "mock"):
        raise HTTPException(409, "选择的采集方式与实际加载的网络分析仪不一致")
    if not simulated:
        config = dict(endpoint=connection.endpoint, ip=connection.controller_ip, port=connection.port, protocol=connection.protocol)
        config.update(connection.connection_params or {})
        host, port, resource, error = resolve_configured_tcpip_connection(config)
        if error or not host or (host, port, resource) != (driver._connection_host, driver._connection_port, driver._connection_resource):
            raise HTTPException(409, "实际加载的网络分析仪与保存的连接地址不一致")
    return driver, [str(chamber.id), endpoints, binding, str(connection.id), str(driver.instrument_id), model.model]


def _set_state(row, status, message, sweep_id=None):
    state = CaptureStatus(id=row.id, status=status, message=message, sweep_id=sweep_id,
                          topology_id=row.params["topology_id"], connection_id=row.params["connection_id"])
    row.result_extra = state.model_dump(mode="json")
    row.output_excerpt = message
    row.success = status == "completed"
    row.sequence_evidence = SequenceEvidence(summary=message, duration_ms=row.duration_ms or 0, log=[], steps=[],
        extra={"verdict": "UNDETERMINED", "vna_capture": row.result_extra}).model_dump(mode="json")
    return state


def _status(row):
    state = CaptureStatus.model_validate(row.result_extra)
    if state.status == "running" and row.id not in _running:
        return state.model_copy(update={"status":"stop_unknown", "message":"服务中断，扫频停止和射频关闭须在仪器面板核对"})
    return state


def _row(db, lab_id, run_id):
    row = db.query(DiagnosticRun).filter_by(id=run_id, target_name=TARGET, lab_profile_id=lab_id).one_or_none()
    if row is None:
        raise HTTPException(404, "当前实验室没有这次采集")
    return row


@router.post("", response_model=CaptureStatus, status_code=202)
async def start(lab_id: UUID, request: CaptureRequest, db: Session = Depends(get_db)):
    token = try_acquire_unsafe_diagnostic(TARGET)
    if token is None:
        raise HTTPException(409, "仪器已被测试或诊断占用")
    try:
        if has_active_case_run() or has_running_case_run_row(db):
            raise HTTPException(409, "测试正在执行，请在结束后采集")
        pending = db.query(DiagnosticRun).filter(DiagnosticRun.target_name == TARGET,
            DiagnosticRun.result_extra["status"].as_string().in_(["running","stop_unknown"])).all()
        if pending:
            raise HTTPException(409, f"请先核对采集 {pending[0].id} 的停止状态（实验室 {pending[0].lab_profile_id}）")
        driver, binding = _configuration(db, lab_id, request, get_hal_service())
        run_id = uuid4()
        row = DiagnosticRun(id=run_id, lab_profile_id=lab_id, kind="scpi_sequence", target_name=TARGET,
                            params=dict(**request.model_dump(mode="json"), instrument_binding=binding))
        state = _set_state(row, "running", "正在核对接线并采集")
        db.add(row)
        db.commit()
        cancel = Event()
        task = asyncio.create_task(_execute(run_id, lab_id, request, driver, binding, token, cancel))
        _running[run_id] = (task, cancel)
        return state
    except BaseException:
        release_unsafe_diagnostic(token)
        raise


async def _execute(run_id, lab_id, request, driver, binding, token, cancel):
    began = monotonic()
    status, message = "failed", "采集未完成"
    committed = False
    entered_driver = False
    try:
        async with instrument_test_lease(f"vna:{run_id}", control_f64=False, control_uxm=False, enable_monitoring=False):
            with SessionLocal() as db:
                current, current_binding = _configuration(db, lab_id, request, get_hal_service())
                if current is not driver or current_binding != binding or has_running_case_run_row(db):
                    raise ValueError("测试状态、仪器或测段已变化，请重新准备")
            entered_driver = True
            outcome = await await_completion_despite_cancellation(asyncio.to_thread(driver.capture_prepared_s21, cancel.is_set, expected_model=binding[-1]))
            if outcome.error:
                raise outcome.error
            if cancel.is_set() or outcome.delayed_cancellation:
                raise SweepCancelled("采集已取消，本次读数未保存")
            identity, raw = outcome.value
        spec = Measurement(**request.model_dump(include={"revision","connection_id","direction","reference_planes",
            "calibration_reference","applied_corrections","reference_ohms"}), instrument=identity,
            measured_at=datetime.now(timezone.utc), source="simulated" if is_mock_driver(driver) else "instrument_direct")
        with SessionLocal() as db:
            if cancel.is_set():
                raise SweepCancelled("采集已取消，本次读数未保存")
            saved = save_sweep(db, lab_id, request.topology_id, spec, "S21.zna.json", raw, commit=False)
            row = _row(db, lab_id, run_id)
            row.duration_ms = round((monotonic() - began) * 1000)
            _set_state(row, "completed", "逐频原件已保存，待审阅", saved["id"])
            db.commit()
            committed = True
        return
    except SweepCancelled as exc:
        status, message = "cancelled", str(exc)
    except (SweepStopUnknown, asyncio.CancelledError) as exc:
        status, message = "stop_unknown", str(exc) or "采集被中断，停止状态待核对"
    except Exception as exc:
        message = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        if not entered_driver and request.mode == "real":
            status = "stop_unknown"
            message += "；采集前未取得目标仪器控制权，请在面板确认停发"
    finally:
        try:
            if not committed:
                with SessionLocal() as db:
                    row = _row(db, lab_id, run_id)
                    if row.result_extra["status"] == "running":
                        row.duration_ms = round((monotonic() - began) * 1000)
                        _set_state(row, status, message)
                        db.commit()
        finally:
            _running.pop(run_id, None)
            release_unsafe_diagnostic(token)


@router.get("", response_model=list[CaptureStatus])
def recent(lab_id: UUID, db: Session = Depends(get_db)):
    rows = db.query(DiagnosticRun).filter_by(lab_profile_id=lab_id, target_name=TARGET)
    return [_status(row) for row in rows.order_by(DiagnosticRun.run_at.desc(), DiagnosticRun.id.desc()).limit(20)]


@router.get("/{run_id}", response_model=CaptureStatus)
def status(lab_id: UUID, run_id: UUID, db: Session = Depends(get_db)):
    return _status(_row(db, lab_id, run_id))


@router.post("/{run_id}/cancel", response_model=CaptureStatus)
async def cancel(lab_id: UUID, run_id: UUID, db: Session = Depends(get_db)):
    state = _status(_row(db, lab_id, run_id))
    if run_id in _running:
        _running[run_id][1].set()
        state.message = "已请求取消，等待仪器操作与停止核对结束"
    return state


@router.post("/{run_id}/confirm-stopped", response_model=CaptureStatus)
def confirm_stopped(lab_id: UUID, run_id: UUID, db: Session = Depends(get_db)):
    row = _row(db, lab_id, run_id)
    if _status(row).status != "stop_unknown":
        raise HTTPException(409, "仅可核对停止状态未知的采集")
    state = _set_state(row, "stop_checked", "操作员已在仪器面板确认停止扫频、关闭射频，本次无可用读数")
    db.commit()
    return state


async def shutdown_vna_jobs():
    jobs = list(_running.values())
    for _, signal in jobs:
        signal.set()
    await asyncio.gather(*(task for task, _ in jobs), return_exceptions=True)
