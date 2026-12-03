"""从已保存的传导工程生成交接包；独立模拟数据库中不访问设备。"""

from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZipFile

from tests.test_road_test_executions import _isolated_db, _TestingSessionLocal
from app.api import mpdb_projects, road_test_conducted
from app.models.lab_profile import LabProfile
from app.schemas.road_test import TopologyCreate
from app.services.road_test.network_topology_service import network_topology_service


def test_download_preserves_all_waveforms_and_refuses_changed_wiring(
    client, tmp_path, monkeypatch, sample_topology_data
):
    monkeypatch.setattr(mpdb_projects, "_scene_library", lambda: tmp_path)
    data = sample_topology_data
    data["base_station"]["tx_ports"] = data["channel_emulator"]["input_ports"] = 4
    for port in (3, 4):
        data["connections"].append(
            dict(
                data["connections"][0],
                connection_id="tx-" + str(port),
                source_port=port,
                target_port=port,
            )
        )
    with _TestingSessionLocal() as db:
        topology = network_topology_service.create(
            db, TopologyCreate.model_validate(data)
        )
        topology = network_topology_service.set_validation_result(
            db, topology.id, True, []
        )
        lab = LabProfile(
            name="隔离传导实验室",
            extra_metadata={
                "conducted_wirings": {
                    str(topology.id): road_test_conducted._wiring_digest(topology)
                }
            },
        )
        db.add(lab)
        db.commit()
        lab_id = str(lab.id)
    source = "b" * 64
    waveforms = {
        f"TX{t}_RX{r}.asc": f"隔离测试 {t}/{r}".encode()
        for t in range(4)
        for r in range(2)
    }
    manifest = dict(
        source={"mpdb": source},
        mode="conducted",
        direction="downlink",
        header={"carrier_hz": 2565000000, "rate_hz": 1},
        links=[
            dict(file=name, tx=t, rx=r, sha256=sha256(waveforms[name]).hexdigest())
            for t in range(4)
            for r in range(2)
            for name in [f"TX{t}_RX{r}.asc"]
        ],
    )
    raw = json.dumps(manifest).encode()
    package = tmp_path / "temporary.zip"
    with ZipFile(package, "w") as z:
        z.writestr("manifest.json", raw)
        for name, content in waveforms.items():
            z.writestr(name, content)
    digest = sha256(package.read_bytes()).hexdigest()
    version = mpdb_projects.waveform_version([raw], {}, digest)
    folder = tmp_path / source / version
    folder.mkdir(parents=True)
    package.rename(folder / "project.zip")
    scene = dict(
        source_sha256=source,
        version=version,
        mode="conducted",
        direction="downlink",
        carrier_hz=2565000000,
        package_sha256=digest,
        tx_ports=list(range(4)),
        rx_ports=[0, 1],
        source_frames=38,
    )
    (folder / "scene.json").write_text(json.dumps(scene))
    scope = dict(
        source_sha256=source,
        version=version,
        topology_id=topology.id,
        lab_id=lab_id,
        bandwidth_mhz=40,
    )
    base = "/api/v1/road-test/propsim-build"
    preview = client.post(base + "/preview", json=scope)
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert not plan["smu_built"] and not plan["hardware_verified"]
    request = {**scope, "handoff_sha256": plan["handoff_sha256"]}
    got = client.post(base + "/download", json=request)
    assert got.status_code == 200
    with ZipFile(BytesIO(got.content)) as archive:
        assert json.loads(archive.read("build-manifest.json")) == plan
        assert json.loads(archive.read("构建回执模板.json"))["status"] == "pending"
        for name, content in waveforms.items():
            assert archive.read("ASC/" + name) == content
    assert (
        client.post(
            base + "/download", json={**request, "bandwidth_mhz": 20}
        ).status_code
        == 409
    )
    with _TestingSessionLocal() as db:
        row = db.query(LabProfile).one()
        row.extra_metadata = {}
        db.commit()
    assert client.post(base + "/download", json=request).status_code == 409


def test_vendor_downlink_channels_override_asset_label():
    from configparser import ConfigParser
    from pathlib import Path
    from app.services.road_test.propsim_return import check_downlink_channels
    import pytest

    project = ConfigParser(interpolation=None)
    project.read(
        Path(__file__).parent / "fixtures/smu/New GCM Model 5.smu", encoding="utf-8-sig"
    )
    routes = [{"input": tx, "output": rx} for tx in range(4) for rx in range(2)]
    with pytest.raises(ValueError, match="2 个输入、2 个输出、4 条"):
        check_downlink_channels(project, routes, 2600000000)
    actual_routes = [
        {"input": f"COMMON {tx}", "output": f"COMMON {rx}"}
        for tx in (1, 2)
        for rx in (3, 4)
    ]
    project["Channel Group 1"]["CenterFrequency"] = "2500000000 Hz"
    check_downlink_channels(project, actual_routes, 2600000000)
    project["Channel Group 1"]["CenterFrequency"] = "2600000000 Hz"
    project["Channel Group 0"]["CenterFrequency"] = "2500000000 Hz"
    with pytest.raises(ValueError, match="下行组频率"):
        check_downlink_channels(project, actual_routes, 2600000000)
    project.add_section("Channel Group 00")
    project["Channel Group 00"]["CenterFrequency"] = "2600000000 Hz"
    with pytest.raises(ValueError, match="编号不唯一"):
        check_downlink_channels(project, actual_routes, 2600000000)
