import pytest
from types import SimpleNamespace
from pydantic import ValidationError
from fastapi import HTTPException

from app.api.road_test_conducted import _topology_ports
from app.schemas.road_test.topology import NetworkTopology
from tests.test_road_test_executions import _isolated_db


def test_two_tx_direct_cables_cover_four_distinct_channels(sample_topology_data):
    topology = NetworkTopology.model_validate(dict(sample_topology_data, id="two-by-two"))
    mapping = _topology_ports(topology)
    assert [(r["tx"], r["rx"], r["input_port"], r["output_port"]) for r in mapping] == [
        (1, 1, 1, 1), (1, 2, 1, 2), (2, 1, 2, 1), (2, 2, 2, 2)]
    topology.connections.pop()
    with pytest.raises(HTTPException):
        _topology_ports(topology)


def test_lte_calibration_requires_its_own_power_reference_and_four_paths(tmp_path):
    from tests.test_vrt_port_calibration import _site_files
    from app.services.road_test.port_calibration import CalibrationEvidence
    doc, _ = _site_files(tmp_path)
    doc["ports"] = [p for p in doc["ports"] if p["tx"] in (1, 2)]
    with pytest.raises(ValidationError):
        CalibrationEvidence.model_validate(doc)  # 截短旧八路报告不能当成新的四路实测
    doc["schema_version"] = "vrt_lte_2x2_port_calibration_v1"
    with pytest.raises(ValidationError):
        CalibrationEvidence.model_validate(doc)  # 整带宽功率不是 RS-EPRE
    doc["scope"].pop("tx_power_dbm")
    doc["scope"].update(lte_rs_epre_dbm=-80, bandwidth_mhz=20, f64_bandwidth_mhz=100)
    assert len(CalibrationEvidence.model_validate(doc).ports) == 4
    doc["ports"][0] = doc["ports"][1]
    with pytest.raises(ValidationError):
        CalibrationEvidence.model_validate(doc)


def test_real_lte_requires_cmw_and_real_f64_not_uxm_or_mock():
    from app.hal.cmw500_base_station import RealCmw500Driver
    from app.hal.uxm_base_station import RealUxmDriver
    from app.hal.propsim_f64 import RealPropsimF64Driver
    from app.services.road_test.measurement_evidence import real_driver_pair
    station = object.__new__(RealCmw500Driver)
    channel = object.__new__(RealPropsimF64Driver)
    drivers = {"baseStation": station, "channelEmulator": channel}
    assert real_driver_pair(drivers, "LTE")
    assert not real_driver_pair(drivers, "5G_NR")
    assert not real_driver_pair({**drivers, "baseStation": object.__new__(RealUxmDriver)}, "LTE")
    assert not real_driver_pair({**drivers, "channelEmulator": SimpleNamespace()}, "LTE")


@pytest.mark.asyncio
async def test_cmw_operating_point_uses_live_pcc_and_two_antennas():
    from unittest.mock import AsyncMock, Mock
    from app.hal.cmw500_base_station import RealCmw500Driver, CmwScpiCommands
    from app.hal.lte_earfcn import frequency_mhz_to_lte_dl_earfcn
    driver = object.__new__(RealCmw500Driver)
    driver._sign_channel = 1
    reads = {driver._fmt(k)+"?": v for k,v in (
        (CmwScpiCommands.CELL_BAND,"OB41"), (CmwScpiCommands.CELL_DUPLEX,"TDD"),
        (CmwScpiCommands.MIMO_MODE,"TWO"), (CmwScpiCommands.CELL_DL_BW,"B200"),
        (CmwScpiCommands.CELL_DL_FREQ,str(frequency_mhz_to_lte_dl_earfcn("B41",2565))))}
    driver._query = Mock(side_effect=reads.__getitem__)
    driver.read_configured_downlink_power_dbm = AsyncMock(return_value=-83.0)
    assert await driver.read_lte_conducted_working_point() == (2565000000,20,-83.0)
    reads[driver._fmt(CmwScpiCommands.MIMO_MODE)+"?"] = "ONE"
    assert await driver.read_lte_conducted_working_point() is None


