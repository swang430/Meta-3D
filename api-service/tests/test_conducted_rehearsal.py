"""传导设备工程：沿用模拟设备夹具，通过实际接口检查独立演练证据。"""
import json
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from app.models.calibration import CalibrationCertificate
from app.models.topology import Topology
from app.models.vrt_port_calibration import VrtPortCalibration
from tests.test_vrt_mock_smu import _TestingSessionLocal, _isolated_db, selected

ROOT = "/api/v1/road-test/conducted"
SAVE = ROOT + "/rehearsals"
PREVIEW = SAVE + "/preview"


def set_loss(selected, value):
    with _TestingSessionLocal() as db:
        topology = db.get(Topology, UUID(selected["topology_id"]))
        graph = json.loads(topology.devices)
        graph["connections"][0]["loss_db"] = value
        graph["connections"][0]["compensate_loss"] = False
        topology.devices = json.dumps(graph)
        db.commit()


def preview(client, selected, values=None):
    request = {"selection": selected, "losses_db": values or {}}
    response = client.post(PREVIEW, json=request)
    assert response.status_code == 200, response.text
    body = response.json()
    save = {**request, "preview_sha256": body["sha256"], "idempotency_key": str(uuid4())}
    return body, save


def test_four_cables(client, selected):
    selected.pop("diagnostic")
    set_loss(selected, 3)
    body, _ = preview(client, selected)
    rows = body["rows"]
    assert len(rows) == 4
    assert rows[0]["samples_dbm"] == pytest.approx([-3.1, -3.05, -3, -2.95, -2.9])
    assert [r["loss_db"] for r in rows] == pytest.approx([3, .5, .3, .3])
    assert all(r["source"] == "topology" for r in rows)
    assert body["frequency_mhz"] == 2565 and body["bandwidth_mhz"] == 20
    assert body["complete"] and body["mock_only"] and not body["formal_eligible"]
    from app.models.vrt_conducted_rehearsal import VrtConductedRehearsal
    with _TestingSessionLocal() as db:
        assert db.query(VrtConductedRehearsal).count() == 0


def test_missing_and_stale(client, selected):
    set_loss(selected, None)
    body, save = preview(client, selected)
    first = body["rows"][0]
    assert not body["complete"] and first["samples_dbm"] == [] and first["loss_db"] is None
    assert client.post(SAVE, json=save).status_code == 409
    body, save = preview(client, selected, {first["cable_id"]: 0})
    record = client.post(SAVE, json=save).json()
    assert record["rows"][0]["source"] == "manual" and record["rows"][0]["input_loss_db"] == 0
    assert not preview(client, selected)[0]["complete"]  # 演练不补写原图
    reference = {**selected, "simulated_calibration_id": record["id"]}
    prepared = client.post(ROOT + "/executions", json=reference).json()
    snapshot = prepared["config"]["conducted"]
    assert snapshot["ready"] and snapshot["simulated_calibration"]["sha256"] == record["sha256"]
    assert not snapshot.get("calibration_id") and not snapshot.get("calibration")
    set_loss(selected, 2)
    assert client.post(SAVE, json={**save, "idempotency_key": str(uuid4())}).status_code == 409
    assert client.post(ROOT + "/executions", json=reference).status_code == 409
    assert client.post("/api/v1/road-test/executions/" + prepared["execution_id"] + "/control",
                       json={"action": "start"}).status_code == 409
    from app.services.road_test.conducted_rehearsal import load_rehearsal
    with _TestingSessionLocal() as db:
        rid = UUID(record["id"])
        assert load_rehearsal(db, UUID(selected["lab_profile_id"]), rid) == record
        with pytest.raises(HTTPException) as exc:
            load_rehearsal(db, uuid4(), rid)
        assert exc.value.status_code == 404


