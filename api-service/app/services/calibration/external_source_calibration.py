"""P1-108 外部信号源半自动校准服务。

核心边界：
1. 复用 PC-02A 固定通路参考面定义：外部源接在与 F64 输出对应的物理参考面，先测实际送入功率，
   再改接至被测通路用参考天线与接收仪逐频测量；仅覆盖注入点之后的路径，不调用 F64 连续波；
2. 每次换线前必须先确认停发并归还控制权，未确认停发绝不提示可换线；
3. 缺端点、缺参考读数、仪器占用、取消和停发无法确认均 fail-closed 并记录真实清理状态；
4. 当前仅开放全模拟驱动演练（formal_adoption_eligible=False），真机命令与单频复测留作独立现场验收。
"""
from __future__ import annotations

import copy
import math
import statistics
from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.models.external_source_calibration import ExternalSourceCalibrationSession
from app.models.lab_profile import LabProfile
from app.models.switch_topology import SwitchTopology
from app.schemas.external_source_calibration import (
    CreateExternalSourceSessionRequest,
    ExternalSourceCleanupState,
    ExternalSourceReferencePoint,
    ExternalSourceRoutePoint,
    ExternalSourceSessionSummary,
    ExternalSourceWiringGuide,
    RunExternalSourceStepRequest,
)
from app.services.calibration.emquest_parser import canonical_freq_key
from app.services.calibration.route_calibration import (
    RouteScopeConflict,
    list_individual_route_selections,
)
from app.services.instrument_test_lease import (
    active_test_lease_purpose,
    is_test_lease_active,
)

REAL_EXTERNAL_SOURCE_UNAVAILABLE = (
    "外部信号源真机半自动采集尚未开放：引入具体仪器命令前须先按厂商手册核对外部源与接收仪控制命令，"
    "并由工程师在现场完成单路单频独立复测验收；当前仅开放全模拟驱动流程演练，未操作任何仪器。"
)


