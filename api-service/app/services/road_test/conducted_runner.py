"""服务端在绑定的设备租约中控制传导播放，直到结束或安全停止。"""
import asyncio
import hashlib
import math
import shutil
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.models.test_plan import TestExecution
from app.models.vrt_port_calibration import VrtPortCalibration
from app.services.road_test.conducted_diagnostic import diagnostic_power, check_still_valid
from app.services.road_test.run_settings import instrument_downlink_only

from app.hal.base_station import BaseStationMeasurementWindowRequest, CellState
from app.hal.propsim_f64 import F64PlaybackStopped
from app.models.road_test import VrtKpiSample
from app.services.road_test.measurement_evidence import calibrated_setup, diagnostic_measurement_setup, real_driver_pair, saved_protocol, station_class
from app.services.road_test.conducted_hardware import PlaybackStopRequested, hardware_playback, check_running_power, recent_diagnostic_inputs, _shutdown
from app.services.road_test.conducted_hardware import verify_diagnostic_network
from app.services.smu_project_inventory import verify_channel_asset_smu_project_bytes
from app.models.channel_asset import ChannelAsset
from app.hal.channel_emulator import ChannelLoadMode
from app.schemas.road_test import ExecutionStatus
from app.services.execution_exclusion_guard import (
    release_unsafe_diagnostic, try_acquire_unsafe_diagnostic, update_conducted_stop, restore_conducted_stops,
)
from app.services.instrument_hal_service import get_hal_service, is_mock_driver
from app.services.instrument_test_lease import hal_mutation_guard, instrument_test_lease, positioner_refresh_busy
from app.services.road_test.vrt_execution_service import vrt_execution_service as executions


@dataclass
class Playback:
    ready: asyncio.Future
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


_active: dict[str, Playback] = {}


class PlaybackDeadlineReached(RuntimeError):
    """道路播放期限已到；未完成的统计窗口不能进入结果。"""


def _has_saved_diagnostic_window(db, row, seen):
    sample = VrtKpiSample.observation
    if not seen:
        return False
    window = db.query(sample["window_id"].as_string()).filter(
        VrtKpiSample.execution_id == row.id,
        sample["provenance"].as_string() == "diagnostic_measured",
        sample["metric"].as_string() == "dl_throughput_mbps",
        sample["throughput_scope"].as_string() == "pcell",
        sample["value"].as_float().is_not(None),
    ).order_by(VrtKpiSample.time_s.desc()).first()
    return window is not None and window[0] in seen


def _mock_only(hal):
    if not all(is_mock_driver(hal.drivers.get(key)) for key in ("baseStation", "channelEmulator")):
        return "真实设备启动前仍需核对绑定仪器的载频、带宽、功率和适用校准。"
    return None


async def _playing(channel, *, physical):
    if physical:
        return await channel.read_playback_state() == "RUNNING"
    return (await channel.get_channel_state()).get("running") is True


async def _sample(db, key, station, channel, elapsed, *, physical=False, lte_basis=None, seen_windows=None,
                  playback_deadline=None, diagnostic_scope=None):
    def check_deadline():
        if playback_deadline is not None and asyncio.get_running_loop().time() >= playback_deadline:
            raise PlaybackDeadlineReached("播放已到截止时间，不记录该吞吐读数。")
    check_deadline()
    if diagnostic_scope is not None:
        await verify_diagnostic_network(station, diagnostic_scope)
        check_deadline()
    if physical or lte_basis is not None:
        # 模拟基站的终端资料只反映小区已开启，不能据此判断终端已接入。
        cell = await station.get_cell_state()
        if cell == CellState.ERROR:
            raise RuntimeError("指定小区的连接状态无法回读。")
        connected = cell == CellState.CONNECTED
    else:
        connected = (await station.get_ue_info()).get("connected")
    rates = None
    throughput = None
    window = None
    if connected and lte_basis is not None:
        request = BaseStationMeasurementWindowRequest(schema_version=1, scope="pcell",
            lifecycle="authoritative_closed", cardinality="single", requested_window_count=1,
            expected_window_count=1, window_index=0, statistical_basis_subframes=lte_basis)
        check_deadline()
        window = await station.measure_base_station_window(lte_basis / 1000, request=request)
        check_deadline()
        if (window.trust is None or window.trust.request != request or not window.completed_at
                or not window.window_id or window.window_id in seen_windows or
                (physical and (window.trust.simulated or not window.trust.formally_confirmed or
                 not window.trust.exchange_ids or seen_windows.intersection(window.trust.exchange_ids)
                 or not window.metrics.is_valid("dl_throughput"))) or
                (not physical and (not is_mock_driver(station) or not window.trust.simulated))):
            raise RuntimeError("LTE 吞吐窗口未独立完成、没有有效读数或回执重复。")
        if playback_deadline is not None:
            playing = await _playing(channel, physical=physical)
            check_deadline()
            if not playing:
                raise RuntimeError("窗口结束时播放已停止或无法确认，不记录该吞吐读数。")
        if diagnostic_scope is not None:
            await verify_diagnostic_network(station, diagnostic_scope)
            check_deadline()
        seen_windows.update((window.window_id, *window.trust.exchange_ids))
        rates, throughput = window.metrics, window.metrics.dl_throughput_mbps
    elif (not physical and lte_basis is None) or connected:
        rates = await station.get_throughput_metrics()
        throughput = rates.dl_throughput_current_mbps if physical else rates.dl_throughput_mbps
    # 仅为模拟采样批次开始时的软件进度，不替代设备回读或路线帧时间。
    position = elapsed if not physical and is_mock_driver(channel) else None
    for metric, value, driver in (
        ("connection_state", connected, station),
        ("dl_throughput_mbps", throughput, station),
        ("playback_position_s", position, channel),
    ):
        executions.record_observation(db, key, metric=metric, value=value, driver=driver, time_s=elapsed,
                                      throughput_readback=rates, current_throughput=physical and window is None,
                                      **({"measurement_window": window} if window is not None and metric == "dl_throughput_mbps" else {}))