def test_replay_and_real(client, selected, monkeypatch):
    _, save = preview(client, selected)
    assert client.post(SAVE, json={**save, "preview_sha256": "0"*64}).status_code == 409
    assert client.post(SAVE, json={**save, "rows": []}).status_code == 422
    record = client.post(SAVE, json=save).json()
    assert record["id"] and client.post(SAVE, json=save).json() == record
    from app.models.vrt_conducted_rehearsal import VrtConductedRehearsal
    with _TestingSessionLocal() as db:
        assert db.query(VrtConductedRehearsal).count() == 1
        assert not db.query(VrtPortCalibration).count() and not db.query(CalibrationCertificate).count()
    reference = {**selected, "simulated_calibration_id": record["id"]}
    assert client.post(ROOT + "/prepare", json={**reference, "calibration_id": record["id"]}).status_code == 409
    assert client.post(ROOT + "/prepare", json={**selected, "simulated_calibration_id": str(uuid4())}).status_code == 404
    from app.api import road_test_conducted as api
    bound = api.resolve_channel_emulator_binding()
    bound.execution_mode = "real"
    assert client.post(ROOT + "/executions", json=reference).status_code == 409
    assert client.post(PREVIEW, json={"selection": selected}).status_code == 409
    bound.execution_mode = "simulated"
    monkeypatch.delitem(api.get_hal_service().drivers, "channelEmulator")
    assert client.post(SAVE, json=save).status_code == 409


def test_wrong_network_rejected_before_device_file_lookup(client, selected, monkeypatch):
    from app.services.road_test import prepared_device
    # 不允许把演练请求交给常规文件验证流程去读取挂载盘。
    attempts = []
    monkeypatch.setattr(prepared_device, "verify_channel_asset_smu_project_bytes", lambda *_: attempts.append("scan"))
    selected.pop("diagnostic")
    selected["device_configuration_key"] = "a" * 64
    selected["scenario_id"] = "highway-high-speed-001"
    selected.pop("test_settings")
    response = client.post(PREVIEW, json={"selection": selected})
    assert not attempts, "模拟演练不应访问设备共享盘"
    assert response.status_code == 409


def test_invalid_input_and_replaced_cable(client, selected):
    from app.models.lab_profile import LabProfile
    from app.models.vrt_conducted_rehearsal import VrtConductedRehearsal
    from app.services.road_test.conducted_rehearsal import load_rehearsal
    lab_id = UUID(selected["lab_profile_id"])
    for bad in (False, -1, "0.5"):
        assert client.post(PREVIEW, json={"selection": selected, "losses_db": {"conn-bs-ce-1": bad}}).status_code == 422
    assert client.post(PREVIEW, json={"selection": selected, "losses_db": {"conn-bs-ce-1": 3}}).status_code == 409
    set_loss(selected, None)
    _, save = preview(client, selected, {"conn-bs-ce-1": .25})
    record = client.post(SAVE, json=save).json()
    assert record["rows"][0]["loss_db"] == .25
    _, changed = preview(client, selected, {"conn-bs-ce-1": .5})
    assert client.post(SAVE, json={**changed, "idempotency_key": save["idempotency_key"]}).status_code == 409
    reference = {**selected, "simulated_calibration_id": record["id"]}
    settings = {**selected["test_settings"], "lte_rs_epre_dbm": -60}
    assert client.post(ROOT + "/prepare", json={**reference, "test_settings": settings}).status_code == 409
    with _TestingSessionLocal() as db:
        lab = db.get(LabProfile, lab_id)
        replacement = dict(start="bs-001", end="ce-001", source_port=1, target_port=1, new_cable="替换线")
        lab.extra_metadata = {**lab.extra_metadata, "conducted_cable_changes": [replacement]}
        db.commit()
    assert client.post(ROOT + "/prepare", json=reference).status_code == 409
    with _TestingSessionLocal() as db:
        stored = db.query(VrtConductedRehearsal).one()
        assert load_rehearsal(db, lab_id, stored.id) == record
        stored.evidence = {**stored.evidence, "formal_eligible": True}
        db.commit()
        with pytest.raises(HTTPException) as exc:
            load_rehearsal(db, lab_id, stored.id)
        assert exc.value.status_code == 409


