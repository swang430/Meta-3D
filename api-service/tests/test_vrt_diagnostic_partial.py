"""隔离验证终态；设备与时钟均为替身，样本为显式构造的数据库夹具。"""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.hal.base_station import CellState
from app.models.road_test import VrtKpiSample
from app.schemas.road_test import TestMode
from app.services.road_test import conducted_runner as runner
from tests.test_road_test_executions import _isolated_db, _TestingSessionLocal
from tests.test_b41_auto_power import record
from app.services.road_test.conducted_diagnostic import direct_power


@pytest.mark.asyncio
@pytest.mark.parametrize("fault,status,result", [
    ("boundary","stopped","partial"), ("zero","failed",None), ("unknown","failed",None),
    ("early","failed",None), ("excess","failed",None), ("missing","failed",None),
    ("cleanup","failed",None), ("operator","stopped",None), ("simulated","failed",None),
    ("output_stopped","stopped","partial"), ("output_early","failed",None),
    ("monitor_early","failed",None),
])
async def test_power_round_crosses_deadline(tmp_path, monkeypatch, fault,status,result):
    scope, mapping = record(tmp_path,monkeypatch)
    power = direct_power(scope,mapping,60)
    setup = dict(ready=True,diagnostic={},binding={"execution_mode":"real",
        "real_preflight":{"diagnostic_power":power}},asset={},test_settings={"expected_network":"LTE",
        "lte_window_subframes":1000,"traffic":{"type":"cmw_dl_throughput","direction":"DL"}})
    station, channel = AsyncMock(), AsyncMock()
    station.conducted_cell = "PCC"
    station.get_cell_state.return_value = CellState.OFF
    station.read_lte_conducted_working_point.return_value = (2565000000,20,-15)
    channel.read_conducted_output_setting.return_value = -17
    channel.read_running_output_average_dbm.return_value = -30
    states = ["CLOSED","RUNNING"]
    if fault == "early":
        states.append("STOPPED")
    elif fault == "unknown":
        states.append(None)
    else:
        states.append("STOPPED")
    channel.read_playback_state.side_effect = states
    channel.get_metrics.return_value = SimpleNamespace(metrics={})
    if fault=="monitor_early":
        channel.get_metrics.side_effect = [SimpleNamespace(metrics={}),SimpleNamespace(metrics={"simulation_state":"STOPPED"})]
    loop = asyncio.get_running_loop()
    run = runner.Playback(loop.create_future())
    baseline = loop.time
    offset = 0
    monkeypatch.setattr(loop, "time", lambda: baseline()+offset)
    inputs = []
    async def measure(port, **kwargs):
        nonlocal offset
        inputs.append(port)
        if len(inputs)==3:
            if fault not in ("early","output_stopped","output_early"):
                offset=120
            if fault=="operator":
                run.stop.set()
            if fault=="missing":
                return None
            if fault=="excess":
                return (1000,3)
        return (-22,3)
    channel.measure_input.side_effect = measure
    if fault.startswith("output_"):
        from app.hal.propsim_f64 import F64PlaybackStopped
        async def output(port, *, distinguish_stopped):
            nonlocal offset
            assert distinguish_stopped
            if len(inputs)>2:
                if fault=="output_stopped":
                    offset=120
                raise F64PlaybackStopped("设备停播")
            return -30
        channel.read_running_output_average_dbm.side_effect=output
    @asynccontextmanager
    async def lease(*args,**kwargs):
        yield
    @asynccontextmanager
    async def playback(snapshot,station,channel,stop,project,calibrate,shutdown):
        shutdown([1,2])
        try:
            yield {"1":-17,"2":-17},loop.time()
        finally:
            if fault=="cleanup":
                raise RuntimeError("停机回读未确认")
            shutdown(None)
    monkeypatch.setattr(runner,"hardware_playback",playback)
    monkeypatch.setattr(runner,"instrument_test_lease",lease)
    monkeypatch.setattr(runner,"get_hal_service",lambda:SimpleNamespace(drivers={"baseStation":station,"channelEmulator":channel}))
    async def sample(db,key,station,channel,elapsed,*,seen_windows,**_):
        if fault!="zero":
            from uuid import UUID
            seen_windows.add("first-window")
            db.add(VrtKpiSample(execution_id=UUID(key),time_s=1,observation={
                "metric":"dl_throughput_mbps","window_id":"first-window","value":12.3,"throughput_scope":"pcell",
                "provenance":"simulated" if fault=="simulated" else "diagnostic_measured"}))
            db.commit()
    monkeypatch.setattr(runner,"_sample",sample)
    with _TestingSessionLocal() as db:
        row = runner.executions.create(db,mode=TestMode.CONDUCTED,scenario_id="fixture",conducted_setup=setup)
        key=str(row.id)
        row.status="initializing";db.commit()
        await runner._run(db.get_bind(),key,setup,None,60,run,"offline")
        db.refresh(row)
        try:
            assert row.status==status, row.error_message
            assert runner.executions.to_test_status(row).diagnostic_result==result
            assert runner.executions.to_summary(row,"fixture").diagnostic_result==result
            assert runner.executions.to_test_execution(row).diagnostic_result==result
            assert runner.executions.to_test_status(row).conducted_stop_pending==(fault=="cleanup")
            if fault=="boundary":
                assert inputs==[1,2,1]  # 截止后没有开始第二口测量
                assert len(runner.executions.query_kpi_samples(db,key))==1
        finally:
            if fault=="cleanup":
                runner._record_shutdown(db,row,None)