async def _guard_lte_window(sample, stop, deadline, verify):
    """停止、校准撤销或道路结束时中止未完成窗口，不把半个窗口当结果。"""
    measuring = asyncio.create_task(sample)
    stopping = asyncio.create_task(stop.wait())
    clock = asyncio.get_running_loop()
    try:
        while not stop.is_set():
            remaining = deadline - clock.time()
            if remaining <= 0:
                return False
            verify(remaining)
            await asyncio.wait((stopping, measuring), timeout=min(1, remaining),
                               return_when=asyncio.FIRST_COMPLETED)
            if measuring.done():
                try:
                    await measuring
                except PlaybackDeadlineReached:
                    return False
                return True
        raise PlaybackStopRequested("测量期间收到停止请求。")
    finally:
        for task in (measuring, stopping):
            task.cancel()
        await asyncio.gather(measuring, stopping, return_exceptions=True)


async def _stop_devices(channel, station):
    try:
        if not await channel.stop_emulation() or (await channel.get_channel_state()).get("running") is not False:
            raise RuntimeError("未取得模拟信道仿真器的停止确认。")
    finally:
        if not await station.stop_signaling() or await station.get_cell_state() != CellState.OFF:
            raise RuntimeError("未取得模拟基站的停止确认。")


def _stage_waveforms(directory, links, destination):
    """只复制本次清单列出的文件，对驱动将读取的副本重新验算。"""
    from app.services.road_test.road_project import waveform_files
    with waveform_files(directory) as files:
        for link in links:
            name = link["file"]
            staged = Path(destination) / name
            with (files / name).open("rb") as source, staged.open("wb") as target:
                shutil.copyfileobj(source, target)
            with staged.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest != link["sha256"]:
                raise ValueError(f"加载前文件 {name} 的内容与已保存的摘要不一致。")



