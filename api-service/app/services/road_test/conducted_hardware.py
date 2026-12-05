"""本次传导小区、工程与输出端口的设备控制。"""
import asyncio
import math
from contextlib import asynccontextmanager
from threading import Event

from app.hal.base_station import CellState
from app.hal.lte_earfcn import frequency_mhz_to_lte_dl_earfcn
from app.services.instrument_test_lease import await_completion_despite_cancellation


class PlaybackStopRequested(Exception):
    """操作人员要求停止，区别于设备通信中断。"""


async def _shutdown(station, channel, ports, *, expected_cell=None):
    failures = []

    async def confirm(label, operation):
        try:
            if await operation is not True:
                failures.append(label)
        except (Exception, asyncio.CancelledError) as exc:
            failures.append(f"{label}（{exc}）")

    if expected_cell is not None and station.conducted_cell != expected_cell:
        failures.append(f"原小区 {expected_cell} 的控制对象已变化，未能确认停发")
    else:
        await confirm("指定小区停发", station.stop_signaling())
        await confirm("指定小区关闭回读", station.ensure_safe_idle())
    for port in ports:
        await confirm(f"输出口 {port} 禁用回读", channel.set_conducted_output_enabled(port, False))
    if channel is not None:
        await confirm("播放停止", channel.stop_emulation())
    if channel is not None and not failures:
        await confirm("工程卸载", channel.close_conducted_project())
    if failures:
        raise RuntimeError("以下停止操作未确认：" + "、".join(failures))


async def _start_cell(station, channel, ports, stop, verify_calibration):
    cancelled = Event()
    attach = asyncio.create_task(station.start_conducted_signaling(cancelled))
    stopping = asyncio.create_task(stop.wait())
    try:
        while True:
            await asyncio.wait((attach, stopping), timeout=1, return_when=asyncio.FIRST_COMPLETED)
            if stop.is_set():
                raise PlaybackStopRequested("等待终端连接期间收到停止请求。")
            verify_calibration()
            if attach.done():
                return await attach
    except BaseException:
        # 已发出的 UXM 查询须结束后才能在同一会话停发。等待期间先切断独立的 F64 输出。
        cancelled.set()
        attach.cancel()
        failures = []
        for port in ports:
            try:
                if await channel.set_conducted_output_enabled(port, False) is not True:
                    failures.append(str(port))
            except Exception:
                failures.append(str(port))
        if failures:
            raise RuntimeError("等待终端中止，未确认关闭输出口 " + "、".join(failures))
        raise
    finally:
        for task in (attach, stopping):
            task.cancel()
        await asyncio.gather(attach, stopping, return_exceptions=True)


def _output_limits(calibration):
    limits = {}
    for path in calibration["ports"]:
        port = path["output_port"]
        limit = path["emulator_output_dbm"]
        if not math.isfinite(limit):
            raise RuntimeError("校准记录缺少有效的输出参考面读数。")
        limits[port] = min(limits.get(port, limit), limit)
    if len(limits) != 2:
        raise RuntimeError("校准记录未覆盖两个物理输出口。")
    return limits


async def _verify_output_settings(channel, calibration, ports, initial=None, check_time=None):
    if calibration.get("method") == "direct_peak_bounds":
        limits = _output_limits(calibration)
        if set(ports) != set(limits):
            raise RuntimeError("现场记录与两个输出口不一致。")
        current = {}
        reference = {p["output_port"]:p.get("verified_measurement_setting_dbm") for p in calibration["ports"]}
        for port in sorted(limits):
            if check_time:
                check_time()
            setting = await channel.read_conducted_output_setting(port)
            if type(setting) not in (int, float) or not math.isfinite(setting) or setting > limits[port]:
                raise RuntimeError(f"输出口 {port} 设置无有效回读或超过登记的输出峰值。")
            if reference[port] is not None and reference[port] != setting:
                raise RuntimeError(f"输出口 {port} 的设定与测峰值时留存的回读不符。")
            current[str(port)] = setting
        if initial is not None and initial != current:
            raise RuntimeError("运行中输出口的设定发生变化。")
        return current
    settings = {}
    for path in calibration["ports"]:
        port = path["output_port"]
        value = path.get("emulator_output_setting_dbm")
        if type(value) not in (float, int) or not math.isfinite(value):
            raise RuntimeError(f"输出口 {port} 缺少校准时的有效平均功率设置。")
        if port in settings and settings[port] != value:
            raise RuntimeError(f"输出口 {port} 各路径登记的平均功率设置不一致。")
        settings[port] = value
    if set(settings) != set(ports):
        raise RuntimeError("输出功率设置的校准记录与物理接线不一致。")
    for port in sorted(settings):
        if check_time:
            check_time()
        configured = await channel.read_conducted_output_setting(port)
        if configured != settings[port]:
            raise RuntimeError(f"输出口 {port} 的平均功率设置无法确认或与校准时不一致。")


