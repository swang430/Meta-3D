from app.config import settings
from tests.test_road_test_executions import _isolated_db

ROOT = "/api/v1/road-test"


def test_empty_catalog_names_actual_storage_and_database(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "meta3d_channel_data_dir", tmp_path)
    response = client.get(ROOT + "/test-channel-library")
    assert response.status_code == 200
    library = response.json()
    assert library["channels"] == []
    assert library["directory"] == str(tmp_path.resolve())
    assert "sqlite" in library["database"]
    assert library["read_errors"] == []
    broken = tmp_path / "road-scenes" / ("a"*64) / ("b"*64)
    broken.mkdir(parents=True)
    (broken/"scene.json").write_text("broken")
    assert client.get(ROOT + "/test-channel-library").json()["read_errors"]


def test_missing_prerequisites_defer_mapping_and_calibration(client):
    scenario = client.get(ROOT+"/scenarios").json()[0]["id"]
    result = client.post(ROOT+"/conducted/prepare", json={"scenario_id":scenario}).json()
    assert not result["ready"]
    assert any("接线登记待核对" in s for s in result["pending_checks"])
    assert all("八路登记" not in s for s in result["reasons"])


def test_wiring_preview_does_not_register_or_overwrite_conflicts(client, sample_topology_data):
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    from tests.test_road_test_executions import _TestingSessionLocal
    from tests.test_smu_project_inventory import _OLD_SCD

    data = sample_topology_data
    data["base_station"]["tx_ports"] = data["channel_emulator"]["input_ports"] = 4
    for port in (3, 4):
        data["connections"].append(dict(data["connections"][0], connection_id=f"bs-{port}", source_port=port, target_port=port))
    topology_id = client.post(ROOT+"/topologies", json=data).json()["id"]
    digest, path = "ab"*32, "route.smu"
    with _TestingSessionLocal() as db:
        lab = LabProfile(name="传导准备", extra_metadata={"preserve":"untouched"})
        asset = ChannelAsset(name="已扫描传导工程", source_type="vendor_file", allowed_targets=[], associated_file_path=path,
                             center_frequency_hz=3600000000, payload={"scd_config":dict(_OLD_SCD, mimo="4x2"),
                             "smu_project_truth":{"schema_version":1,"primary_group":0,"sha256":digest,"size_bytes":10,
                             "instrument_path":path,"center_frequencies_hz":{"0":3600000000}}})
        db.add_all([asset,lab])
        db.commit()
        lab_id = lab.id
        request = dict(lab_profile_id=str(lab.id), asset_id=str(asset.id), scenario_id="3gpp-uma-handover-001",
                       topology_id=topology_id, sha256=digest)
    url = ROOT+"/conducted/wiring"
    assert client.post(url,json=request).status_code == 409
    assert client.post(f"{ROOT}/topologies/{topology_id}/validate").json()["is_valid"]
    preview = client.post(url,json=request).json()
    assert not preview["registered"] and len(preview["port_mapping"])==8
    assert client.post(url,json=dict(request, confirmed_preview="ff"*32)).status_code==409
    with _TestingSessionLocal() as db:
        assert db.get(LabProfile,lab_id).extra_metadata=={"preserve":"untouched"}
    for _ in range(2):
        assert client.post(url,json=dict(request,confirmed_preview=preview["preview"])).json()["registered"]
    with _TestingSessionLocal() as db:
        lab = db.get(LabProfile,lab_id)
        entries = lab.extra_metadata["vrt_conducted"]
        assert lab.extra_metadata["preserve"]=="untouched" and len(entries)==1
        lab.extra_metadata = dict(lab.extra_metadata,vrt_conducted=[dict(entries[0],port_mapping=list(reversed(entries[0]["port_mapping"])),
                                                                        topology_sha256="cd"*32)])
        db.commit()
    revised = client.post(url,json=request).json()
    assert not revised["registered"] and len(revised["port_mapping"]) == 8
    assert client.post(url,json=dict(request,confirmed_preview=revised["preview"])).json()["registered"]
    with _TestingSessionLocal() as db:
        lab = db.get(LabProfile,lab_id)
        entries = lab.extra_metadata["vrt_conducted"]
        assert len(entries)==1
        lab.extra_metadata = dict(lab.extra_metadata,vrt_conducted=[dict(entries[0],sha256="aa"*32)])
        db.commit()
    assert client.post(url,json=request).status_code==409

def test_standalone_simulated_manifests_keep_scope(client):
    from uuid import uuid4
    from app.models.lab_profile import LabProfile
    from tests.test_road_test_executions import _TestingSessionLocal

    asset_id = str(uuid4())
    digest = "ad"*32
    with _TestingSessionLocal() as db:
        db.add(LabProfile(name="独立模拟清单", extra_metadata={
            "vrt_conducted":[dict(kind="asc_manifest",direction="downlink",asset_id=asset_id,sha256=digest)],
            "vrt_ota":[dict(kind="ota_manifest",direction="downlink",asset_id=asset_id,sha256=digest)]}))
        db.commit()
    options = client.get(ROOT+"/test-channel-library").json()["channels"]
    assert {tuple(r["modes"]) for r in options if r["kind"]=="manifest" and r["id"]==asset_id and r["sha256"]==digest}=={("ota",),("conducted",)}
    mismatch = dict(scenario_id="3gpp-uma-handover-001",asset_id=asset_id,channel_reference={"kind":"ota_manifest","sha256":digest})
    assert client.post(ROOT+"/conducted/prepare",json=mismatch).status_code==409