@asynccontextmanager
async def _mock_playback(snapshot, staged_directory, station, channel, run):
    try:
        if run.stop.is_set():
            raise PlaybackStopRequested("加载前已收到停止请求。")
        smu = (snapshot.get("binding") or {}).get("simulated_device_project") is True
        if smu:
            from app.hal.base_station_mac_profile import require_frozen_mac_profile
            from app.services.road_test.conducted_hardware import b41_cell_config
            settings = snapshot["test_settings"]
            profile = require_frozen_mac_profile(snapshot["diagnostic_mac_profile"], expected_kind="lte_rmc", expected_rat="lte")
            config = b41_cell_config(dict(center_frequency_hz=snapshot["operating_frequency_mhz"]*1e6,
                bandwidth_mhz=settings["bandwidth_mhz"] if settings.get("bandwidth_mhz") else snapshot["scenario_snapshot"]["network"]["bandwidth_mhz"],
                lte_rs_epre_dbm=settings["lte_rs_epre_dbm"]))
            config["lte_transmission_mode"] = profile.profile.transmission_mode
            if not await station.set_cell_config(config):
                raise RuntimeError("模拟基站拒绝本次 B41 工作点。")
            receipt = (await station.configure_mac_throughput_test(profile)).receipt
            if not receipt or not receipt.simulated or not receipt.operation_succeeded or receipt.profile_digest != profile.profile_digest:
                raise RuntimeError("模拟基站未采用本次 LTE 调度参数。")
            if not await channel.load_local_scenario(snapshot["asset"]["instrument_path"]) or not await channel.set_mimo_config(2, 2):
                raise RuntimeError("模拟信道仿真器拒绝原两发两收设备工程。")
        elif not await channel.load_channel(ChannelLoadMode.EXTERNAL_WAVEFORM, snapshot["asset"]["sha256"],
                                          snapshot["scenario_id"], {}, waveform_dir=staged_directory):
            raise RuntimeError("模拟驱动拒绝加载工程。")
        if run.stop.is_set():
            raise PlaybackStopRequested("加载过程中收到停止请求。")
        if not smu and (not await station.start_signaling() or (await station.get_ue_info()).get("connected") is not True):
            raise RuntimeError("模拟基站未确认连接。")
        if run.stop.is_set():
            raise PlaybackStopRequested("启动播放前已收到停止请求。")
        # 传导准备已核验四发二收的八路组合；OTA 探头是暗室输出映射，
        # 不能作为通信天线数。OTA 保留工程加载后的通信配置。
        if snapshot["asset"].get("kind") == "asc_manifest" and not await channel.set_mimo_config(4, 2):
            raise RuntimeError("模拟驱动拒绝传导通信配置。")
        playback_origin = asyncio.get_running_loop().time()
        if not await channel.start_emulation():
            raise RuntimeError("模拟驱动拒绝启动播放。")
        if smu:
            if not await _playing(channel, physical=False):
                raise RuntimeError("未确认模拟工程正在播放，未开启模拟小区。")
            if run.stop.is_set():
                raise PlaybackStopRequested("模拟小区开启前收到停止请求。")
            if not await station.start_signaling() or await station.get_cell_state() != CellState.CONNECTED:
                raise RuntimeError("模拟基站未确认接入。")
        yield playback_origin if smu else None
    finally:
        await _stop_devices(channel, station)


def _preparation_matches(fresh, saved):
    # 旧准备记录没有用于显示的源帧数。工程摘要、播放窗口、实际接线和校准仍须逐项相同。
    if (saved.get("asset") or {}).get("kind") == "standard_cdl" and "calibration_id" not in saved:
        # 旧记录按校准原文和每路接线复核，不要求当时尚不存在的选择编号。
        fresh = {k:v for k,v in fresh.items() if k != "calibration_id"}
        from app.services.road_test.cdl_chamber import mapping_key
        actual = mapping_key(fresh.get("probe_mapping"))
        if not actual or actual != mapping_key(saved.get("probe_mapping")):
            return False
        fresh = {**fresh, "probe_mapping": actual}
        saved = {**saved, "probe_mapping": actual}
    previous = saved.get("playback")
    current = fresh.get("playback")
    if isinstance(previous, dict) and isinstance(current, dict):
        display_only = {"source_frames"}
        # 旧模拟 OTA 只保存时间来源。resolve 已核实原包，下面仍严格比较摘要和播放窗口。
        if ((fresh.get("asset") or {}).get("mock_only") is True
                and current.get("package_sha256")
                and current.get("time_source") == "operator_constant_speed"):
            display_only.add("speed_m_s")
        fresh = {**fresh, "playback": {key: value for key, value in current.items()
                                      if key in previous or key not in display_only}}
    if "system_route_calibration" not in saved and "system_route_calibration" in fresh:
        fresh = {k: v for k, v in fresh.items() if k != "system_route_calibration"}
    if "operating_frequency_mhz" not in saved and fresh.get("operating_frequency_mhz") is not None:
        preset = saved.get("scenario_snapshot") or {}
        old_network = (preset.get("step_configuration") or {}).get("network_config") or {}
        previous_mhz = old_network.get("frequency_mhz")
        if previous_mhz is None:
            real = (saved.get("binding") or {}).get("real_preflight") or {}
            previous_hz = real.get("center_frequency_hz")
            previous_mhz = previous_hz / 1e6 if previous_hz else None
        if previous_mhz != fresh["operating_frequency_mhz"]:
            return False
        fresh = {k: v for k, v in fresh.items() if k != "operating_frequency_mhz"}
    # 测试用例参考信息仅作展示追溯，外部模板被编辑或删除不得阻断已冻结的传导执行。
    fresh = {k: v for k, v in fresh.items() if k not in ("network_test_case", "network_test_case_changes")}
    saved = {k: v for k, v in saved.items() if k not in ("network_test_case", "network_test_case_changes")}
    return fresh == saved


