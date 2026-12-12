"""真实 HTTP 准备与执行；测试库、模拟仪器，不需要设备共享盘。"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db
from tests.test_smu_project_inventory import _OLD_SCD
from tests.vrt_cmw_history_fixture import seed_source


@pytest.fixture
def selected(client, sample_topology_data, monkeypatch):
    from app.api import road_test_conducted as api
    from app.hal.cmw500_base_station import RealCmw500Driver
    from app.hal.propsim_f64 import RealPropsimF64Driver
    from app.hal.base_station import MockBaseStation
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    root = "/api/v1/road-test"
    scene = client.get(root + "/scenarios/highway-high-speed-001").json()
    scene["network"].update(type="LTE", band="B41", bandwidth_mhz=20, duplex_mode="TDD", scs_khz=None)
    scene["step_configuration"] = None
    scene = client.post(root + "/scenarios", json=scene).json()
    sample_topology_data["base_station"].update(model="CMW500", frequency_range_ghz=[2.4,2.7])
    topology = client.post(root + "/topologies", json=sample_topology_data).json()["id"]
    model, conn, digest = uuid4(), uuid4(), "c"*64
    path = r"D:\offline\b41.smu"
    with _TestingSessionLocal() as db:
        asset = ChannelAsset(name="B41 2x2", source_type="vendor_file", allowed_targets=["gcm_native"],
            associated_file_path=path, instrument_connection_id=conn, instrument_model_id=model,
            center_frequency_hz=2565000000, payload={"scd_config":dict(_OLD_SCD, mimo="2x2", arfcn=513000, band="N41"),
            "smu_project_truth":{"schema_version":1,"primary_group":0,"sha256":digest,"size_bytes":10,
            "instrument_path":path,"center_frequencies_hz":{"0":2565000000}}})
        db.add(asset)
        db.flush()
        lab = LabProfile(name="B41", extra_metadata={"vrt_conducted":[dict(asset_id=str(asset.id),
            sha256=digest, direction="downlink", scenario_id="another", topology_id="previous")]})
        db.add(lab)
        db.commit()
        selection = dict(scenario_id=scene["id"], topology_id=topology, asset_id=str(asset.id),
            lab_profile_id=str(lab.id), channel_reference={"kind":"smu","sha256":digest}, diagnostic={},
            test_settings={"center_frequency_mhz":2565,"lte_rs_epre_dbm":-50,"lte_window_subframes":1000,
            "source_execution_id":str(seed_source(db).id),"traffic":{"type":"cmw_dl_throughput","direction":"DL"}})
    bound = SimpleNamespace(execution_mode="simulated",status="configured",binding_digest="a"*64,
                            manifest=RealPropsimF64Driver.adapter_manifest, expected_transport={"host":"192.168.1.101","port":5026},
                            instrument_model_id=str(model),instrument_connection_id=str(conn))
    monkeypatch.setattr(api,"resolve_channel_emulator_binding",lambda *_: bound)
    manifest = RealCmw500Driver.adapter_manifest
    station = MockBaseStation("cmw", {"model":manifest.model_name},adapter_manifest=manifest)
    monkeypatch.setitem(api.get_hal_service().drivers,"baseStation",station)
    monkeypatch.setattr(api,"resolve_base_station_binding",lambda *_: SimpleNamespace(
        instrument_model_id=None, expected_transport={"host":"192.168.1.100","port":5025},
        execution_mode="simulated",binding_digest="b"*64,manifest=manifest,status="configured"))
    return selection


def test_mock_keeps_original_project_and_selected_wiring(client, selected):
    selected.pop("diagnostic")  # GUI 沿用实验室模式，不需要操作员再次确认。
    pre = client.post("/api/v1/road-test/conducted/prepare",json=selected).json()
    assert pre["ready"], pre["reasons"]
    assert pre["binding"]["execution_mode"] == "simulated"
    assert pre["binding"]["project_working_point"] == {"center_frequency_hz":2565000000,"bandwidth_mhz":100}
    assert pre["asset"]["sha256"] == "c"*64 and not pre["asset"].get("mock_only")
    assert [(r["tx"],r["rx"]) for r in pre["port_mapping"]] == [(1,1),(1,2),(2,1),(2,2)]
    assert not pre["idle_cell_configuration_available"]


def test_explicit_lte_source_overrides_highway_nr_preset(client, selected):
    selected.pop("diagnostic")
    selected["scenario_id"] = "highway-high-speed-001"
    selected["test_settings"].update(expected_network="LTE", band="B41", bandwidth_mhz=20)
    pre = client.post("/api/v1/road-test/conducted/prepare", json=selected).json()
    assert pre["ready"], pre["reasons"]
    assert pre["binding"]["simulated_device_project"] and pre["test_settings"]["band"] == "B41"


@pytest.mark.parametrize("change", ["frequency", "network", "sha", "mixed", "missing"])
def test_incompatible_selection_not_ready(client, selected, monkeypatch, change):
    from app.api import road_test_conducted as api
    if change == "sha":
        selected["channel_reference"]["sha256"] = "d"*64
    elif change == "network":
        selected["test_settings"].update(expected_network="5G_NR", band="n78")
    elif change == "frequency":
        selected["test_settings"]["center_frequency_mhz"] = 2590
    elif change == "mixed":
        monkeypatch.setitem(api.get_hal_service().drivers, "baseStation", object())
    else:
        monkeypatch.delitem(api.get_hal_service().drivers, "channelEmulator")
    response = client.post("/api/v1/road-test/conducted/prepare", json=selected)
    assert response.status_code in (409, 422) or (response.status_code == 200 and not response.json()["ready"])


def test_changed_binding_rejected_before_start(client, selected, monkeypatch):
    from app.api import road_test_conducted as api
    root = "/api/v1/road-test"
    row = client.post(root+"/conducted/executions",json=selected).json()
    original = api.resolve_base_station_binding
    def changed(*args):
        bound = original(*args)
        bound.binding_digest = "e"*64
        return bound
    monkeypatch.setattr(api, "resolve_base_station_binding", changed)
    result = client.post(root+"/executions/"+row["execution_id"]+"/control",json={"action":"start"})
    assert result.status_code == 409, result.text


def test_wrong_emulator_model_and_changed_project_bandwidth(client, selected, monkeypatch):
    from uuid import UUID
    from app.api import road_test_conducted as api
    from app.models.channel_asset import ChannelAsset
    root = "/api/v1/road-test"
    row = client.post(root+"/conducted/executions",json=selected).json()
    with _TestingSessionLocal() as db:
        asset = db.get(ChannelAsset, UUID(selected["asset_id"]))
        asset.payload = {**asset.payload,"scd_config":{**asset.payload["scd_config"],"bandwidth_mhz":40}}
        db.commit()
    result = client.post(root+"/executions/"+row["execution_id"]+"/control",json={"action":"start"})
    assert result.status_code == 409
    original = api.resolve_channel_emulator_binding
    def wrong_model(*args):
        bound = original(*args)
        bound.manifest = SimpleNamespace(adapter_id="fs16")
        return bound
    monkeypatch.setattr(api, "resolve_channel_emulator_binding", wrong_model)
    preview = client.post(root+"/conducted/prepare",json=selected).json()
    assert not preview["ready"] and any("PROPSIM F64" in r for r in preview["reasons"])


@pytest.mark.parametrize("failure", ["no_playback", "no_attach", "cell_error", "playback_lost"])
def test_mock_project_requires_connected_cell_and_playback(client, selected, monkeypatch, failure):
    """沿真实准备入口模拟四个故障；小区开启不是接入，已停播的窗口不是结果。"""
    import time
    from unittest.mock import AsyncMock
    from app.api import road_test_conducted as api
    from app.hal.base_station import CellState

    root = "/api/v1/road-test"
    prepared = client.post(root + "/conducted/executions", json=selected)
    assert prepared.is_success, prepared.text
    url = root + "/executions/" + prepared.json()["execution_id"]
    drivers = api.get_hal_service().drivers
    station, channel = drivers["baseStation"], drivers["channelEmulator"]
    start = AsyncMock(wraps=station.start_signaling)
    monkeypatch.setattr(station, "start_signaling", start)
    real_state = station.get_cell_state
    connected_checks = 0

    async def state():
        nonlocal connected_checks
        value = await real_state()
        if value == CellState.CONNECTED:
            connected_checks += 1
            if failure == "no_attach":
                return CellState.ON
            if failure == "cell_error" and connected_checks > 1:
                return CellState.ERROR
        return value

    monkeypatch.setattr(station, "get_cell_state", state)
    if failure == "no_playback":
        monkeypatch.setattr(channel, "start_emulation", AsyncMock(return_value=True))
    measure = station.measure_base_station_window

    async def window(*args, **kwargs):
        result = await measure(*args, **kwargs)
        if failure == "playback_lost":
            await channel.stop_emulation()
        return result

    sample = AsyncMock(side_effect=window)
    monkeypatch.setattr(station, "measure_base_station_window", sample)
    response = client.post(url + "/control", json={"action": "start"})
    try:
        if failure in ("no_playback", "no_attach"):
            assert response.status_code == 409, response.text
        else:
            assert response.is_success, response.text
            until = time.monotonic() + 5
            while time.monotonic() < until and client.get(url).json()["status"] == "running":
                time.sleep(.05)
        assert client.get(url).json()["status"] == "failed"
        assert start.await_count == (0 if failure == "no_playback" else 1)
        assert sample.await_count == (1 if failure == "playback_lost" else 0)
        assert not client.get(url + "/metrics").json()["observations"]
    finally:
        if client.get(url).json()["status"] == "running":
            client.post(url + "/control", json={"action": "stop"})


def test_mock_device_run_independent_windows_and_stop(client, selected):
    import time
    import asyncio
    from app.api import road_test_conducted as api
    selected["test_settings"]["lte_rs_epre_dbm"] = -80
    root = "/api/v1/road-test"
    row = client.post(root+"/conducted/executions",json=selected).json()
    url = root+"/executions/"+row["execution_id"]
    started = client.post(url+"/control",json={"action":"start"})
    assert started.is_success, started.text
    try:
        until = time.monotonic()+8
        while time.monotonic()<until:
            samples = [s for s in client.get(url+"/metrics").json()["observations"] if s["metric"]=="dl_throughput_mbps"]
            if len(samples)>=2:
                break
            time.sleep(.2)
        assert len(samples)>=2 and len({s["window_id"] for s in samples})==len(samples)
        assert all(s["provenance"]=="simulated" and s["statistical_basis_subframes"]==1000 for s in samples)
        station = api.get_hal_service().drivers["baseStation"]
        assert asyncio.run(station.get_metrics()).metrics["simulated_lte_request"]["requested_rs_epre_dbm"] == -80
    finally:
        assert client.post(url+"/control",json={"action":"stop"}).is_success
    assert client.get(url).json()["status"]=="stopped"
    report = client.get(url+"/report")
    assert report.is_success, report.text
    assert report.json()["conducted_setup"]["asset"]["sha256"]=="c"*64
    assert not report.json()["kpi_summary"]
    archived = client.post(url+"/archive-report")
    assert archived.is_success, archived.text
    assert "模拟" in archived.json()["title"]


def test_mock_device_run_with_direct_lte_config_without_history(client, selected):
    """零历史成功执行记录时，直接配置 LTE 参数即可准备、启动模拟传导并安全停机。"""
    import time
    from app.models.test_plan import TestExecution

    with _TestingSessionLocal() as db:
        db.query(TestExecution).delete()
        db.commit()

    selected.pop("diagnostic", None)
    selected["test_settings"].pop("source_execution_id", None)
    selected["test_settings"].update(
        expected_network="LTE",
        band="B41",
        bandwidth_mhz=20,
        center_frequency_mhz=2565,
        lte_rs_epre_dbm=-75,
        lte_window_subframes=1000,
        lte_transmission_mode="TM3",
        lte_uldl_configuration=2,
        lte_special_subframe=7,
        lte_rmc_version=1,
    )
    root = "/api/v1/road-test"
    pre = client.post(root + "/conducted/prepare", json=selected).json()
    assert pre["ready"], pre["reasons"]
    assert pre.get("network_source") is None
    assert pre["diagnostic_mac_profile"]["profile"]["uldl_configuration"] == 2

    row = client.post(root + "/conducted/executions", json=selected).json()
    url = root + "/executions/" + row["execution_id"]
    started = client.post(url + "/control", json={"action": "start"})
    assert started.is_success, started.text
    try:
        until = time.monotonic() + 8
        samples = []
        while time.monotonic() < until:
            samples = [
                s for s in client.get(url + "/metrics").json()["observations"]
                if s["metric"] == "dl_throughput_mbps"
            ]
            if samples:
                break
            time.sleep(0.2)
        assert samples and all(s["provenance"] == "simulated" for s in samples)
    finally:
        assert client.post(url + "/control", json={"action": "stop"}).is_success
    assert client.get(url).json()["status"] == "stopped"
    report = client.get(url + "/report").json()
    setup = report["conducted_setup"]
    assert setup["asset"]["sha256"] == selected["channel_reference"]["sha256"]
    assert setup["port_mapping"] == pre["port_mapping"]
    assert setup["test_settings"]["traffic"]["type"] == "cmw_dl_throughput"
    assert report["pass_rate"] is None and not report["kpi_summary"]
    windows = [s for s in report["observations"] if s["metric"] == "dl_throughput_mbps"]
    assert windows and all(s["provenance"] == "simulated" for s in windows)
    assert [s["window_id"] for s in windows[:len(samples)]] == [s["window_id"] for s in samples]


def test_saved_execution_survives_source_test_case_edit_and_delete(client, selected):
    """保存传导执行后，外部参考 TestCase 被修改或删除不得阻断已冻结执行的启动。"""
    from app.models.test_plan import TestCase, TestExecution

    with _TestingSessionLocal() as db:
        db.query(TestExecution).delete()
        tc = TestCase(
            name="可编辑 LTE 用例",
            test_type="MIMO_OTA",
            created_by="engineer",
            configuration={
                "mimo_layers": 2,
                "target_tx_power_dbm": -60.0,
                "stat_count_subframes": 1000,
                "lte_tdd_frame_structure": {"uldl_configuration": 2, "special_subframe": 7, "rmc_version": 1},
                "component_carriers": [
                    {
                        "radio_technology": "lte",
                        "band": "B41",
                        "duplex": "tdd",
                        "frequency_hz": 2565e6,
                        "bandwidth_mhz": 20,
                        "lte_transmission_mode": "TM3",
                    }
                ],
            },
        )
        db.add(tc)
        db.commit()
        tc_id = tc.id

    selected.pop("diagnostic", None)
    selected["test_settings"].pop("source_execution_id", None)
    selected["test_settings"].update(
        source_test_case_id=str(tc_id),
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
    )
    root = "/api/v1/road-test"
    row = client.post(root + "/conducted/executions", json=selected).json()

    # 编辑并随后删除外部 TestCase
    with _TestingSessionLocal() as db:
        stored = db.get(TestCase, tc_id)
        assert stored is not None
        db.delete(stored)
        db.commit()

    url = root + "/executions/" + row["execution_id"]
    started = client.post(url + "/control", json={"action": "start"})
    assert started.is_success, started.text
    assert client.post(url + "/control", json={"action": "stop"}).is_success
