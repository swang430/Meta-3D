"""运行现有传导执行器；两个设备均为内存替身，未创建任何网络会话。"""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

from app.hal.base_station import CellState, MockBaseStation
from app.hal.channel_emulator import MockChannelEmulator
from app.schemas.road_test.execution import TestMode
from app.services.road_test import conducted_runner as runner
from tests.test_p1_74_cmw_ebler_subframes import _WindowDriver, _no_sleep


async def exercise(db, setup, monkeypatch):
    station, channel = Mock(spec=MockBaseStation), Mock(spec=MockChannelEmulator)
    station.conducted_cell = "离线小区"
    station.connect = AsyncMock(return_value=True)
    station.get_cell_state = AsyncMock(side_effect=[CellState.OFF]*4 + [CellState.CONNECTED]*2)
    station.read_lte_conducted_working_point = AsyncMock(side_effect=AssertionError("诊断不应读取功率"))
    station.read_lte_conducted_network_point = AsyncMock(return_value=(2565000000,20))
    station.apply_internal_lte_2x2_route = AsyncMock(return_value=SimpleNamespace(confirmed=True))
    station.set_cell_config = AsyncMock(return_value=True)
    station.set_conducted_diagnostic_cell_config = AsyncMock(return_value=True)
    station.configure_mac_throughput_test = AsyncMock(side_effect=lambda mac: SimpleNamespace(ok=True,
        receipt=SimpleNamespace(confirmed=True,simulated=False,operation_succeeded=True,profile_digest=mac.profile_digest)))
    station.start_conducted_signaling = AsyncMock(return_value=True)
    station.stop_signaling = AsyncMock(return_value=True)
    station.ensure_safe_idle = AsyncMock(return_value=True)
    # 统计事务仍由真实实现拼装；下层仅按测试字典回复，不建 socket。
    wire = _WindowDriver(states=["OFF","RUN","RUN","RDY","OFF"],subframes_readback=1000,
                         absolute="0,900,100,1000,123456.5,120000,125000,0,1000,15")
    station.measure_base_station_window = wire.measure_base_station_window
    monkeypatch.setattr("app.hal.cmw500_base_station.asyncio.sleep",_no_sleep)
    channel.read_playback_state = AsyncMock(side_effect=["CLOSED"]*4+["RUNNING","RUNNING","RUNNING"])
    channel.get_channel_state = AsyncMock(return_value=dict(simulation_state="STOPPED",topology_source="readback",
        active_input_ports=[1,2],active_output_ports=[1,2],active_channels=4))
    channel.get_metrics = AsyncMock(return_value=SimpleNamespace(metrics={}))
    channel.read_conducted_group_working_points = AsyncMock(return_value=[(2565,100)])
    channel.read_conducted_output_setting = AsyncMock(return_value=-20)
    channel.read_running_output_average_dbm = AsyncMock(return_value=-30)
    channel.measure_input = AsyncMock(return_value=(-22,3))
    for method in ("load_local_scenario","set_conducted_output_enabled","start_emulation","stop_emulation","close_conducted_project"):
        setattr(channel,method,AsyncMock(return_value=True))
    lease_controls = []
    @asynccontextmanager
    async def offline_lease(*args,**kwargs):
        lease_controls.append((kwargs["control_f64"],kwargs["control_uxm"]))
        yield
    monkeypatch.setattr(runner,"instrument_test_lease",offline_lease)
    monkeypatch.setattr(runner,"get_hal_service",lambda: SimpleNamespace(drivers={"baseStation":station,"channelEmulator":channel}))
    monkeypatch.setattr(runner,"verify_channel_asset_smu_project_bytes",lambda *_: setup["asset"]["sha256"])
    run = runner.Playback(asyncio.get_running_loop().create_future())
    record = runner.executions.record_observation
    loop = asyncio.get_running_loop()
    time_before_window = loop.time
    def record_then_expire(*args,**kwargs):
        item = record(*args,**kwargs)
        if item.window_id or (item.metric == "dl_throughput_mbps" and item.value is not None):
            monkeypatch.setattr(loop, "time", lambda: time_before_window() + setup["playback"]["duration_s"])
        return item
    monkeypatch.setattr(runner.executions,"record_observation",record_then_expire)
    waited = AsyncMock(wraps=asyncio.wait_for)
    monkeypatch.setattr(runner.asyncio, "wait_for", waited)
    row = runner.executions.create(db,mode=TestMode.CONDUCTED,scenario_id=setup["scenario_id"],conducted_setup=setup)
    row.status = "initializing"; db.commit()
    await runner._run(db.get_bind(),str(row.id),setup,None,setup["playback"]["duration_s"],run,"offline")
    db.refresh(row)
    assert lease_controls == [(True,False),(True,True)]
    assert row.status == "completed", row.error_message
    waited.assert_not_awaited()
    assert channel.read_playback_state.await_count == 7
    monkeypatch.setattr(loop, "time", time_before_window)
    assert row.hardware_status["conducted_stop_confirmed"] and not row.validation_pass
    samples = [s.observation for s in runner.executions.query_kpi_samples(db,str(row.id))]
    item, = [s for s in samples if s["metric"] == "dl_throughput_mbps"]
    assert item["provenance"] == "simulated" and item["value"] > 0 and item["source_frame_time_s"] is None
    assert station.set_conducted_diagnostic_cell_config.await_args.args[0]["lte_transmission_mode"] == "TM3"
    assert channel.set_conducted_output_enabled.await_args_list == [call(1,True),call(2,True),call(1,False),call(2,False)]
    channel.close_conducted_project.assert_awaited_once()
    # 即使将旧正式快照或错误业务目标直接交给运行器，也不得取得可自动停发的设备租约。
    for overrides in ({"diagnostic":None},{"test_settings":{**setup["test_settings"],"traffic":{"type":"FTP","direction":"DL"}}}):
        unsafe = {**setup, **overrides}
        blocked = runner.executions.create(db,mode=TestMode.CONDUCTED,scenario_id=setup["scenario_id"],conducted_setup=unsafe)
        blocked.status = "initializing"; db.commit()
        attempt = runner.Playback(loop.create_future())
        error = await runner._run(db.get_bind(),str(blocked.id),unsafe,None,setup["playback"]["duration_s"],attempt,"offline")
        assert "诊断" in error and len(lease_controls) == 2
    for occupied in ("STOPPED","RUNNING"):
        channel.read_playback_state.side_effect = [occupied]
        blocked = runner.executions.create(db,mode=TestMode.CONDUCTED,scenario_id=setup["scenario_id"],conducted_setup=setup)
        blocked.status = "initializing"; db.commit()
        attempt = runner.Playback(asyncio.get_running_loop().create_future())
        error = await runner._run(db.get_bind(),str(blocked.id),setup,None,setup["playback"]["duration_s"],attempt,"offline")
        assert ("关闭原工程" if occupied=="STOPPED" else "未接管") in error
        assert lease_controls[-1] == (True,False)
        station.connect.assert_awaited_once()
        channel.stop_emulation.assert_awaited_once()
        channel.close_conducted_project.assert_awaited_once()
    # 停止请求在本次最后一次 CLOSED 回读期间到达，仍未接管 F64。
    attempt = runner.Playback(asyncio.get_running_loop().create_future())
    reads = 0
    async def stop_at_last_read():
        nonlocal reads
        reads += 1
        if reads == 4:
            attempt.stop.set()
        return "CLOSED"
    channel.read_playback_state.side_effect = stop_at_last_read
    station.get_cell_state.side_effect = [CellState.OFF]*4
    cancelled = runner.executions.create(db,mode=TestMode.CONDUCTED,scenario_id=setup["scenario_id"],conducted_setup=setup)
    cancelled.status = "initializing"; db.commit()
    await runner._run(db.get_bind(),str(cancelled.id),setup,None,setup["playback"]["duration_s"],attempt,"offline")
    db.refresh(cancelled)
    assert reads == 4 and cancelled.status == "stopped"
    channel.load_local_scenario.assert_awaited_once()  # 仅之前成功的运行加载过
    channel.stop_emulation.assert_awaited_once()
    channel.close_conducted_project.assert_awaited_once()
    assert station.stop_signaling.await_count == station.ensure_safe_idle.await_count == 2
    assert "未操作" in cancelled.hardware_status["instrument_status"]["channelEmulator"]
    channel.measure_input.assert_not_awaited()
    channel.read_running_output_average_dbm.assert_not_awaited()
    channel.read_conducted_output_setting.assert_not_awaited()