async def _verify_station_point(station, scope):
    lte = "lte_rs_epre_dbm" in scope
    power = scope["lte_rs_epre_dbm"] if lte else scope["tx_power_dbm"]
    point = (await station.read_lte_conducted_working_point() if lte else
             await station.read_conducted_working_point())
    if point != (scope["center_frequency_hz"], scope["bandwidth_mhz"], power):
        raise RuntimeError("指定小区载频、带宽或功率设置与校准工作点不一致。")
    return point


async def verify_diagnostic_network(station, scope):
    point = await station.read_lte_conducted_network_point()
    if point != (scope["center_frequency_hz"], scope["bandwidth_mhz"]):
        raise RuntimeError("基站实际的 B41 时分双工载频、带宽或两发配置与本次诊断不符，不能采用该吞吐窗口。")
    return point


async def configure_idle_b41(station, channel, scope, *, mac_profile=None, station_binding=None, record_station=None,
                             network_only=False):
    """仅配置已关闭的小区；只读 F64，不加载工程、启用输出或启动信令。"""
    if await station.get_cell_state() != CellState.OFF:
        raise RuntimeError("未确认 CMW500 小区关闭，不修改配置。")
    if await channel.read_playback_state() not in ("CLOSED", "STOPPED"):
        raise RuntimeError("未确认 F64 空闲，不修改配置。")
    cell = station.conducted_cell
    if record_station:
        record_station("pending", cell)
    try:
        return await _write_idle_b41(station, scope, mac_profile, station_binding, network_only)
    except BaseException:
        outcome = await await_completion_despite_cancellation(_shutdown(station, None, (), expected_cell=cell))
        if outcome.error:
            if record_station:
                record_station("unconfirmed", cell)
            raise outcome.error
        if record_station:
            record_station("closed", cell)
        if outcome.delayed_cancellation:
            raise outcome.delayed_cancellation
        raise


def b41_cell_config(scope):
    mhz = scope["center_frequency_hz"] / 1e6
    return dict(band="B41", duplex="TDD", mimo_layers=2, frequency_mhz=mhz,
                  earfcn=frequency_mhz_to_lte_dl_earfcn("B41", mhz),
                  bandwidth_mhz=scope["bandwidth_mhz"], dl_power_dbm=scope["lte_rs_epre_dbm"])


async def _write_idle_b41(station, scope, mac_profile, station_binding, network_only):
    config = b41_cell_config(scope)
    if mac_profile is not None:
        from app.hal.base_station_mac_profile import require_frozen_mac_profile
        mac = require_frozen_mac_profile(mac_profile, expected_kind="lte_rmc", expected_rat="lte")
        if mac.profile.duplex != "tdd":
            raise RuntimeError("来源的帧结构不是本次 B41 的时分双工配置。")
        # 与现有 CMW 执行器相同：先确认两路内部接线，再配置与之匹配的传输模式。
        route = await station.apply_internal_lte_2x2_route(station_binding)
        if route.confirmed is not True:
            raise RuntimeError("未确认本次 CMW500 两路内部接线，不能配置传输模式。")
        config["lte_transmission_mode"] = mac.profile.transmission_mode
    configure = station.set_conducted_diagnostic_cell_config if network_only else station.set_cell_config
    if await configure(config) is not True:
        raise RuntimeError("CMW500 未确认用例的小区配置，未启动信令。")
    point = await (verify_diagnostic_network(station, scope) if network_only else _verify_station_point(station, scope))
    if mac_profile is not None:
        result = await station.configure_mac_throughput_test(mac)
        receipt = result.receipt
        if (not result.ok or receipt is None or receipt.confirmed is not True or receipt.simulated is not False
                or receipt.operation_succeeded is not True or receipt.profile_digest != mac.profile_digest):
            raise RuntimeError("CMW500 未回读确认本次调度和上下行帧结构，不启动信令。")
    if await station.get_cell_state() != CellState.OFF:
        raise RuntimeError("配置后未确认小区仍关闭，请核对仪器状态。")
    return point


