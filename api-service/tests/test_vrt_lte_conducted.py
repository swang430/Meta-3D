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
    driver.read_configured_downlink_power_dbm = AsyncMock(side_effect=AssertionError("不得读取功率"))
    assert await driver.read_lte_conducted_network_point() == (2565000000,20)
    reads[driver._fmt(CmwScpiCommands.MIMO_MODE)+"?"] = "ONE"
    assert await driver.read_lte_conducted_working_point() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [(2566000000,20), (2565000000,10), None])
async def test_changed_cmw_network_discards_completed_window(monkeypatch, changed):
    from unittest.mock import AsyncMock, Mock
    from app.hal.base_station import CellState
    from app.services.road_test import conducted_runner as runner
    from tests.test_p1_74_cmw_ebler_subframes import _WindowDriver, _no_sleep
    driver = _WindowDriver(states=["OFF","RUN","RUN","RDY","OFF"])
    driver.get_cell_state = AsyncMock(return_value=CellState.CONNECTED)
    driver.read_lte_conducted_network_point = AsyncMock(side_effect=[(2565000000,20),changed])
    channel = SimpleNamespace(read_playback_state=AsyncMock(return_value="RUNNING"))
    record = Mock()
    monkeypatch.setattr(runner.executions, "record_observation", record)
    monkeypatch.setattr("app.hal.cmw500_base_station.asyncio.sleep", _no_sleep)
    seen = set()
    with pytest.raises(RuntimeError, match="载频、带宽或两发配置"):
        await runner._sample(None,"run",driver,channel,1,physical=True,lte_basis=5000,seen_windows=seen,
                             diagnostic_scope={"center_frequency_hz":2565000000,"bandwidth_mhz":20},
                             playback_deadline=float("inf"))
    assert not seen and not record.called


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
    from app.services.base_station_binding import BaseStationTransportIdentity
    from app.models.instrument import InstrumentModel
    station_model = uuid4()
    sample_topology_data["base_station"]["model"] = "CMW500"
    sample_topology_data["base_station"]["frequency_range_ghz"] = [2.4, 2.7]
    sample_topology_data["channel_emulator"]["control_port"] = 3334
    topology = client.post(root + "/topologies", json=sample_topology_data).json()["id"]
    assert client.post(root + "/topologies/" + topology + "/validate").is_success
    model, conn = uuid4(), uuid4()
    monkeypatch.setattr(api, "resolve_channel_emulator_binding", lambda *_: SimpleNamespace(
        execution_mode="real", status="configured", binding_digest="a"*64, instrument_model_id=str(model),
        instrument_connection_id=str(conn), manifest=SimpleNamespace(model_name="PROPSIM F64", vendor="Keysight", adapter_id="propsim_f64"),
        expected_transport={"host":"192.168.1.101","port":3334}))
    profile = BaseStationAdapterProfile.model_validate(_frozen_route()["resolution"]["profile"])
    monkeypatch.setattr(api, "resolve_base_station_binding", lambda *_: SimpleNamespace(
        execution_mode="real", status="configured", binding_digest="b"*64, instrument_connection_id="fixture",
        instrument_model_id=str(station_model), expected_transport=BaseStationTransportIdentity(host="192.168.1.100",port=5025,resource=None),
        manifest=SimpleNamespace(adapter_id="cmw500", model_name="CMW500",vendor="Rohde & Schwarz"), profile=profile))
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
    # 没有任何功率文件或接线复选框时也可准备诊断；模拟驱动不能用于真实执行。
    monkeypatch.setenv("VRT_DIAGNOSTIC_POWER_DIR", str(tmp_path))
    from tests.vrt_cmw_history_fixture import seed_source
    with _TestingSessionLocal() as db:
        source_id = str(seed_source(db).id)
    diagnostic_settings = {**selection["test_settings"], "source_execution_id":source_id, "traffic":{"type":"cmw_dl_throughput","direction":"DL"}}
    idle_request = {**selection, "test_settings":diagnostic_settings, "diagnostic": {}}
    before = client.post(root + "/conducted/prepare", json=idle_request).json()
    assert before["ready"], before["reasons"]
    missing = client.post(root + "/conducted/prepare", json={**idle_request,"topology_id":None,"lab_profile_id":None}).json()
    assert not missing["ready"] and missing["pending_checks"]
    assert all("校准" not in msg and "登记" not in msg for msg in missing["pending_checks"])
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

    # 使用另一份同型接线，从其电缆取映射；无需与工程另行配对。
    from app.services.road_test.measurement_evidence import calibrated_setup
    other = {**sample_topology_data, "name":"另一套未配对传导接线"}
    selected = client.post(root + "/topologies", json=other).json()["id"]
    request = {**idle_request, "topology_id":selected}
    def prepare_diag():
        reply = client.post(root + "/conducted/prepare", json=request)
        assert reply.status_code == 200, reply.text
        return reply.json()
    def adopt_test_wiring(topology_id):
        assert client.post(f"{root}/topologies/{topology_id}/validate").json()["is_valid"]
        graph = client.get(f"{root}/topologies/{topology_id}")
        lab_id = wiring["lab_profile_id"]
        state = client.get(f"{root}/conducted/labs/{lab_id}/wiring").json()
        change = client.post(root + "/conducted/maintenance", json={
            "lab_profile_id":lab_id, "topology_id":topology_id, "previous_revision":state["revision"],
            "confirmed_preview":graph.headers["X-Wiring-Digest"]})
        assert change.is_success, change.text
    assert any("当前采用的拓扑" in r for r in prepare_diag()["reasons"])
    adopt_test_wiring(selected)
    for field, value, message in (
            ("center_frequency_mhz", 2575, "频率"),
            ("center_frequency_mhz", None, "载频未知"),
            ("bandwidth_mhz", 120, "带宽")):
        request["test_settings"] = {**diagnostic_settings, field:value}
        invalid = prepare_diag()
        assert not invalid["ready"] and any(message in r for r in invalid["reasons"]), invalid
    request["test_settings"] = diagnostic_settings
    result = prepare_diag()
    assert result["ready"], result["reasons"]
    assert result["topology_id"] == selected
    for device, update, problem in (
            ("base_station", {"device_type":"channel_emulator","frequency_range_ghz":None}, "设备类型"),
            ("channel_emulator", {"device_type":"base_station"}, "设备类型"),
            ("dut", {"device_type":"channel_emulator"}, "设备类型"),
            ("base_station", {"model":"CMX500"}, "型号"),
            ("channel_emulator", {"model":"PROPSIM FS16"}, "型号"),
            ("channel_emulator", {"ip_address":"192.0.2.99"}, "地址"),
            ("base_station", {"control_port":9999}, "端口"),
            ("base_station", {"frequency_range_ghz":None}, "频率范围")):
        data = {**other, "name":str(uuid4()), device:{**other[device], **update}}
        request["topology_id"] = client.post(root + "/topologies", json=data).json()["id"]
        adopt_test_wiring(request["topology_id"])
        invalid = prepare_diag()
        assert not invalid["ready"] and any(problem in reason for reason in invalid["reasons"]), invalid
    # 当前仍选择未填写频率范围的拓扑。只有当前绑定型号自己的明确规格可补足。
    with _TestingSessionLocal() as db:
        db.add(InstrumentModel(id=station_model,category_id=uuid4(),model="CMW500",vendor="R&S",
                               capabilities={"frequency_range_ghz":[2.4,2.7]}))
        db.commit()
    assert prepare_diag()["ready"]
    # 拓扑允许只写厂商惯用简称；未登记的控制端口不等于 5025。
    short_name = {**other, "name":str(uuid4()), "channel_emulator":{
        k:v for k,v in other["channel_emulator"].items() if k not in ("control_port","ip_address")}}
    short_name["channel_emulator"]["model"] = "F64"
    request["topology_id"] = client.post(root + "/topologies", json=short_name).json()["id"]
    adopt_test_wiring(request["topology_id"])
    assert prepare_diag()["ready"]
    adopt_test_wiring(selected)
    request["topology_id"] = selected
    assert not calibrated_setup("conducted", result)
    assert "diagnostic_power" not in result["binding"]["real_preflight"]
    assert result["binding"]["real_preflight"]["diagnostic_power_policy"] == "not_evaluated"
    assert not result["binding"]["real_preflight"]["calibration"]["applicable"]
    draft = client.post(root + "/conducted/executions", json=request).json()
    assert draft["status"] == "idle"
    url = root + "/executions/" + draft["execution_id"]
    assert client.get(url + "/report").status_code == 409
    assert client.post(url + "/archive-report").status_code == 409
    # 原始高速模板是 NR；使用有效 LTE 来源，不修改原始模板。
    request["scenario_id"] = "highway-high-speed-001"
    request["test_settings"] = {**diagnostic_settings, "expected_network":"LTE","band":"B41","bandwidth_mhz":20}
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