def _mock_project_guard(db, snapshot, hal):
    from app.api.road_test_conducted import Selection, resolve
    if error := _mock_only(hal):
        return error
    db.expire_all()
    selection = Selection.model_validate({k: snapshot.get(k) for k in Selection.model_fields})
    if not _preparation_matches(resolve(db, selection, verify_saved=True), snapshot):
        return "实验室绑定、传导拓扑或原工程已改变，请重新准备。"
    return None


def _real_guard(db, snapshot, hal):
    from app.api.road_test_conducted import Selection, resolve

    if not real_driver_pair(hal.drivers, saved_protocol(snapshot)):
        return "实际加载的基站和信道仿真器与本次真实执行不符。"
    db.expire_all()
    selection = Selection.model_validate({k: snapshot.get(k) for k in Selection.model_fields})
    if not _preparation_matches(resolve(db, selection, verify_saved=True), snapshot) or not _physical_setup_ready(snapshot):
        return "设备绑定、所选接线或执行准备依据已发生变化，请重新准备。"
    return None


def _physical_setup_ready(setup):
    if setup.get("diagnostic") is None:
        return calibrated_setup("conducted", setup)
    return diagnostic_measurement_setup("conducted", setup)


def _record_shutdown(db, row, ports, cell=None, station_only=False):
    status = dict(row.hardware_status or {})
    if cell is not None:
        status["controlled_cell"] = cell
    if ports is None:
        status["conducted_stop_confirmed"] = True
        previous_ports = status.pop("conducted_shutdown_ports", [])
        status["instrument_status"] = {
            "baseStation": f"指定小区 {status.get('controlled_cell')} 已回读关闭。",
            "channelEmulator": ("本次未操作信道仿真器。" if status.pop("conducted_station_only", False) else
                                (f"输出口 {previous_ports} 已逐口回读禁用，" if previous_ports else "") + "播放已停止，工程已卸载。")
        }
    else:
        status["instrument_status"] = {"baseStation": "本次小区尚未完成停止复核。",
                                       "channelEmulator": "尚未完成本次工程的停止复核。"}
        status["conducted_station_only"] = station_only
        if station_only:
            status["instrument_status"]["channelEmulator"] = "本次未操作信道仿真器。"
        status["conducted_stop_confirmed"] = False
        status["conducted_shutdown_ports"] = ports
    row.hardware_status = status
    key = str(row.id)
    db.commit()
    update_conducted_stop(key, ports is not None)


def _unsettled(db):
    return db.query(TestExecution).filter(
        TestExecution.mode == "conducted",
        TestExecution.hardware_status["conducted_shutdown_ports"].as_string().is_not(None),
    ).all()


def _recovery_guard(db, row, hal):
    setup = row.vrt_conducted_setup
    from app.models.lab_profile import LabProfile
    from app.services.base_station_binding import resolve_base_station_binding
    from app.services.channel_emulator_binding import resolve_channel_emulator_binding
    station_only = row.hardware_status.get("conducted_station_only") is True
    protocol = saved_protocol(setup)
    if (type(hal.drivers.get("baseStation")) is not station_class(protocol) if station_only
            else not real_driver_pair(hal.drivers, protocol)):
        return "设备驱动已变化，无法接管原设备。"
    if hal.drivers["baseStation"].conducted_cell != row.hardware_status.get("controlled_cell"):
        return "当前控制的小区与原执行不符。"
    lab = db.get(LabProfile, UUID(setup["lab_profile_id"]))
    if lab is None:
        return "原实验室绑定不可用。"
    binding = setup["binding"]
    if (resolve_base_station_binding(db, hal, lab).binding_digest != binding["real_preflight"]["base_station_binding_digest"]
            or (not station_only and resolve_channel_emulator_binding(db, hal, lab).binding_digest != binding["binding_digest"])):
        return "设备连接与原执行不一致，无法接管。"
    return None