class InstrumentBusyConflict(RuntimeError):
    """仪器控制权正被其他任务占用。"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _build_wiring_guide(
    *,
    ce_port: str,
    probe_id: int,
    polarization: str,
    chain_id: str,
    external_source_label: str,
    receiver_label: str,
    injection_connector: str,
    reference_antenna_description: str,
    reference_antenna_position: str,
) -> dict:
    return ExternalSourceWiringGuide(
        reference_setup=(
            f"【参考测量接法】断开被测通路，将外部信号源（{external_source_label}）经已知参考测试线直接连接至接收仪（{receiver_label}）输入口，"
            f"核准与 F64 输出口 {ce_port} 对应的注入接头（{injection_connector}）处的实际送入功率；不以信号源面板设定值代替连接器实测功率。"
        ),
        route_setup=(
            f"【被测通路接法】确认停发后，将外部信号源（{external_source_label}）改接至注入接头（{injection_connector}，对应通路 {chain_id} 起点 {ce_port}），"
            f"经功放、线缆与发射探头（探头 {probe_id} {polarization} 极化）辐射至暗室测试区，由位于「{reference_antenna_position}」的参考天线（{reference_antenna_description}）"
            f"经接收线缆接入接收仪（{receiver_label}）。"
        ),
        outputs_to_stop_before_rewire=[
            f"外部信号源（{external_source_label}）射频输出 RF OFF",
            f"确认 F64 输出口 {ce_port} 及其他未测支路处于停发状态（本方法不启动 F64 连续波）",
        ],
        coverage_boundary=(
            f"本方法只覆盖注入接头（{injection_connector}）之后的路径（功放、馈线、探头 {probe_id} {polarization}、空间传播至参考天线输出接头），"
            "不包含 F64 内部链路；参考天线之后的接收线缆损耗单独扣除，不重复计入。"
        ),
    ).model_dump(mode="json")


def _session_summary(row: ExternalSourceCalibrationSession) -> ExternalSourceSessionSummary:
    payload = row.session_payload or {}
    return ExternalSourceSessionSummary(
        id=row.id,
        lab_id=row.lab_id,
        topology_id=row.topology_id,
        topology_revision=row.topology_revision,
        operating_mode=row.operating_mode,
        chain_id=row.chain_id,
        route_digest=row.route_digest,
        ce_port=row.ce_port,
        probe_id=row.probe_id,
        polarization=row.polarization,
        stage=row.stage,
        measurement_provenance=row.measurement_provenance,
        formal_adoption_eligible=False,
        frequencies_mhz=[float(f) for f in payload.get("frequencies_mhz") or []],
        wiring_guide=ExternalSourceWiringGuide.model_validate(payload["wiring_guide"]),
        cleanup_state=ExternalSourceCleanupState.model_validate(payload["cleanup_state"]),
        reference_readings={
            k: ExternalSourceReferencePoint.model_validate(v)
            for k, v in (payload.get("reference_readings") or {}).items()
        },
        route_readings={
            k: ExternalSourceRoutePoint.model_validate(v)
            for k, v in (payload.get("route_readings") or {}).items()
        },
        missing_items=list(payload.get("missing_items") or []),
        warnings=list(payload.get("warnings") or []),
        error=payload.get("error"),
        external_source_label=payload["external_source_label"],
        receiver_label=payload["receiver_label"],
        injection_connector=payload["injection_connector"],
        reference_antenna_description=payload["reference_antenna_description"],
        reference_antenna_position=payload["reference_antenna_position"],
        receive_cable_loss_db=payload.get("receive_cable_loss_db"),
        receive_cable_source=payload.get("receive_cable_source"),
        created_at=_ensure_aware(row.created_at),
        updated_at=_ensure_aware(row.updated_at),
    )


def create_external_source_session(
    db,
    *,
    lab_id: UUID,
    request: CreateExternalSourceSessionRequest,
    actor: str | None = None,
) -> ExternalSourceSessionSummary:
    """校验实验室、接线图、物理端点完整性后创建外部信号源半自动校准会话。"""
    if not request.use_mock:
        raise ValueError(REAL_EXTERNAL_SOURCE_UNAVAILABLE)

    lab = db.get(LabProfile, lab_id)
    topology = db.get(SwitchTopology, request.topology_id)
    if lab is None or topology is None:
        raise LookupError("实验室或接线图不存在")
    if topology.chamber_id != lab.chamber_config_id:
        raise RouteScopeConflict("所选接线图不属于当前实验室绑定的暗室")
    if not lab.is_active or not topology.is_active:
        raise ValueError("实验室或接线图已停用")

    routes = list_individual_route_selections(db, lab_id, request.topology_id, request.operating_mode)
    selection = next((r for r in routes if r.chain_id == request.chain_id), None)
    if selection is None:
        raise ValueError(f"在当前接线图的模式 {request.operating_mode} 中找不到通路 {request.chain_id}（缺少目标通路端点）")

    # 严格核对原始连接快照中两端物理接头键存在且非空（不读被默认填补 out/in 的 selection.ports 副本）
    if not selection.connections:
        raise ValueError(f"通路 {request.chain_id} 缺少物理连接端点定义，不能建立外部信号源校准")
    for conn in selection.connections:
        src_pin = conn.get("source_pin")
        dst_pin = conn.get("target_pin")
        if not isinstance(src_pin, str) or not src_pin.strip() or not isinstance(dst_pin, str) or not dst_pin.strip():
            raise ValueError(
                f"通路 {request.chain_id} 的连接 {conn.get('id', '未知')} 缺少起点或终点接头标识，请先在射频拓扑补全端点"
            )

    # 去重并规范化频点列表（保留精确十进制键）
    unique_freqs: list[float] = []
    seen_keys: set[str] = set()
    for freq in request.frequencies_mhz:
        key = canonical_freq_key(freq)
        if key not in seen_keys:
            seen_keys.add(key)
            unique_freqs.append(float(freq))

    wiring_guide = _build_wiring_guide(
        ce_port=selection.ce_port,
        probe_id=selection.probe_id,
        polarization=selection.polarization,
        chain_id=selection.chain_id,
        external_source_label=request.external_source_label,
        receiver_label=request.receiver_label,
        injection_connector=request.injection_connector,
        reference_antenna_description=request.reference_antenna_description,
        reference_antenna_position=request.reference_antenna_position,
    )

    missing_items: list[str] = []
    warnings: list[str] = [
        "当前为全模拟驱动演练，用于验证接法提示、停发门禁、逐频采集与异常清理流程；不授予正式校准或认证资格。",
        "本方法不调用 F64 内置连续波，也不生成任何虚构的 F64 交互记录。",
    ]
    if request.receive_cable_loss_db is None or not (request.receive_cable_source or "").strip():
        missing_items.append("缺少参考天线之后的接收线缆损耗及来源：可记录原始接收读数，但不计算整条路径净损耗")

    now = _now()
    payload = {
        "frequencies_mhz": unique_freqs,
        "requested_source_power_dbm": request.requested_source_power_dbm,
        "sample_count": request.sample_count,
        "external_source_label": request.external_source_label,
        "receiver_label": request.receiver_label,
        "injection_connector": request.injection_connector,
        "reference_antenna_description": request.reference_antenna_description,
        "reference_antenna_position": request.reference_antenna_position,
        "receive_cable_loss_db": request.receive_cable_loss_db,
        "receive_cable_source": (request.receive_cable_source or "").strip() or None,
        "reference_cable_loss_db": request.reference_cable_loss_db,
        "reference_cable_source": (request.reference_cable_source or "").strip() or None,
        "wiring_guide": wiring_guide,
        "cleanup_state": {
            "output_stop_confirmed": True,
            "control_released": True,
            "safe_to_rewire": False,  # 尚未完成参考测量，不提示改接被测通路
            "last_stop_error": None,
            "stop_checked_at": now.isoformat(),
        },
        "reference_readings": {},
        "route_readings": {},
        "missing_items": missing_items,
        "warnings": warnings,
        "error": None,
    }

    row = ExternalSourceCalibrationSession(
        id=uuid4(),
        lab_id=lab_id,
        topology_id=selection.topology_id,
        topology_revision=topology.revision,
        operating_mode=selection.operating_mode,
        chain_id=selection.chain_id,
        route_digest=selection.route_digest,
        ce_port=selection.ce_port,
        probe_id=selection.probe_id,
        polarization=selection.polarization,
        stage="setup",
        measurement_provenance="simulated",
        session_payload=payload,
        created_at=now,
        updated_at=now,
        created_by=actor,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _session_summary(row)


def list_external_source_sessions(
    db,
    lab_id: UUID,
    *,
    topology_id: UUID | None = None,
    operating_mode: str | None = None,
) -> list[ExternalSourceSessionSummary]:
    if db.get(LabProfile, lab_id) is None:
        raise LookupError("实验室不存在")
    query = db.query(ExternalSourceCalibrationSession).filter_by(lab_id=lab_id)
    if topology_id is not None:
        query = query.filter_by(topology_id=topology_id)
    if operating_mode is not None:
        query = query.filter_by(operating_mode=operating_mode)
    rows = query.order_by(ExternalSourceCalibrationSession.updated_at.desc()).all()
    return [_session_summary(r) for r in rows]


def get_external_source_session(db, lab_id: UUID, session_id: UUID) -> ExternalSourceSessionSummary:
    row = db.query(ExternalSourceCalibrationSession).filter_by(id=session_id, lab_id=lab_id).one_or_none()
    if row is None:
        raise LookupError("当前实验室找不到该外部信号源校准任务")
    return _session_summary(row)


def _check_instrument_available(simulated_fault: str) -> None:
    if is_test_lease_active():
        purpose = active_test_lease_purpose() or "另一项测试或校准任务"
        raise InstrumentBusyConflict(f"仪器当前正被「{purpose}」占用，未启动外部信号源采集")
    if simulated_fault == "busy":
        raise InstrumentBusyConflict("仪器正被另一项任务占用（模拟演练），未启动外部信号源采集")


def run_reference_measurement(
    db,
    *,
    lab_id: UUID,
    session_id: UUID,
    request: RunExternalSourceStepRequest,
) -> ExternalSourceSessionSummary:
    """第一步：参考测量（核准注入点实际送入功率），完成后确认停发才提示可改接。"""
    row = db.query(ExternalSourceCalibrationSession).filter_by(id=session_id, lab_id=lab_id).one_or_none()
    if row is None:
        raise LookupError("当前实验室找不到该外部信号源校准任务")
    if row.measurement_provenance != "simulated":
        raise ValueError(REAL_EXTERNAL_SOURCE_UNAVAILABLE)

    _check_instrument_available(request.simulated_fault)

    payload = copy.deepcopy(row.session_payload or {})
    # 重新开始参考测量时一并清空依赖旧参考值的下游通路结果，避免新旧轮次混显
    payload["route_readings"] = {}
    now = _now()
    freqs = [float(f) for f in payload["frequencies_mhz"]]
    req_pwr = float(payload["requested_source_power_dbm"])
    ref_cable = float(payload.get("reference_cable_loss_db") or 0.0)
    sample_count = int(payload.get("sample_count") or 3)

    if request.simulated_fault == "cancel":
        # 取消时仍必须执行停发并归还控制权，如实记录清理状态；未完成参考测量，不提示改接
        row.stage = "cancelled"
        payload["reference_readings"] = {}
        payload["error"] = "操作员在参考测量阶段请求取消；已确认外部信号源停发并归还仪器控制权。"
        payload["cleanup_state"] = {
            "output_stop_confirmed": True,
            "control_released": True,
            "safe_to_rewire": False,
            "last_stop_error": None,
            "stop_checked_at": now.isoformat(),
        }
        row.session_payload = payload
        row.updated_at = now
        db.commit()
        db.refresh(row)
        return _session_summary(row)

    if request.simulated_fault == "stop_unconfirmed":
        # 停发无法确认：绝不能提示可换线！
        row.stage = "cleanup_unconfirmed"
        payload["reference_readings"] = {}
        payload["error"] = (
            "外部信号源停发状态无法确认，可能仍在发射射频功率！请先人工核对仪器前面板并关闭输出，严禁直接带电换线。"
        )
        payload["cleanup_state"] = {
            "output_stop_confirmed": False,
            "control_released": False,
            "safe_to_rewire": False,
            "last_stop_error": "模拟停发回读超时：未能确认外部信号源 RF OFF 及控制权归还",
            "stop_checked_at": now.isoformat(),
        }
        row.session_payload = payload
        row.updated_at = now
        db.commit()
        db.refresh(row)
        return _session_summary(row)

    # 正常全模拟逐频采集参考功率（体现连接器实测与面板设定值存在真实偏差，不拿设定值直接充数）
    ref_readings: dict[str, dict] = {}
    for idx, freq in enumerate(freqs):
        key = canonical_freq_key(freq)
        # 构造可复算的模拟连接器实测偏差（-0.35 dB），体现“实测连接器功率 != 面板设定值”
        measured_injected = req_pwr - 0.35 - 0.01 * idx
        measured_rx = measured_injected - ref_cable
        samples = [round(measured_rx + (0.02 if i % 2 == 0 else -0.02), 4) for i in range(sample_count)]
        mean_rx = float(statistics.mean(samples))
        injected = mean_rx + ref_cable
        ref_readings[key] = ExternalSourceReferencePoint(
            frequency_mhz=freq,
            requested_source_power_dbm=req_pwr,
            measured_receiver_dbm=round(mean_rx, 6),
            reference_cable_loss_db=ref_cable,
            injected_power_dbm=round(injected, 6),
            raw_samples_dbm=samples,
            measured_at=now,
            provenance="simulated",
        ).model_dump(mode="json")

    # 停发并归还控制权后才允许进入 rewire_ready
    row.stage = "rewire_ready"
    payload["reference_readings"] = ref_readings
    payload["error"] = None
    payload["cleanup_state"] = {
        "output_stop_confirmed": True,
        "control_released": True,
        "safe_to_rewire": True,
        "last_stop_error": None,
        "stop_checked_at": now.isoformat(),
    }
    row.session_payload = payload
    row.updated_at = now
    db.commit()
    db.refresh(row)
    return _session_summary(row)


def run_route_measurement(
    db,
    *,
    lab_id: UUID,
    session_id: UUID,
    request: RunExternalSourceStepRequest,
) -> ExternalSourceSessionSummary:
    """第二步：被测通路测量（必须先有全部频点参考读数、确认停发并确认改接完成）。"""
    row = db.query(ExternalSourceCalibrationSession).filter_by(id=session_id, lab_id=lab_id).one_or_none()
    if row is None:
        raise LookupError("当前实验室找不到该外部信号源校准任务")
    if row.measurement_provenance != "simulated":
        raise ValueError(REAL_EXTERNAL_SOURCE_UNAVAILABLE)

    payload = copy.deepcopy(row.session_payload or {})
    cleanup = payload.get("cleanup_state") or {}
    freqs = [float(f) for f in payload["frequencies_mhz"]]
    ref_readings = payload.get("reference_readings") or {}

    # 1. 硬前提：未确认停发或控制权未归还时严禁提示或执行改接后测量
    if not cleanup.get("output_stop_confirmed") or not cleanup.get("control_released"):
        raise ValueError("参考测量后尚未确认外部信号源停发并归还控制权，禁止提示或执行改接后测量")

    # 2. 硬前提：所有目标频点必须有真实参考读数（缺参考读数拒绝，绝不拿信号源设定值顶替）
    missing_refs = [canonical_freq_key(f) for f in freqs if canonical_freq_key(f) not in ref_readings]
    if missing_refs:
        raise ValueError(
            f"缺少目标频点 {', '.join(missing_refs)} MHz 的注入点参考读数，不能仅凭信号源面板设定值计算通路损耗"
        )

    # 3. 硬前提：必须已完成参考测量后的安全换线确认
    if not cleanup.get("safe_to_rewire"):
        raise ValueError("尚未完成参考测量后的安全换线确认，请先完成参考测量并确认停发")

    # 3. 硬前提：操作员必须明确确认已完成按图改接
    if not request.rewire_confirmed:
        raise ValueError("请先按提示将外部信号源改接至被测通路注入接头，并勾选确认改接完成")

    # 4. 检查仪器占用
    _check_instrument_available(request.simulated_fault)

    now = _now()
    sample_count = int(payload.get("sample_count") or 3)
    rx_cable_loss = payload.get("receive_cable_loss_db")
    rx_cable_source = payload.get("receive_cable_source")

    if request.simulated_fault == "cancel":
        row.stage = "cancelled"
        payload["route_readings"] = {}
        payload["error"] = "操作员在被测通路测量阶段请求取消；已确认外部信号源停发并归还仪器控制权。"
        payload["cleanup_state"] = {
            "output_stop_confirmed": True,
            "control_released": True,
            "safe_to_rewire": True,
            "last_stop_error": None,
            "stop_checked_at": now.isoformat(),
        }
        row.session_payload = payload
        row.updated_at = now
        db.commit()
        db.refresh(row)
        return _session_summary(row)

    if request.simulated_fault == "stop_unconfirmed":
        row.stage = "cleanup_unconfirmed"
        payload["route_readings"] = {}
        payload["error"] = (
            "被测通路采集结束后未能确认外部信号源停发！可能仍在发射射频功率，严禁拆线或换线，请立即核对仪器前面板。"
        )
        payload["cleanup_state"] = {
            "output_stop_confirmed": False,
            "control_released": False,
            "safe_to_rewire": False,
            "last_stop_error": "模拟停发回读超时：未能确认外部信号源 RF OFF 及控制权归还",
            "stop_checked_at": now.isoformat(),
        }
        row.session_payload = payload
        row.updated_at = now
        db.commit()
        db.refresh(row)
        return _session_summary(row)

    # 逐频采集被测通路功率并按 PC-02A 公式 L_NET = P_injected - (P_received + L_rx) 计算
    route_readings: dict[str, dict] = {}
    target_loss = float(request.simulated_path_loss_db)
    for freq in freqs:
        key = canonical_freq_key(freq)
        p_injected = float(ref_readings[key]["injected_power_dbm"])
        effective_rx_cable = float(rx_cable_loss) if rx_cable_loss is not None else 0.0
        # 由 L_NET = P_injected - (P_received + L_rx) 反推模拟接收读数
        expected_rx = p_injected - target_loss - effective_rx_cable
        samples = [round(expected_rx + (0.03 if i % 2 == 0 else -0.03), 4) for i in range(sample_count)]
        mean_rx = float(statistics.mean(samples))

        if rx_cable_loss is not None and rx_cable_source:
            losses = [p_injected - (s + float(rx_cable_loss)) for s in samples]
            net_loss = float(statistics.mean(losses))
            std_db = float(statistics.stdev(losses))
            if not (math.isfinite(net_loss) and math.isfinite(std_db)):
                raise ValueError("计算得到的净损耗或标准差超出有限数值范围")
        else:
            net_loss = None
            std_db = None

        route_readings[key] = ExternalSourceRoutePoint(
            frequency_mhz=freq,
            injected_power_dbm=p_injected,
            received_dbm=round(mean_rx, 6),
            receive_cable_loss_db=rx_cable_loss,
            receive_cable_source=rx_cable_source,
            net_loss_db=round(net_loss, 6) if net_loss is not None else None,
            sample_std_db=round(std_db, 6) if std_db is not None else None,
            raw_samples_dbm=samples,
            measured_at=now,
            provenance="simulated",
        ).model_dump(mode="json")

    row.stage = "completed"
    payload["route_readings"] = route_readings
    payload["error"] = None
    payload["cleanup_state"] = {
        "output_stop_confirmed": True,
        "control_released": True,
        "safe_to_rewire": True,
        "last_stop_error": None,
        "stop_checked_at": now.isoformat(),
    }
    row.session_payload = payload
    row.updated_at = now
    db.commit()
    db.refresh(row)
    return _session_summary(row)
