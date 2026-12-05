"""离线回放 case-runner 的两份用例及其独立测量窗，不打开仪器连接。"""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db
from app.main import app


from tests.vrt_cmw_history_fixture import seed_source


@pytest.mark.parametrize("which", ["profile","digest","missing"])
def test_network_source_uses_the_profile_actually_passed_to_cmw(which):
    from app.hal.base_station_mac_profile import FrozenMacTestProfile
    from tests.test_p2_54_mac_profile_schema import _lte_profile
    from app.services.road_test.cmw_network_source import sources
    with _TestingSessionLocal() as db:
        row=seed_source(db)
        cfg=deepcopy(row.config); data=deepcopy(row.measurements)
        applied=FrozenMacTestProfile.freeze(_lte_profile(duplex="tdd",uldl_configuration=2,special_subframe=4,rmc_version=1))
        req=cfg["base_station_adapter_profile_freeze"]["compatibility"]["requirements"]
        if which=="missing":
            req.pop("mac_profile")
        else:
            req["mac_profile"]=applied.model_dump(mode="json")
        if which=="profile":
            data["phases"]["measure"]["sampling"]["mac_profile_digest"]=applied.profile_digest
        row.config=cfg; row.measurements=data; db.commit()
        results=sources(db,row.id)
        if which=="profile":
            assert len(results)==1 and results[0].special_subframe==4
        else:
            assert not results or results[0]._mac is None


@pytest.mark.asyncio
@pytest.mark.parametrize("initial,channel_state,final", [("OFF","CLOSED","ON"),("ON","CLOSED","ON"),("OFF","RUNNING","ON"),("OFF","STOPPED","ON")])
async def test_idle_configuration_cleans_only_the_station_it_started_to_change(initial,channel_state,final):
    from unittest.mock import AsyncMock
    from app.hal.base_station import CellState
    from app.services.road_test.conducted_hardware import configure_idle_b41
    station=AsyncMock(); channel=AsyncMock()
    station.conducted_cell="PCC"
    station.get_cell_state.side_effect=[getattr(CellState,initial),getattr(CellState,final)]
    station.set_cell_config.return_value=True
    station.read_lte_conducted_working_point.return_value=(2565000000,20,-60)
    station.stop_signaling.return_value=True; station.ensure_safe_idle.return_value=True
    channel.read_playback_state.return_value=channel_state
    with pytest.raises(RuntimeError):
        await configure_idle_b41(station,channel,{"center_frequency_hz":2565000000,"bandwidth_mhz":20,"lte_rs_epre_dbm":-60})
    if initial=="OFF" and channel_state in ("CLOSED","STOPPED"):
        station.stop_signaling.assert_awaited_once(); station.ensure_safe_idle.assert_awaited_once()
    else:
        station.set_cell_config.assert_not_awaited(); station.stop_signaling.assert_not_awaited()
    channel.stop_emulation.assert_not_awaited(); channel.close_conducted_project.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("end_state,expired", [("STOPPED", False), ("RUNNING", True)])
async def test_crossing_playback_end_does_not_publish_cmw_reading(monkeypatch, end_state, expired):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from app.hal.base_station import CellState
    from app.services.road_test import conducted_runner as runner
    from tests.test_p1_74_cmw_ebler_subframes import _WindowDriver, _no_sleep
    driver = _WindowDriver(states=["OFF","RUN","RUN","RDY","OFF"])
    driver.get_cell_state = AsyncMock(return_value=CellState.CONNECTED)
    monkeypatch.setattr("app.hal.cmw500_base_station.asyncio.sleep", _no_sleep)
    record = Mock()
    monkeypatch.setattr(runner.executions, "record_observation", record)
    from types import SimpleNamespace
    channel = SimpleNamespace(read_playback_state=AsyncMock(return_value=end_state))
    seen = set()
    with pytest.raises(RuntimeError, match="播放"):
        await runner._sample(None, "run", driver, channel, 0.1, physical=True, lte_basis=5000, seen_windows=seen,
                             playback_deadline=asyncio.get_running_loop().time()+(-1 if expired else 30))
    assert not seen and not record.called
    if expired:
        channel.read_playback_state.assert_not_awaited()