async def _recover_stop(db, row):
    if positioner_refresh_busy():
        raise HTTPException(409, "设备正由其他测试占用。")
    token = try_acquire_unsafe_diagnostic("传导执行停止复核", recovery_execution_id=str(row.id))
    if not token:
        raise HTTPException(409, "设备正由其他操作占用。")
    try:
        station_only = row.hardware_status.get("conducted_station_only") is True
        async with instrument_test_lease("传导执行停止复核", recovery_execution_id=str(row.id), enable_monitoring=False, restore_f64_alignment=False,
                                         control_uxm=True, control_f64=not station_only,
                                         validate_before_remote=lambda hal: _recovery_guard(db, row, hal)):
            hal = get_hal_service()
            reason = _recovery_guard(db, row, hal)
            if reason:
                raise ValueError(reason)
            await _shutdown(hal.drivers["baseStation"], None if station_only else hal.drivers["channelEmulator"],
                            row.hardware_status["conducted_shutdown_ports"], expected_cell=row.hardware_status["controlled_cell"])
            _record_shutdown(db, row, None)
        executions.append_log(db, row.id, level="INFO", source="System",
                              message="已重新确认本次小区关闭；未操作信道仿真器。" if station_only else "已重新确认本次小区关闭、登记输出口禁用和工程卸载。")
    except Exception as exc:
        raise HTTPException(409, f"停止复核未完成：{exc}") from exc
    finally:
        release_unsafe_diagnostic(token)