async def recent_diagnostic_inputs(channel):
    # get_metrics 使用 User Reference §20.4.4.36 的最近结果。采样时间未知，绝不作保护峰值。
    metrics = (await channel.get_metrics()).metrics
    if isinstance(metrics, dict) and metrics.get("simulation_state") not in (None, "RUNNING"):
        # 综合监测逐口读取，没有单独的状态采样时刻；不能用之后的截止时间
        # 把这里已经观察到的停播解释为在截止时才发生。
        raise RuntimeError("运行功率监测已读到工程不在播放，无法确认停播时刻。")
    actual = (isinstance(metrics, dict) and metrics.get("simulation_state") == "RUNNING"
              and metrics.get("topology_source") == "readback" and
              sorted(metrics.get("active_input_ports") or []) == [1, 2])
    values = metrics.get("input_powers_dbm") if actual else None
    result = {}
    for port in (1, 2):
        v = values.get(port, values.get(str(port))) if isinstance(values, dict) else None
        result[str(port)] = v if type(v) in (int, float) and math.isfinite(v) else None
    return result


async def check_running_power(station, channel, calibration, initial=None, *, check_time=None):
    """最近的输出平均值超过校准时的峰值即中止；低于它不能重新证明峰值安全。"""
    scope = calibration["scope"]
    if check_time:
        check_time()
    await _verify_station_point(station, scope)
    # User Reference §20.4.4.6：同一输入口的平均电平 dBm 和峰均比 dB。
    # 两者相加为这次测量窗口内的峰值估计，仍按现场校准的不确定度预留余量。
    input_limits = {}
    for path in calibration["ports"]:
        port = path["input_port"]
        plane = path["emulator_input"]
        limit = plane["max_safe_input_dbm"] - plane["uncertainty_db"] - calibration["required_margin_db"]
        if calibration.get("method") == "direct_peak_bounds":
            limit = min(limit, plane["peak_bound_dbm"])
        input_limits[port] = min(input_limits.get(port, limit), limit)
    if len(input_limits) != (2 if "lte_rs_epre_dbm" in scope else 4):
        raise RuntimeError("校准记录未覆盖本次工程的全部物理输入口。")
    peaks = {}
    for port, limit in input_limits.items():
        if check_time:
            check_time()
        measurement = await channel.measure_input(port, measurement_time_s=0.5)
        if measurement is None:
            raise RuntimeError(f"输入口 {port} 的运行电平无法测量。")
        average, crest = measurement
        peak = average + crest
        if not math.isfinite(peak) or crest < 0 or peak > limit:
            raise RuntimeError(f"输入口 {port} 的峰值读数无效或安全余量不足。")
        peaks[str(port)] = peak
    limits = _output_limits(calibration)
    extra = {}
    if calibration.get("method") == "direct_peak_bounds":
        if initial is None:
            raise RuntimeError("启动前未冻结两路输出设定回读。")
        extra["output_setting_readback_dbm"] = await _verify_output_settings(channel, calibration, limits, initial, check_time)
    else:
        await _verify_output_settings(channel, calibration, limits, check_time=check_time)
    readings = {}
    for port, limit in limits.items():
        if check_time:
            check_time()
        value = (await channel.read_running_output_average_dbm(port, distinguish_stopped=True) if check_time
                 else await channel.read_running_output_average_dbm(port))
        if value is None or not math.isfinite(value) or value > limit:
            raise RuntimeError(f"输出口 {port} 的运行平均功率缺测或超过现场校准的输出电平。")
        readings[str(port)] = value
    return {"running_output_average_dbm": readings, "running_input_window_peak_dbm": peaks, **extra}