@pytest.mark.asyncio
async def test_vrt_takes_new_cmw_window_not_cached_rates(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from app.hal.base_station import CellState
    from app.services.road_test import conducted_runner as runner
    from tests.test_p1_74_cmw_ebler_subframes import _WindowDriver, _no_sleep
    driver = _WindowDriver(states=["OFF", "RUN", "RUN", "RDY", "OFF"])
    driver.get_cell_state = AsyncMock(return_value=CellState.CONNECTED)
    driver.get_throughput_metrics = AsyncMock(side_effect=AssertionError("不可取缓存速率"))
    record = Mock()
    monkeypatch.setattr(runner.executions, "record_observation", record)
    monkeypatch.setattr("app.hal.cmw500_base_station.asyncio.sleep", _no_sleep)
    seen = set()
    await runner._sample(None, "run", driver, None, 2, physical=True, lte_basis=5000, seen_windows=seen)
    sample = next(c.kwargs for c in record.call_args_list if c.kwargs["metric"] == "dl_throughput_mbps")
    w = sample["measurement_window"]
    assert w.confirmed and w.window_id in seen and w.trust.request.statistical_basis_subframes == 5000
    assert sample["value"] == w.metrics.dl_throughput_mbps and sample["value"] > 0
    driver.measure_base_station_window = AsyncMock(return_value=w)
    with pytest.raises(RuntimeError, match="回执重复"):
        await runner._sample(None, "run", driver, None, 3, physical=True, lte_basis=5000, seen_windows=seen)
    assert record.call_count == 3


@pytest.mark.asyncio
async def test_operator_stop_cancels_inflight_window():
    import asyncio
    from app.services.road_test.conducted_runner import _guard_lte_window, PlaybackStopRequested
    stop, released = asyncio.Event(), asyncio.Event()
    async def measure():
        try:
            stop.set()
            await asyncio.Event().wait()
        finally:
            released.set()
    with pytest.raises(PlaybackStopRequested):
        await _guard_lte_window(measure(), stop, asyncio.get_running_loop().time() + 300, lambda _: None)
    assert released.is_set()


def test_highway_lte_selection_through_http(client, sample_topology_data, tmp_path, monkeypatch):
    import json
    from uuid import uuid4
    from tests.test_road_test_executions import _TestingSessionLocal
    from tests.test_smu_project_inventory import _OLD_SCD
    from tests.test_vrt_port_calibration import _site_files
    from tests.test_p1_73c_cmw_measure_integration import _frozen_route
    from app.api import road_test_conducted as api
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    from app.hal.base_station_adapter_profile import BaseStationAdapterProfile
    root = "/api/v1/road-test"
    scene = client.get(root + "/scenarios/highway-high-speed-001").json()
    scene["network"].update(type="LTE", band="B41", bandwidth_mhz=20, duplex_mode="TDD", scs_khz=None)
    scene["step_configuration"] = None
    scene = client.post(root + "/scenarios", json=scene).json()
    topology = client.post(root + "/topologies", json=sample_topology_data).json()["id"]
    assert client.post(root + "/topologies/" + topology + "/validate").is_success
    model, conn = uuid4(), uuid4()
    monkeypatch.setattr(api, "resolve_channel_emulator_binding", lambda *_: SimpleNamespace(
        execution_mode="real", status="configured", binding_digest="a"*64, instrument_model_id=str(model),
        instrument_connection_id=str(conn)))
    profile = BaseStationAdapterProfile.model_validate(_frozen_route()["resolution"]["profile"])
    monkeypatch.setattr(api, "resolve_base_station_binding", lambda *_: SimpleNamespace(
        execution_mode="real", status="configured", binding_digest="b"*64, instrument_connection_id="fixture",
        manifest=SimpleNamespace(adapter_id="cmw500"), profile=profile))
    digest, path = "f"*64, "offline-test.smu"
    with _TestingSessionLocal() as db:
        asset = ChannelAsset(name="隔离测试两发两收", source_type="vendor_file", allowed_targets=["gcm_native"],
            associated_file_path=path, instrument_connection_id=conn, instrument_model_id=model,
            center_frequency_hz=2565000000, payload={"scd_config":dict(_OLD_SCD, mimo="2x2", arfcn=513000, band="N41"),
            "smu_project_truth":{"schema_version":1,"primary_group":0,"sha256":digest,"size_bytes":10,
            "instrument_path":path,"center_frequencies_hz":{"0":2565000000}}})
        lab = LabProfile(name="隔离测试实验室")
        db.add_all([lab, asset])
        db.commit()
        wiring = dict(scenario_id=scene["id"], lab_profile_id=str(lab.id), topology_id=topology,
                      asset_id=str(asset.id), sha256=digest)
    preview = client.post(root + "/conducted/wiring", json=wiring)
    assert preview.is_success, preview.text
    assert len(preview.json()["port_mapping"]) == 4
    assert client.post(root + "/conducted/wiring", json={**wiring,"confirmed_preview":preview.json()["preview"]}).is_success
    selection = {k:v for k,v in wiring.items() if k != "sha256"}
    selection.update(direction="downlink", channel_reference={"kind":"smu","sha256":digest},
        test_settings={"center_frequency_mhz":2565, "lte_rs_epre_dbm":-80,
                      "lte_window_subframes":1000, "traffic":scene["traffic"]})
    pre = client.post(root + "/conducted/prepare", json=selection).json()
    assert not pre["ready"]
    scope = pre["binding"]["real_preflight"]["calibration"]["scope"]
    assert scope["bandwidth_mhz"] == 20 and scope["f64_bandwidth_mhz"] == 100 and scope["lte_rs_epre_dbm"] == -80
    # 没有任何功率文件：可以单独配置停发小区，但正常 start 仍然在设备 I/O 之前阻止发射。
    monkeypatch.setenv("VRT_DIAGNOSTIC_POWER_DIR", str(tmp_path))
    from tests.vrt_cmw_history_fixture import seed_source
    with _TestingSessionLocal() as db:
        source_id = str(seed_source(db).id)
    diagnostic_settings = {**selection["test_settings"], "source_execution_id":source_id, "traffic":{"type":"cmw_dl_throughput","direction":"DL"}}
    idle_request = {**selection, "test_settings":diagnostic_settings, "diagnostic": {"four_cables_confirmed":True,"rf1c_confirmed":True}}
    before = client.post(root + "/conducted/prepare", json=idle_request).json()
    assert before["idle_cell_configuration_available"] and not before["ready"]
    config_only = client.post(root + "/conducted/prepare", json={**selection, "diagnostic":idle_request["diagnostic"]}).json()
    assert config_only["idle_cell_configuration_available"] and not config_only["ready"]
    idle_run = client.post(root + "/conducted/executions", json=idle_request).json()
    assert client.post(root + "/executions/" + idle_run["execution_id"] + "/control", json={"action":"start"}).status_code == 409
    assert client.post(root + "/conducted/configure-idle-cell", json=selection).status_code == 409
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock, Mock
    from app.hal.base_station import CellState
    from app.services import instrument_test_lease as leases
    from app.services.road_test import measurement_evidence
    with monkeypatch.context() as mp:
        station = Mock(spec=["conducted_cell","get_cell_state","set_cell_config","read_lte_conducted_working_point","apply_internal_lte_2x2_route","configure_mac_throughput_test","stop_signaling","ensure_safe_idle"])
        station.conducted_cell = "PCC"
        station.apply_internal_lte_2x2_route = AsyncMock(return_value=SimpleNamespace(confirmed=True))
        station.configure_mac_throughput_test = AsyncMock(side_effect=lambda mac:SimpleNamespace(ok=True,
            receipt=SimpleNamespace(confirmed=True,simulated=False,operation_succeeded=True,profile_digest=mac.profile_digest)))
        station.get_cell_state = AsyncMock(return_value=CellState.OFF)
        station.set_cell_config = AsyncMock(return_value=True)
        station.read_lte_conducted_working_point = AsyncMock(return_value=(2565000000,20,-80))
        devices = SimpleNamespace(drivers={"baseStation":station,"channelEmulator":SimpleNamespace(
            read_playback_state=AsyncMock(return_value="CLOSED"))})
        @asynccontextmanager
        async def lease(*args, **kwargs):
            assert kwargs["control_uxm"] is bool(kwargs.get("recovery_execution_id")) and not kwargs["control_f64"]
            assert not kwargs["validate_before_remote"](devices)
            yield
        mp.setattr(leases, "instrument_test_lease", lease)
        mp.setattr(measurement_evidence, "real_driver_pair", lambda d,p: d is devices.drivers and p=="LTE")
        mp.setattr(api, "get_hal_service", lambda:devices)
        from app.services.road_test import conducted_runner as runner
        def verify_pending_before_write(*args):
            # 独立会话等价于重启后从数据库发现未完成的停发配置。
            with _TestingSessionLocal() as db:
                pending, = runner._unsettled(db)
                assert pending.hardware_status["controlled_cell"] == "PCC"
                assert pending.hardware_status["conducted_station_only"]
            return SimpleNamespace(confirmed=True)
        station.apply_internal_lte_2x2_route.side_effect = verify_pending_before_write
        receipt = client.post(root + "/conducted/configure-idle-cell", json=idle_request)
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()==dict(center_frequency_hz=2565000000,bandwidth_mhz=20,lte_rs_epre_dbm=-80,cell_off=True)
        assert station.set_cell_config.await_count == 1
        assert station.set_cell_config.await_args.args[0]["lte_transmission_mode"] == "TM3"
        profile_used = station.configure_mac_throughput_test.await_args.args[0].profile
        assert (profile_used.uldl_configuration,profile_used.special_subframe,profile_used.rmc_version)==(1,1,1)
        assert profile_used.statistical_window.count == 1000
        # 独立配置没有启动执行。若停发回读也失败，留下只针对小区的恢复记录。
        from app.services.road_test import conducted_runner as runner
        station.get_cell_state.side_effect = [CellState.OFF, OSError("回读中断")]
        station.stop_signaling = AsyncMock(return_value=True)
        station.ensure_safe_idle = AsyncMock(return_value=False)
        reply = client.post(root + "/conducted/configure-idle-cell", json=idle_request)
        assert reply.status_code == 409 and "小区关闭未确认" in reply.text
        with _TestingSessionLocal() as db:
            missed, = runner._unsettled(db)
            recovery_key = str(missed.id)
            assert missed.hardware_status["conducted_station_only"] and recovery_key in reply.text
        mp.setattr(runner, "instrument_test_lease", lease)
        mp.setattr(runner, "get_hal_service", lambda:devices)
        mp.setattr(runner, "_recovery_guard", lambda db,row,hal:None)
        station.ensure_safe_idle.return_value = True
        reply = client.post(root + "/executions/" + recovery_key + "/control", json={"action":"stop"})
        assert reply.is_success, reply.text
        with _TestingSessionLocal() as db:
            assert not runner._unsettled(db)
            recovered = runner.executions.get(db,recovery_key)
            assert "未操作" in recovered.hardware_status["instrument_status"]["channelEmulator"]
        # 模拟首写时进程消失：没有 closed/unconfirmed 回调，只凭持久记录重建排他和停止复核。
        from app.services import execution_exclusion_guard as guard
        async def lost_process(*_, record_station, **kwargs):
            record_station("pending", "PCC")
            raise OSError("模拟进程丢失")
        mp.setattr("app.services.road_test.conducted_hardware.configure_idle_b41", lost_process)
        reply = client.post(root + "/conducted/configure-idle-cell", json=idle_request)
        assert reply.status_code == 409
        with _TestingSessionLocal() as db:
            lost, = runner._unsettled(db)
            lost_key = str(lost.id)
            guard.restore_conducted_stops([])
            runner.recover_conducted_runs(db)
            assert guard.try_acquire_unsafe_diagnostic("其他设备操作") is None
        reply = client.post(root + "/executions/" + lost_key + "/control", json={"action":"stop"})
        assert reply.is_success, reply.text
        with _TestingSessionLocal() as db:
            assert not runner._unsettled(db)
            assert "未操作" in runner.executions.get(db,lost_key).hardware_status["instrument_status"]["channelEmulator"]
    monkeypatch.setenv("VRT_CALIBRATION_APPROVED_DIR", str(tmp_path))
    doc, _ = _site_files(tmp_path, tx_count=2)
    doc.update(scope=scope, schema_version="vrt_lte_2x2_port_calibration_v1")
    for p in doc["ports"]:
        p.update(tx_reference_plane=f'{scope["base_station_id"]}/out/{p["tx"]}',
                 emulator_input_reference_plane=f'{scope["channel_emulator_id"]}/in/{p["input_port"]}',
                 emulator_output_reference_plane=f'{scope["channel_emulator_id"]}/out/{p["output_port"]}',
                 dut_reference_plane=f'{scope["dut_id"]}/in/{p["rx"]}')
    (tmp_path/"report.json").write_text(json.dumps(doc))
    cal = client.post(root + "/conducted/calibrations", json={"report_file":"report.json"})
    assert cal.is_success, cal.text
    saved = client.post(root + "/conducted/executions", json={**selection, "calibration_id":cal.json()["id"]})
    assert saved.is_success, saved.text
    snapshot = saved.json()["config"]["conducted"]
    assert not snapshot["ready"] and any("诊断" in reason for reason in snapshot["reasons"])
    assert snapshot["binding"]["real_preflight"]["calibration"]["applicable"]
    blocked = client.post(root + "/executions/" + saved.json()["execution_id"] + "/control",json={"action":"start"})
    assert blocked.status_code == 409 and "诊断" in blocked.text
    # 之前曾保存为可启动的正式快照：只读不改写，启动必须重新核对。
    with _TestingSessionLocal() as db:
        old = runner.executions.get(db, saved.json()["execution_id"])
        old.vrt_conducted_setup = {**old.vrt_conducted_setup, "ready":True, "reasons":[]}
        db.commit()
    blocked = client.post(root + "/executions/" + saved.json()["execution_id"] + "/control",json={"action":"start"})
    assert blocked.status_code == 409 and "诊断" in blocked.text
    with _TestingSessionLocal() as db:
        assert runner.executions.get(db, saved.json()["execution_id"]).vrt_conducted_setup["ready"]
    assert snapshot["asset"]["sha256"] == digest and snapshot["scenario_snapshot"]["network"]["type"] == "LTE"
    assert snapshot["binding"]["real_preflight"]["lte_station"]["resolution"]["profile"] == profile.model_dump(mode="json")

    # 单独的诊断安全原文，无正式校准编号、证书或线损；估值不能抬高保护上限。
    from app.services.road_test.measurement_evidence import calibrated_setup
    diag = dict(power_file="bench.json", four_cables_confirmed=True, rf1c_confirmed=True,
                estimated_cable_losses_db=[99, 99, 99, 99])
    request = {**selection, "test_settings":diagnostic_settings, "diagnostic": diag}
    monkeypatch.setenv("VRT_DIAGNOSTIC_POWER_DIR", str(tmp_path))
    def prepare_diag():
        reply = client.post(root + "/conducted/prepare", json=request)
        assert reply.status_code == 200, reply.text
        return reply.json()
    assert not prepare_diag()["ready"]
    raw = dict(source="all_paths_active_peak_at_input_planes", scope=scope, measured_at=doc["measured_at"],
               valid_until=doc["valid_until"], meter=doc["meter_serial"], required_margin_db=doc["required_margin_db"],
               ports=[{**p, "emulator_output_dbm":-9., "emulator_output_setting_dbm":-17.} for p in doc["ports"]])
    (tmp_path/"bench.json").write_text(json.dumps(raw))
    result = prepare_diag()
    assert result["ready"], result["reasons"]
    assert not calibrated_setup("conducted", result)
    power = result["binding"]["real_preflight"]["diagnostic_power"]
    assert power["ports"][0]["emulator_output_dbm"] == -9
    assert not result["binding"]["real_preflight"]["calibration"]["applicable"]
    from app.services.road_test.conducted_diagnostic import check_still_valid
    from app.services.road_test.conducted_runner import _power_checked
    assert _power_checked(result)
    check_still_valid(power, 100)
    draft = client.post(root + "/conducted/executions", json=request).json()
    assert draft["status"] == "idle"
    url = root + "/executions/" + draft["execution_id"]
    assert client.get(url + "/report").status_code == 409
    assert client.post(url + "/archive-report").status_code == 409
    for key in ("four_cables_confirmed", "rf1c_confirmed"):
        diag[key] = False
        assert not prepare_diag()["ready"]
        diag[key] = True
    raw["ports"][0]["dut_input"]["max_safe_input_dbm"] = -160.
    (tmp_path/"bench.json").write_text(json.dumps(raw))
    with pytest.raises(RuntimeError):
        check_still_valid(power, 100)
    assert not prepare_diag()["ready"]

    # 不指定文件名则只匹配本工作点的直连记录。即使四条估算线损很大也不进入保护。
    from tests.test_b41_auto_power import record
    diag["power_file"] = None
    registered = prepare_diag()
    assert registered["ready"], registered["reasons"]
    assert registered["binding"]["real_preflight"]["diagnostic_power"]["id"] == cal.json()["id"]
    assert not calibrated_setup("conducted", registered)
    record(tmp_path, monkeypatch, approved_scope=scope)
    direct = prepare_diag()
    assert direct["ready"] and not calibrated_setup("conducted", direct)
    assert [r["estimated_rx_peak_dbm"] for r in direct["binding"]["real_preflight"]["diagnostic_power"]["estimates"]] == [-3,-3.5]
    record(tmp_path, monkeypatch, approved_scope=scope, rx_bound_dbm=20)
    assert not prepare_diag()["ready"]

    # 原始高速模板是 NR；成功来源的 LTE 不改模板，保护记录仍须匹配本次新范围。
    request["scenario_id"] = "highway-high-speed-001"
    request["test_settings"] = {**diagnostic_settings, "expected_network":"LTE","band":"B41","bandwidth_mhz":20}
    changed = prepare_diag()
    assert not changed["ready"]
    record(tmp_path, monkeypatch, approved_scope=changed["binding"]["real_preflight"]["calibration"]["scope"])
    ready = prepare_diag()
    assert ready["ready"], ready["reasons"]
    assert ready["scenario_snapshot"]["network"]["type"] == "5G_NR" and ready["test_settings"]["expected_network"] == "LTE"
    from tests.vrt_cmw_offline_playback import exercise
    import asyncio
    with _TestingSessionLocal() as db, monkeypatch.context() as mp:
        asyncio.run(exercise(db, ready, mp))


def test_unmeasured_cables_are_not_zero_or_compensated(client, sample_topology_data):
    for c in sample_topology_data["connections"]:
        c.update(cable_length_m=None, loss_db=None, compensate_loss=False)
    response = client.post("/api/v1/road-test/topologies", json=sample_topology_data)
    assert response.status_code in (200, 201), response.text
    result = client.post("/api/v1/road-test/topologies/" + response.json()["id"] + "/validate")
    assert result.json()["details"]["total_loss_db"] is None