async def _run(bind, key, snapshot, directory, duration, run, token):
    physical = snapshot["binding"]["execution_mode"] == "real"
    simulated_project = not physical and snapshot["binding"].get("simulated_device_project") is True
    try:
        with Session(bind) as db:
            try:
                async with AsyncExitStack() as resources:
                    partial = False
                    lte_run = physical and saved_protocol(snapshot) == "LTE"
                    if lte_run:
                        traffic = (snapshot.get("test_settings") or {}).get("traffic") or {}
                        if not diagnostic_measurement_setup("conducted", snapshot) or not instrument_downlink_only(traffic):
                            raise RuntimeError("真实 LTE 传导仅支持明确选择的 B41 两发两收诊断和 CMW500 仪表下行吞吐量。")
                    staged_directory = None
                    if not physical and not simulated_project:
                        staged_directory = resources.enter_context(TemporaryDirectory(prefix="vrt-waveforms-"))
                        _stage_waveforms(directory, snapshot["asset"]["links"], staged_directory)
                    validate = (lambda hal: _real_guard(db, snapshot, hal)) if physical else _mock_only
                    if simulated_project:
                        validate = lambda hal: _mock_project_guard(db, snapshot, hal)
                    if lte_run:
                        # 与 CMW 诊断序列相同：先在同一 HAL 锁内只读核对。F64 的仅连接/归还
                        # 不停止或卸载工程；CMW 的归还会自动停发，只能在初态合格后取得。
                        await resources.enter_async_context(hal_mutation_guard())
                        async with instrument_test_lease("核对传导诊断设备是否空闲", control_f64=True, control_uxm=False,
                                enable_monitoring=False, restore_f64_alignment=False, validate_before_remote=validate):
                            drivers = get_hal_service().drivers
                            channel_state = await drivers["channelEmulator"].read_playback_state()
                            if channel_state == "STOPPED":
                                raise RuntimeError("已有工程处于停止状态，请在 F64 关闭原工程后重试。")
                            if channel_state != "CLOSED":
                                raise RuntimeError("F64 正在播放或状态未知，未接管。")
                            station = drivers["baseStation"]
                            if not await station.connect() or await station.get_cell_state() != CellState.OFF:
                                raise RuntimeError("未确认 CMW500 小区已关闭，未接管。")
                    await resources.enter_async_context(instrument_test_lease(
                        "传导虚拟路测 " + key, control_f64=physical, control_uxm=physical,
                        enable_monitoring=False, restore_f64_alignment=False, validate_before_remote=validate))
                    hal = get_hal_service()
                    channel = hal.drivers["channelEmulator"]
                    station = hal.drivers["baseStation"]
                    if physical:
                        row = executions.get(db, key)
                        cell = station.conducted_cell

                        def verify_project():
                            asset = db.get(ChannelAsset, UUID(snapshot["asset"]["id"]), populate_existing=True)
                            if verify_channel_asset_smu_project_bytes(db, asset) != snapshot["asset"]["sha256"].lower():
                                raise RuntimeError("部署工程的当前文件摘要与冻结记录不一致。")
                        diagnostic = diagnostic_power(snapshot)
                        calibration = diagnostic or snapshot["binding"]["real_preflight"]["calibration"]

                        unmeasured_diagnostic = (lte_run and snapshot["binding"]["real_preflight"].get("diagnostic_power_policy") == "not_evaluated")

                        def verify_calibration(required_seconds=duration):
                            if unmeasured_diagnostic:
                                return
                            if diagnostic is not None:
                                if diagnostic.get("method") == "registered_port_measurements":
                                    from app.services.road_test.port_calibration import applicability
                                    current = applicability(db, UUID(diagnostic["id"]), diagnostic["scope"],
                                                            snapshot["port_mapping"], duration_s=required_seconds)
                                    if (not current["applicable"] or current["evidence_sha256"] != diagnostic["evidence_sha256"]
                                            or current["readings_sha256"] != diagnostic["readings_sha256"]):
                                        raise RuntimeError("本次复用的端口测量已撤销、到期或原件变化，停止设备。")
                                    return
                                check_still_valid(diagnostic, required_seconds)
                                return
                            for record_id in [calibration["id"], *calibration.get("source_report_ids", [])]:
                                current = db.get(VrtPortCalibration, UUID(record_id), populate_existing=True)
                                if current is None or current.revoked_at is not None:
                                    raise RuntimeError("本次采用的校准原件已撤销或无法核对，停止设备。")
                            remaining = datetime.fromisoformat(calibration["valid_until"]) - datetime.now(timezone.utc)
                            if remaining.total_seconds() <= required_seconds:
                                raise RuntimeError("本次校准的有效期无法覆盖剩余播放时间，停止设备。")

                        playback = hardware_playback(snapshot, station, channel, run.stop, verify_project, verify_calibration,
                                                     lambda ports, station_only=False: _record_shutdown(db, row, ports, cell, station_only))
                    else:
                        playback = _mock_playback(snapshot, staged_directory, station, channel, run)
                    try:
                        initial_settings = await resources.enter_async_context(playback)
                        clock = asyncio.get_running_loop()
                        start = clock.time()
                        if physical and snapshot.get("diagnostic") is not None:
                            initial_settings, start = initial_settings
                        elif simulated_project:
                            start = initial_settings
                        seen_windows = set()
                        def check_power_time():
                            if clock.time() >= start + duration:
                                raise PlaybackDeadlineReached("运行功率核查跨过播放截止。")
                        while not run.stop.is_set():
                            if (lte_run or simulated_project) and clock.time() >= start + duration:
                                break
                            if physical and unmeasured_diagnostic:
                                playing = await channel.read_playback_state() == "RUNNING"
                            elif physical:
                                verify_calibration(max(0, duration - (clock.time() - start)))
                                if diagnostic and diagnostic.get("method") == "direct_peak_bounds":
                                    latest = await recent_diagnostic_inputs(channel)
                                    row.hardware_status = {**row.hardware_status,
                                        "output_setting_readback_dbm":initial_settings,
                                        "latest_input_dbm":latest, "latest_input_sample_time_known":False,
                                        "latest_input_queried_at":datetime.now(timezone.utc).isoformat()}
                                    db.commit()  # 之后的峰值检查即使停机，也保留观察，不能用它替代检查。
                                args = (initial_settings,) if diagnostic and diagnostic.get("method") == "direct_peak_bounds" else ()
                                try:
                                    power = await check_running_power(station, channel, calibration, *args,
                                        **({"check_time":check_power_time} if lte_run else {}))
                                    if lte_run:
                                        check_power_time()
                                except (PlaybackDeadlineReached, F64PlaybackStopped) as boundary:
                                    if not lte_run or clock.time() < start + duration:
                                        raise
                                    if run.stop.is_set():
                                        break
                                    # 只认明确 STOPPED。缺测、超限、通信错误从不走此分支。
                                    if (not isinstance(boundary, F64PlaybackStopped)
                                            and await channel.read_playback_state() != "STOPPED"):
                                        raise RuntimeError("功率核查跨过截止，但未确认信道工程已停播。") from boundary
                                    if not _has_saved_diagnostic_window(db, row, seen_windows):
                                        raise RuntimeError("功率核查跨过截止，没有已保存的有效独立诊断窗口。") from boundary
                                    partial = True
                                    break
                                row.hardware_status = {**row.hardware_status, **power,
                                                       "output_average_read_at": datetime.now(timezone.utc).isoformat()}
                                db.commit()
                                if lte_run and clock.time() >= start + duration:
                                    break
                                playing = await channel.read_playback_state() == "RUNNING"
                                if lte_run and clock.time() >= start + duration and playing:
                                    break
                            else:
                                playing = await _playing(channel, physical=False)
                            if not playing:
                                raise RuntimeError("未取得信道仿真器的播放确认。")
                            if not run.ready.done():
                                if executions.start(db, key, expected_status=ExecutionStatus.INITIALIZING) is None:
                                    raise RuntimeError("执行状态已改变。")
                                executions.append_log(db, executions.get(db, key).id, level="INFO",
                                                      message="设备回读确认正在播放。" if physical else "模拟驱动已确认播放。", source="System")
                            elapsed = clock.time() - start
                            executions.update_runtime_status(db, key, elapsed_time_s=elapsed,
                                                             progress_percent=min(100, 100 * elapsed / duration))
                            if "playback" not in snapshot or elapsed <= duration:
                                if lte_run or simulated_project:
                                    if not run.ready.done():
                                        run.ready.set_result(None)
                                    complete = await _guard_lte_window(
                                        _sample(db, key, station, channel, elapsed, physical=physical,
                                                lte_basis=snapshot["test_settings"]["lte_window_subframes"],
                                                seen_windows=seen_windows,
                                                diagnostic_scope=calibration["scope"] if physical and unmeasured_diagnostic else None,
                                                playback_deadline=start + duration if simulated_project or snapshot.get("diagnostic") is not None else None),
                                        run.stop, start + duration, verify_calibration if physical else lambda _: None)
                                    if not complete:
                                        break
                                else:
                                    await _sample(db, key, station, channel, elapsed, physical=physical)
                            if not run.ready.done():
                                run.ready.set_result(None)
                            if lte_run or simulated_project:
                                elapsed = clock.time() - start
                            if elapsed >= duration or run.stop.is_set():
                                break
                            try:
                                await asyncio.wait_for(run.stop.wait(), min(1, duration - elapsed))
                            except asyncio.TimeoutError:
                                pass
                        if (lte_run or simulated_project) and not run.stop.is_set() and not seen_windows:
                            raise RuntimeError("播放结束，没有完成任何独立 LTE 吞吐窗口。")
                    except PlaybackStopRequested:
                        pass  # 设备清理在离开上下文时完成，随后保存停止状态。
                partial = partial and not run.stop.is_set()
                if partial and row.hardware_status.get("conducted_stop_confirmed") is not True:
                    raise RuntimeError("未确认设备安全停止，不能记录为部分完成。")
                finish = executions.stop if run.stop.is_set() or partial else executions.complete
                expected = ExecutionStatus.RUNNING if run.ready.done() else ExecutionStatus.INITIALIZING
                if finish(db, key, expected_status=expected, **({"partial_diagnostic":True} if partial else {})) is None:
                    raise RuntimeError("停止后执行记录已改变。")
            except (Exception, asyncio.CancelledError) as exc:
                db.rollback()
                reason = str(exc) or "服务结束，执行中断。"
                executions.fail(db, key, reason)
                if not run.ready.done():
                    run.ready.set_result(reason)
                return reason
            if not run.stop.is_set() and (snapshot.get("diagnostic") is None or simulated_project):
                from app.api.road_test import _archive_execution_report
                await _archive_execution_report(key, db)
    finally:
        if not run.ready.done():
            run.ready.set_result("播放未能启动，请查看执行错误。")
        release_unsafe_diagnostic(token)
        _active.pop(key, None)