@asynccontextmanager
async def hardware_playback(setup, station, channel, stop, verify_project, verify_calibration, record_ports=None):
    preflight = setup["binding"]["real_preflight"]
    unmeasured_diagnostic = setup.get("diagnostic") is not None and preflight.get("diagnostic_power_policy") == "not_evaluated"
    calibration = preflight["calibration" if unmeasured_diagnostic or setup.get("diagnostic") is None else "diagnostic_power"]
    if not unmeasured_diagnostic and calibration["applicable"] is not True:
        raise RuntimeError("本次工作点缺少适用的逐路校准。")
    scope = calibration["scope"]
    lte = "lte_rs_epre_dbm" in scope
    paths = setup["port_mapping"]
    inputs = {path["input_port"] for path in paths}
    outputs = {path["output_port"] for path in paths}
    owned_ports = []
    cell = station.conducted_cell
    def check_stop():
        if stop.is_set():
            raise PlaybackStopRequested("已请求停止本次传导执行。")

    check_stop()
    if await station.get_cell_state() != CellState.OFF:
        raise RuntimeError("本次基站小区尚未确认关闭。")
    if not (lte and setup.get("diagnostic") is not None):
        await _verify_station_point(station, scope)
    verify_project()
    path = setup["asset"]["instrument_path"]
    if any(ord(ch) < 32 or ch in ';"' for ch in path):
        raise RuntimeError("工程路径含有设备文件参数不能使用的字符。")
    diagnostic_config = lte and setup.get("diagnostic") is not None
    if await channel.read_playback_state() not in (("CLOSED",) if diagnostic_config else ("CLOSED", "STOPPED")):
        raise RuntimeError("信道仿真器已有播放或状态未知，拒绝接管。")
    if diagnostic_config:
        check_stop()
        verify_calibration()
        await configure_idle_b41(station, channel, scope, mac_profile=setup.get("diagnostic_mac_profile"),
                                 network_only=unmeasured_diagnostic,
                                 station_binding=preflight.get("lte_station"),
                                 record_station=(lambda state, _: record_ports(None if state == "closed" else [], True))
                                 if record_ports else None)
    owns_channel = not diagnostic_config
    if record_ports and owns_channel:
        record_ports([])
    try:
        if diagnostic_config:
            check_stop()
        if lte:
            if len(inputs) != 2 or len(outputs) != 2 or len(paths) != 4:
                raise RuntimeError("当前接线不完整，不能启动两发两收 LTE 工程。")
            if not setup.get("diagnostic_mac_profile"):
                route = await station.apply_internal_lte_2x2_route(preflight["lte_station"])
                if route.confirmed is not True:
                    raise RuntimeError("CMW500 两路输出的实际连接未获确认。")
        if not owns_channel:
            if await channel.read_playback_state() != "CLOSED":
                raise RuntimeError("信道仿真器已有工程或状态未知，未接管。")
            check_stop()
            if record_ports:
                record_ports([])
            owns_channel = True
        if not await channel.load_local_scenario(path):
            raise RuntimeError("信道仿真器拒绝加载本次工程。")
        verify_project()
        state = await channel.get_channel_state()
        if (state.get("simulation_state") != "STOPPED" or state.get("topology_source") != "readback"
                or set(state.get("active_input_ports") or ()) != inputs
                or set(state.get("active_output_ports") or ()) != outputs or state.get("active_channels") != (4 if lte else 8)):
            raise RuntimeError("工程加载后未确认停止或物理端口与通路映射不一致。")
        owned_ports = sorted(outputs)
        if record_ports:
            record_ports(owned_ports)
        points = await channel.read_conducted_group_working_points()
        f64_bw = scope["f64_bandwidth_mhz"] if lte else scope["bandwidth_mhz"]
        if not points or f64_bw < scope["bandwidth_mhz"] or any(point != (scope["center_frequency_hz"] / 1e6, f64_bw) for point in points):
            raise RuntimeError("信道组的实际载频或带宽与本次工程不一致。")
        initial_settings = None
        if not unmeasured_diagnostic:
            limits = _output_limits(calibration)
            if set(limits) != outputs:
                raise RuntimeError("输出参考面登记与物理接线不一致。")
            initial_settings = await _verify_output_settings(channel, calibration, owned_ports)
        if unmeasured_diagnostic:
            await verify_diagnostic_network(station, scope)
        elif lte:
            await _verify_station_point(station, scope)
        for port in owned_ports:
            check_stop()
            verify_calibration()
            if not await channel.set_conducted_output_enabled(port, True):
                raise RuntimeError(f"无法确认输出口 {port} 启用。")
        check_stop()
        verify_calibration()
        # 在启动请求前取保守时钟，接入占用的时间不能另算成可播放时间。
        playback_origin = asyncio.get_running_loop().time()
        if not await channel.start_emulation():
            raise RuntimeError("设备未确认开始播放。")
        check_stop()
        if await channel.read_playback_state() != "RUNNING":
            raise RuntimeError("信道仿真器尚未回读正在播放。")
        check_stop()
        verify_calibration()
        diagnostic = lte and setup.get("diagnostic") is not None
        def verify_attach():
            verify_calibration()
            if diagnostic and asyncio.get_running_loop().time() >= playback_origin + setup["playback"]["duration_s"]:
                raise RuntimeError("等待终端接入已达到本次播放截止时间。")
        if not await _start_cell(station, channel, owned_ports, stop, verify_attach) or await station.get_cell_state() != CellState.CONNECTED:
            raise RuntimeError("指定小区未确认终端连接。")
        yield (initial_settings, playback_origin) if diagnostic else initial_settings
    finally:
        outcome = await await_completion_despite_cancellation(_shutdown(station, channel if owns_channel else None, owned_ports, expected_cell=cell))
        if outcome.error:
            raise outcome.error
        if record_ports:
            record_ports(None)
        if outcome.delayed_cancellation:
            raise outcome.delayed_cancellation
