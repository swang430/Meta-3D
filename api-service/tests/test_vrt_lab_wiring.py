import json
from uuid import UUID, uuid4

from app.models.lab_profile import LabProfile
from app.models.topology import Topology
from tests.test_road_test_executions import _isolated_db, _TestingSessionLocal


def test_lab_wiring_confirmed_without_project_or_scenario(client, sample_topology_data):
    with _TestingSessionLocal() as db:
        lab = LabProfile(id=uuid4(), name="无工程登记")
        db.add(lab)
        db.commit()
        lab_id = str(lab.id)
    data = sample_topology_data
    data["base_station"]["tx_ports"] = data["channel_emulator"]["input_ports"] = 4
    for i in (3, 4):
        data["connections"].append(dict(data["connections"][0], connection_id=f"bs-{i}", source_port=i, target_port=i))
    topology = client.post("/api/v1/road-test/topologies", json=data).json()["id"]
    client.post(f"/api/v1/road-test/topologies/{topology}/validate")
    url = "/api/v1/road-test/conducted/lab-wiring"
    request = dict(lab_profile_id=lab_id, topology_id=topology)
    preview = client.post(url, json=request)
    assert preview.is_success, preview.text
    assert not preview.json()["registered"] and len(preview.json()["port_mapping"]) == 8
    assert client.post(url, json={**request, "confirmed_preview": "0"*64}).status_code == 409
    confirmed = client.post(url, json={**request, "confirmed_preview": preview.json()["preview"]})
    assert confirmed.json()["registered"]
    assert client.post(url, json=request).json()["registered"]

    # 交换两条实际电缆，两套接线在端口数量上都满足四发两收。
    with _TestingSessionLocal() as db:
        row = db.get(Topology, UUID(topology))
        graph = json.loads(row.devices)
        wires = [c for c in graph["connections"] if c["connection_id"] in ("bs-3", "bs-4")]
        assert len(wires) == 2
        wires[0]["target_port"], wires[1]["target_port"] = wires[1]["target_port"], wires[0]["target_port"]
        row.devices = json.dumps(graph)
        db.commit()
    assert not client.post(url, json=request).json()["registered"]
    selected = {**request, "scenario_id": "highway-high-speed-001", "asset_id": str(uuid4()),
                "channel_reference": {"kind": "asc_manifest", "sha256": "a"*64},
                "road_project": {"source_sha256": "b"*64, "version": "c"*64}}
    response = client.post("/api/v1/road-test/conducted/prepare", json={**selected, "use_lab_wiring": True})
    assert response.is_success, response.text
    assert not response.json()["ready"]
    assert any("电缆已改变" in reason for reason in response.json()["reasons"])
    # 旧准备记录沿用原来的工程登记方式。两种选择均不能靠失效接线启动。
    previous = client.post("/api/v1/road-test/conducted/prepare", json=selected)
    assert previous.is_success, previous.text
    assert not previous.json()["ready"]
    assert all("电缆已改变" not in reason for reason in previous.json()["reasons"])



def test_device_file_requires_matching_version_digest_and_internal_ports():
    from types import SimpleNamespace
    from app.api import road_test_conducted as api
    from app.services.road_test.road_project import RoadProjectReference, TestChannelReference
    import pytest

    asset_id, digest, version = uuid4(), "a"*64, "b"*64
    mapping = [dict(tx=t, rx=r, input_port=t, output_port=r) for t in range(1,5) for r in (1,2)]
    selection = SimpleNamespace(asset_id=asset_id, channel_reference=TestChannelReference(kind="smu", sha256=digest),
                                road_project=RoadProjectReference(source_sha256="c"*64,version=version))
    entry = dict(asset_id=str(asset_id),sha256=digest,road_project_version=version,
                 direction="downlink",port_mapping=mapping)
    with _TestingSessionLocal() as db:
        lab = LabProfile(name="设备工程来源",extra_metadata={"vrt_conducted":[entry]})
        db.add(lab)
        db.commit()
        api.verified_device_mapping(db,selection,mapping)
        for change in (dict(sha256="0"*64),dict(road_project_version="0"*64),
                       dict(port_mapping=[{**r, "input_port":5-r["tx"]} for r in mapping])):
            lab.extra_metadata={"vrt_conducted":[{**entry,**change}]}
            db.commit()
            with pytest.raises(ValueError,match="八路端口分配"):
                api.verified_device_mapping(db,selection,mapping)
