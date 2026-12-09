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


def test_direct_lte_configuration_works_without_any_historical_execution():
    """零历史执行记录时，直接填写 LTE 传输模式与 TDD 帧结构即可构筑并冻结 diagnostic_mac_profile。"""
    with _TestingSessionLocal() as db, TestClient(app) as client:
        # 1. 缺少必需参数时，明确提示缺项，不再要求选择“已跑通的历史执行”。
        incomplete = dict(
            scenario_id="highway-high-speed-001",
            diagnostic={},
            test_settings=dict(
                expected_network="LTE",
                band="B41",
                bandwidth_mhz=20,
                center_frequency_mhz=2565,
                lte_rs_epre_dbm=-60,
                lte_window_subframes=1000,
                traffic={"type": "cmw_dl_throughput", "direction": "DL"},
            ),
        )
        res_missing = client.post("/api/v1/road-test/conducted/prepare", json=incomplete)
        assert res_missing.status_code == 200
        body_missing = res_missing.json()
        assert not body_missing["ready"]
        assert body_missing.get("diagnostic_mac_profile") is None
        assert any("传输模式" in r for r in body_missing["reasons"])
        assert any("上下行子帧配置" in r for r in body_missing["reasons"])
        assert any("特殊子帧配置" in r for r in body_missing["reasons"])
        assert any("参考测量信道版本" in r for r in body_missing["reasons"])
        assert all("已跑通" not in r for r in body_missing["reasons"])

        # 2. 补齐全部参数后，无需任何历史成功记录即可冻结 diagnostic_mac_profile。
        direct = dict(
            scenario_id="highway-high-speed-001",
            diagnostic={},
            test_settings=dict(
                expected_network="LTE",
                band="B41",
                bandwidth_mhz=20,
                center_frequency_mhz=2565,
                lte_rs_epre_dbm=-60,
                lte_window_subframes=1000,
                lte_transmission_mode="TM3",
                lte_uldl_configuration=2,
                lte_special_subframe=7,
                lte_rmc_version=1,
                traffic={"type": "cmw_dl_throughput", "direction": "DL"},
            ),
        )
        res_direct = client.post("/api/v1/road-test/conducted/prepare", json=direct)
        assert res_direct.status_code == 200
        body_direct = res_direct.json()
        mac = body_direct["diagnostic_mac_profile"]
        assert mac is not None
        assert mac["profile"]["transmission_mode"] == "TM3"
        assert mac["profile"]["uldl_configuration"] == 2
        assert mac["profile"]["special_subframe"] == 7
        assert mac["profile"]["rmc_version"] == 1
        assert mac["profile"]["statistical_window"]["count"] == 1000
        assert body_direct.get("network_source") is None

        # 3. 非 20 MHz（如 10 MHz）不允许填写 rmc_version；清空后正常冻结。
        bw10_with_rmc = deepcopy(direct)
        bw10_with_rmc["test_settings"]["bandwidth_mhz"] = 10
        res_bw10_bad = client.post("/api/v1/road-test/conducted/prepare", json=bw10_with_rmc).json()
        assert res_bw10_bad.get("diagnostic_mac_profile") is None
        assert any("不使用参考测量信道版本" in r for r in res_bw10_bad["reasons"])

        bw10_ok = deepcopy(bw10_with_rmc)
        bw10_ok["test_settings"]["lte_rmc_version"] = None
        res_bw10_ok = client.post("/api/v1/road-test/conducted/prepare", json=bw10_ok).json()
        assert res_bw10_ok["diagnostic_mac_profile"]["profile"]["rmc_version"] is None

        # 4. 布尔值不能冒充整数。
        bad_bool = deepcopy(direct)
        bad_bool["test_settings"]["lte_uldl_configuration"] = True
        assert client.post("/api/v1/road-test/conducted/prepare", json=bad_bool).status_code == 422