@pytest.mark.parametrize("changed", ["dut", "sim"])
def test_same_profile_id_replaced_before_save_and_reference(client, selected, changed):
    from app.models.dut_profile import DUTProfile
    from app.models.sim_profile import SIMProfile
    from app.services.road_test.conducted_rehearsal import load_rehearsal

    _, unrelated = preview(client, selected)
    with _TestingSessionLocal() as db:
        dut = DUTProfile(name="演练终端", model_name="型号甲")
        sim = SIMProfile(name="演练卡", iccid="8900000000000000001")
        db.add_all([dut, sim])
        db.commit()
        linked = {**selected, "dut_profile_id": str(dut.id), "sim_profile_id": str(sim.id)}
    _, save = preview(client, linked)
    record = client.post(SAVE, json=save).json()
    reference = {**linked, "simulated_calibration_id": record["id"]}
    assert client.post(ROOT + "/prepare", json=reference).json()["ready"]
    with _TestingSessionLocal() as db:
        if changed == "dut":
            db.get(DUTProfile, UUID(linked["dut_profile_id"])).model_name = "型号乙"
        else:
            db.get(SIMProfile, UUID(linked["sim_profile_id"])).iccid = "8900000000000000002"
        db.commit()
    stale = client.post(SAVE, json={**save, "idempotency_key": str(uuid4())})
    reuse = client.post(ROOT + "/prepare", json=reference)
    assert (stale.status_code, reuse.status_code) == (409, 409)
    assert client.post(SAVE, json=unrelated).is_success
    with _TestingSessionLocal() as db:
        assert load_rehearsal(db, UUID(linked["lab_profile_id"]), UUID(record["id"])) == record


def test_archive_with_rehearsal(client, selected, tmp_path, monkeypatch):
    from pypdf import PdfReader
    from app.models.report import TestReport
    monkeypatch.chdir(tmp_path)
    set_loss(selected, None)
    _, save = preview(client, selected, {"conn-bs-ce-1": 3})
    record = client.post(SAVE, json=save).json()
    row = client.post(ROOT + "/executions", json={**selected, "simulated_calibration_id": record["id"]}).json()
    url = "/api/v1/road-test/executions/" + row["execution_id"]
    assert client.post(url + "/control", json={"action": "start"}).is_success
    assert client.post(url + "/control", json={"action": "stop"}).is_success
    set_loss(selected, 1)  # 归档必须使用已冻结的手填模拟值。
    archived = client.post(url + "/archive-report")
    assert archived.is_success, archived.text
    with _TestingSessionLocal() as db:
        artifact = db.get(TestReport, UUID(archived.json()["id"]))
        assert artifact.content_data["conducted_setup"]["simulated_calibration"] == record
        assert not artifact.content_data["kpi_summary"] and artifact.content_data["pass_rate"] is None
        text = "".join("".join(page.extract_text().split()) for page in PdfReader(artifact.file_path).pages)
        for phrase in (record["id"], record["sha256"], "模拟演练，非实测", "手填模拟值", "拓扑设定"):
            assert phrase in text


def test_conducted_rehearsal_contract():
    from pathlib import Path
    import yaml
    from app.main import app
    spec = yaml.safe_load((Path(__file__).parents[2] / "api/openapi.yaml").read_text())
    live = app.openapi()
    for url in (PREVIEW, SAVE):
        assert spec["paths"].get(url) == live["paths"][url]
    for name in ("app__api__road_test_conducted__Selection", "ConductedPreparation", "CableRehearsal",
                 "ConductedRehearsalPreview", "ConductedRehearsalRecord", "ConductedRehearsalRequest",
                 "ConductedRehearsalSave"):
        assert spec["components"]["schemas"].get(name) == live["components"]["schemas"][name]