async def control(db, row, action):
    key = str(row.id)
    run = _active.get(key)
    if action in ("pause", "resume", "complete"):
        raise HTTPException(409, "该虚拟路测不支持手动暂停、恢复或标记完成。")
    if action == "stop":
        if run:
            run.stop.set()
            error = await asyncio.shield(run.task)
            if error:
                raise HTTPException(409, error)
            return
        if "conducted_shutdown_ports" in (row.hardware_status or {}):
            from app.services.instrument_test_lease import await_completion_despite_cancellation
            outcome = await await_completion_despite_cancellation(_recover_stop(db, row))
            if outcome.error:
                raise outcome.error
            if outcome.delayed_cancellation:
                raise outcome.delayed_cancellation
            return
        if row.status == "idle" and executions.stop(db, key, expected_status=ExecutionStatus.IDLE):
            return
        if row.status == "stopped":
            return
        if row.status in ("initializing", "running", "paused"):
            executions.fail(db, key, "服务已失去此次执行的控制权，设备停止状态未知。")
        raise HTTPException(409, "当前执行没有可控制的播放任务。")
    if action != "start" or row.status != "idle" or run:
        raise HTTPException(409, "当前执行状态不允许启动。")
    if row.mode == "ota":
        from app.api.road_test_ota import Selection, resolve
        saved = row.vrt_ota_setup
    else:
        from app.api.road_test_conducted import Selection, resolve
        saved = row.vrt_conducted_setup
    if not isinstance(saved, dict):
        raise HTTPException(409, "请先保存本次所选模式的准备记录。")
    selected = {k: saved.get(k) for k in Selection.model_fields}
    if (row.mode == "ota" and (saved.get("asset") or {}).get("kind") == "standard_cdl"
            and not selected.get("calibration_id") and saved.get("calibration")):
        from app.services.road_test.cdl_chamber import mapping_key
        from app.services.road_test.scenario_reference import scenario_digest
        selected["calibration_id"] = scenario_digest([mapping_key(saved.get("probe_mapping")), saved["calibration"]])
    selected.update(scenario_id=row.scenario_id)
    if row.mode == "conducted":
        selected["topology_id"] = row.topology_id
    playback_files = {}
    try:
        selection = Selection.model_validate(selected)
    except ValidationError as exc:
        raise HTTPException(409, "保存的准备记录不完整，请重新准备。") from exc
    kwargs = {}
    if row.mode == "conducted":
        kwargs["verify_saved"] = True
    if row.mode == "ota" and (saved.get("asset") or {}).get("kind") == "standard_cdl":
        kwargs["generation_id"] = saved["asset"].get("generation_id")
        if not kwargs["generation_id"]:
            raise HTTPException(409, "标准 CDL 尚未生成，请重新准备。")
    fresh = resolve(db, selection, playback_files=playback_files, **kwargs)
    if not fresh["ready"] or not _preparation_matches(fresh, saved):
        raise HTTPException(409, "；".join(fresh["reasons"]) or "准备记录已变化，请重新保存。")
    physical = (fresh.get("binding") or {}).get("execution_mode") == "real"
    directory = playback_files.get("directory")
    if row.mode == "ota" and (physical or _unsettled(db)):
        raise HTTPException(409, "真实 OTA 仍待现场验收，或已有设备尚未确认安全停止。")
    if physical:
        protocol = saved_protocol(fresh)
        if protocol not in ("LTE", "5G_NR"):
            raise HTTPException(409, "本次设备回读仅支持 LTE 或 5G NR 下行场景。")
        if _unsettled(db):
            raise HTTPException(409, "仍有真实传导执行未确认停止，请先对原执行重试停止。")
        if not _physical_setup_ready(fresh) or not real_driver_pair(get_hal_service().drivers, protocol):
            raise HTTPException(409, "本次执行的准备记录或已加载的基站、信道仿真器与所选测试不匹配。")
    elif not (fresh["binding"]["execution_mode"] == "simulated" and (
        (fresh["asset"].get("mock_only") is True and directory)
        or (row.mode == "conducted" and fresh["binding"].get("simulated_device_project") is True))):
        raise HTTPException(409, "此次模拟执行需要明确绑定已核对文件的模拟专用资产。")
    duration = (saved.get("playback") or {}).get("duration_s", saved["scenario_snapshot"]["route"]["duration_s"])
    if not math.isfinite(duration) or duration <= 0:
        raise HTTPException(409, "场景缺少有效的路线时长。")
    reason = None if physical else _mock_only(get_hal_service())
    if reason or positioner_refresh_busy():
        raise HTTPException(409, reason or "仪器正由其他操作占用。")
    token = try_acquire_unsafe_diagnostic("传导虚拟路测 " + key)
    if not token:
        raise HTTPException(409, "仪器正由其他操作占用。")
    try:
        if executions._transition(db, key, ExecutionStatus.INITIALIZING, expected_status=ExecutionStatus.IDLE,
                                  log_message="正在启动真实传导播放。" if physical else "正在启动模拟传导播放。") is None:
            raise HTTPException(409, "执行状态已改变。")
        run = Playback(asyncio.get_running_loop().create_future())
        _active[key] = run
        run.task = asyncio.create_task(_run(db.get_bind(), key, fresh, directory, duration, run, token))
    except BaseException:
        release_unsafe_diagnostic(token)
        raise
    error = await asyncio.shield(run.ready)
    if error:
        raise HTTPException(409, error)


async def shutdown_conducted_runs():
    runs = list(_active.values())
    for run in runs:
        run.stop.set()
    await asyncio.gather(*(asyncio.shield(run.task) for run in runs))


def recover_conducted_runs(db):
    restore_conducted_stops([str(row.id) for row in _unsettled(db)])
    rows = db.query(TestExecution).filter(
        TestExecution.mode.in_(("conducted", "ota")),
        TestExecution.status.in_(("initializing", "running", "paused")),
    ).all()
    for row in rows:
        state = row.hardware_status or {}
        # 重启只能终止失去控制权的任务，不能凭数据库记录宣称设备已停止。
        row.hardware_status = {**state, "vrt_restart_recovery": {
            "previous_status": row.status,
            "recovered_at": datetime.now(timezone.utc).isoformat(),
            "device_stop_verified": state.get("conducted_stop_confirmed") is True,
        }}
        reason = ("服务曾中断，停止回读已保存，执行收尾未完成。"
                  if state.get("conducted_stop_confirmed") is True
                  else "服务曾中断，本次执行已结束，未取得设备停止回读。")
        executions.fail(db, str(row.id), reason)