def test_lte_test_case_templates_require_no_execution_history_and_track_changes():
    """从测试用例带入网络参数不需要该用例曾运行或成功，且保留差异对比。"""
    from app.models.test_plan import TestCase

    with _TestingSessionLocal() as db, TestClient(app) as client:
        lte_case = TestCase(
            name="B41 未跑过的测试用例",
            test_type="MIMO_OTA",
            created_by="engineer",
            tags=["lte"],
            configuration={
                "mimo_layers": 2,
                "target_tx_power_dbm": -55.0,
                "stat_count_subframes": 2000,
                "lte_tdd_frame_structure": {
                    "uldl_configuration": 1,
                    "special_subframe": 7,
                    "rmc_version": 0,
                },
                "component_carriers": [
                    {
                        "radio_technology": "lte",
                        "band": "B41",
                        "duplex": "tdd",
                        "frequency_hz": 2565e6,
                        "bandwidth_mhz": 20,
                        "lte_dl_earfcn": 40340,
                        "lte_transmission_mode": "TM3",
                    }
                ],
            },
        )
        runner_snap = TestCase(
            name="运行快照不应列出",
            test_type="MIMO_OTA",
            created_by="test_case_runner",
            tags=["case_run"],
            configuration=deepcopy(lte_case.configuration),
        )
        nr_case = TestCase(
            name="NR 用例不应列出",
            test_type="MIMO_OTA",
            created_by="engineer",
            configuration={
                "component_carriers": [
                    {"radio_technology": "nr5g", "band": "n78", "frequency_hz": 3500e6, "bandwidth_mhz": 100}
                ]
            },
        )
        db.add_all([lte_case, runner_snap, nr_case])
        db.commit()
        db.refresh(lte_case)
        db.refresh(nr_case)

        listed = client.get("/api/v1/road-test/cmw-lte-test-cases")
        assert listed.status_code == 200
        rows = listed.json()
        assert len(rows) == 1
        item = rows[0]
        assert item["test_case_id"] == str(lte_case.id)
        assert item["test_case_name"] == "B41 未跑过的测试用例"
        assert item["lte_transmission_mode"] == "TM3"
        assert item["uldl_configuration"] == 1
        assert item["special_subframe"] == 7
        assert item["rmc_version"] == 0
        assert item["settings"] == {
            "expected_network": "LTE",
            "band": "B41",
            "bandwidth_mhz": 20.0,
            "center_frequency_mhz": 2565.0,
            "lte_rs_epre_dbm": -55.0,
            "lte_window_subframes": 2000,
        }

        # 带入该测试用例并修改参考信号功率与上下行配置，无需历史执行即可冻结。
        body = dict(
            scenario_id="highway-high-speed-001",
            diagnostic={},
            test_settings=dict(
                source_test_case_id=str(lte_case.id),
                expected_network="LTE",
                band="B41",
                bandwidth_mhz=20,
                center_frequency_mhz=2565,
                lte_rs_epre_dbm=-60,
                lte_window_subframes=2000,
                lte_transmission_mode="TM3",
                lte_uldl_configuration=2,
                lte_special_subframe=7,
                lte_rmc_version=0,
                traffic={"type": "cmw_dl_throughput", "direction": "DL"},
            ),
        )
        preview = client.post("/api/v1/road-test/conducted/prepare", json=body).json()
        assert preview["network_test_case"]["test_case_id"] == str(lte_case.id)
        assert preview["network_test_case_changes"] == {
            "lte_rs_epre_dbm": {"original": -55.0, "effective": -60.0},
            "uldl_configuration": {"original": 1, "effective": 2},
        }
        assert preview["diagnostic_mac_profile"]["profile"]["uldl_configuration"] == 2

        # 传非 LTE 用例编号时明确报错。
        bad_body = deepcopy(body)
        bad_body["test_settings"]["source_test_case_id"] = str(nr_case.id)
        bad_preview = client.post("/api/v1/road-test/conducted/prepare", json=bad_body).json()
        assert any("所选测试用例不存在或未配置 LTE 网络参数" in r for r in bad_preview["reasons"])

        # 非诊断模式传入测试用例来源或 LTE 帧结构字段必须被拒绝。
        non_diag = deepcopy(body)
        non_diag.pop("diagnostic")
        non_diag["test_settings"]["traffic"] = {"type": "ftp", "direction": "DL", "data_rate_mbps": 80}
        non_diag_preview = client.post("/api/v1/road-test/conducted/prepare", json=non_diag).json()
        assert not non_diag_preview["ready"]
        assert any("只适用于 LTE B41 两发两收传导诊断" in r for r in non_diag_preview["reasons"])


def test_history_source_allows_switching_from_20mhz_to_10mhz_without_rmc_deadlock():
    """从 20 MHz 历史执行带入后改为 10 MHz 并清空 lte_rmc_version，不应回退历史 rmc_version 导致死锁。"""
    with _TestingSessionLocal() as db, TestClient(app) as client:
        row = seed_source(db)
        settings = dict(
            source_execution_id=str(row.id),
            expected_network="LTE",
            band="B41",
            bandwidth_mhz=10,
            center_frequency_mhz=2565,
            lte_rs_epre_dbm=-55,
            lte_window_subframes=1000,
            lte_transmission_mode="TM3",
            lte_uldl_configuration=1,
            lte_special_subframe=1,
            lte_rmc_version=None,
            traffic={"type": "cmw_dl_throughput", "direction": "DL"},
        )
        body = dict(scenario_id="highway-high-speed-001", diagnostic={}, test_settings=settings)
        preview = client.post("/api/v1/road-test/conducted/prepare", json=body).json()
        assert preview["diagnostic_mac_profile"] is not None
        assert preview["diagnostic_mac_profile"]["profile"]["rmc_version"] is None
        assert all("不使用参考测量信道版本" not in r for r in preview["reasons"])