def test_lists_verified_snapshot_and_rejects_simulated_history():
    with _TestingSessionLocal() as db:
        row = seed_source(db)
        key = str(row.id)
        with TestClient(app, raise_server_exceptions=True) as client:
            response = client.get("/api/v1/road-test/cmw-lte-network-sources")
            assert response.status_code == 200
            item, = response.json()
            assert [item.get(k) for k in ("lte_transmission_mode","uldl_configuration","special_subframe","rmc_version")] == ["TM3",1,1,1]
            assert item["test_case_id"] == row.config["source_test_case_id"] and item["execution_id"] == key
            assert item["settings"] == {"expected_network":"LTE","band":"B41","center_frequency_mhz":2565,
                "bandwidth_mhz":20,"lte_rs_epre_dbm":-50,"lte_window_subframes":5000}
            measurements = deepcopy(row.measurements)
            measurements["dut_attach"]["simulated"] = True
            row.measurements = measurements; db.commit()
            assert client.get("/api/v1/road-test/cmw-lte-network-sources").json() == []


def test_prepare_rechecks_source_and_distinguishes_edit_from_original():
    with _TestingSessionLocal() as db, TestClient(app) as client:
        row = seed_source(db)
        settings = dict(source_execution_id=str(row.id), expected_network="LTE", band="B41",
            bandwidth_mhz=20, center_frequency_mhz=2565, lte_rs_epre_dbm=-52,lte_window_subframes=5000,
            traffic={"type":"cmw_dl_throughput","direction":"DL"})
        body = dict(scenario_id="highway-high-speed-001", diagnostic={},test_settings=settings)
        response = client.post("/api/v1/road-test/conducted/prepare", json=body)
        assert response.status_code == 200
        preview = response.json()
        assert not preview["ready"]
        assert preview["diagnostic_mac_profile"]["profile"]["uldl_configuration"] == 1
        assert preview["network_source"]["settings"]["lte_rs_epre_dbm"] == -50
        assert preview["network_source_changes"] == {"lte_rs_epre_dbm":{"original":-50,"effective":-52}}
        row.status = "failed"; db.commit()
        assert any("来源执行" in r for r in client.post("/api/v1/road-test/conducted/prepare",json=body).json()["reasons"])
        settings["traffic"] = {"type":"ftp","direction":"DL","data_rate_mbps":80}
        assert any("FTP" in r for r in client.post("/api/v1/road-test/conducted/prepare",json=body).json()["reasons"])


def test_diagnostic_cmw_readback_uses_effective_lte_and_stays_out_of_kpis(monkeypatch):
    from app.hal.cmw500_base_station import RealCmw500Driver
    from app.hal.propsim_f64 import RealPropsimF64Driver
    from app.hal.base_station import ThroughputMetrics
    from app.services.instrument_hal_service import get_hal_service
    from app.services.road_test.measurement_evidence import throughput_summary, saved_protocol
    from app.services.road_test.vrt_execution_service import vrt_execution_service as service
    from app.schemas.road_test.execution import TestMode
    from types import SimpleNamespace
    from datetime import datetime, timezone
    station = object.__new__(RealCmw500Driver)
    monkeypatch.setitem(get_hal_service().drivers,"baseStation",station)
    monkeypatch.setitem(get_hal_service().drivers,"channelEmulator",object.__new__(RealPropsimF64Driver))
    setup = dict(scenario_snapshot={"network":{"type":"5G_NR"}},ready=True,diagnostic={},
        binding={"execution_mode":"real","real_preflight":{"diagnostic_power":{"applicable":True}}},
        test_settings={"expected_network":"LTE","lte_window_subframes":5000,"traffic":{"type":"cmw_dl_throughput","direction":"DL"}})
    assert saved_protocol(setup) == "LTE"
    with _TestingSessionLocal() as db:
        row = service.create(db,mode=TestMode.CONDUCTED,scenario_id="highway-high-speed-001",conducted_setup=setup)
        service.start(db,str(row.id))
        rates = ThroughputMetrics(dl_throughput_mbps=18.736,throughput_scope="pcell",kpi_valid={"dl_throughput":True})
        window = SimpleNamespace(window_id="fresh",completed_at=datetime.now(timezone.utc),metrics=rates,
            trust=SimpleNamespace(formally_confirmed=True,simulated=False,request=SimpleNamespace(statistical_basis_subframes=5000)))
        item = service.record_observation(db,str(row.id),metric="dl_throughput_mbps",value=18.736,time_s=1,driver=station,
                                          measurement_window=window,throughput_readback=rates)
        assert (item.provenance,item.unit,item.window_id,item.throughput_scope)==("diagnostic_measured","Mbps","fresh","pcell")
        assert not throughput_summary([item.model_dump()])
