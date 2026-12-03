from uuid import uuid4

from app.models.channel_asset import ChannelAsset
from app.models.lab_profile import LabProfile
from tests.test_road_test_executions import _isolated_db, _TestingSessionLocal
from tests.test_smu_project_inventory import _OLD_SCD


def test_catalog_preserves_mode_digest_and_explicit_version(client, monkeypatch):
    from app.api import mpdb_projects
    asset_id = str(uuid4())
    source, version, other_version, digest = (ch * 64 for ch in "abcd")
    saved = dict(name="道路原包", source_sha256=source, version=version, mode="conducted",
                 tx_ports=[0,1,2,3], rx_ports=[0,1], source_id=str(uuid4()), project_id=str(uuid4()),
                 source_frames=38, available=True)
    monkeypatch.setattr(mpdb_projects, "_saved_scenes", lambda errors: [saved, {**saved,"version":other_version}])
    monkeypatch.setattr(mpdb_projects, "_generated_scenes", lambda *a: [])
    with _TestingSessionLocal() as db:
        from uuid import UUID
        path = "D:/同名工程.smu"
        asset = ChannelAsset(id=UUID(asset_id),name="文件甲", source_type="vendor_file",
            allowed_targets=[], associated_file_path=path, center_frequency_hz=3600000000,
            payload={"scd_config":dict(_OLD_SCD,mimo="4x2"), "smu_project_truth":{
                "schema_version":1,"primary_group":0,"size_bytes":12,"instrument_path":path,
                "center_frequencies_hz":{"0":3600000000},"sha256":digest}})
        entry = dict(asset_id=asset_id, direction="downlink", sha256=digest, topology_id=str(uuid4()),
                     road_project_version=version)
        for name, change in [("实验室甲", {}), ("摘要已换", {"sha256":"e"*64}),
                             ("模拟清单", {"kind":"asc_manifest"}), ("独立工程", {"road_project_version":None})]:
            db.add(LabProfile(name=name,extra_metadata={"vrt_conducted":[{**entry,**change}]}))
        db.add(asset)
        db.commit()
    response = client.get("/api/v1/road-test/test-channel-library").json()
    rows = response["device_configurations"]
    assert {(r["lab_name"],r["version"]) for r in rows} == {("实验室甲",version),("独立工程",None)}
    linked = next(r for r in rows if r["version"])
    assert (linked["source_sha256"],linked["asset_id"],linked["asset_sha256"],linked["mode"]) == (source,asset_id,digest,"conducted")
    assert next(r for r in rows if not r["version"])["source_sha256"] is None


def test_link_requires_same_scanned_file_and_saved_waveforms(client, monkeypatch, tmp_path):
    import hashlib
    import json
    from app.api import mpdb_projects
    from app.services.road_test.device_projects import configuration_key
    from app.services import smu_project_inventory
    monkeypatch.setattr(mpdb_projects, "_scene_library", lambda: tmp_path)
    from zipfile import ZipFile
    from app.models.probe import Probe
    from app.models.chamber import ChamberConfiguration
    source, smu = "a"*64,"d"*64
    lab_id,chamber_id = uuid4(),uuid4()
    position = dict(azimuth=0,elevation=12.3,radius=4)
    feeds = {}
    mapping = []
    probes = []
    for port,(pol,basis) in enumerate([("V","theta"),("H","phi")],1):
        probe_id = uuid4()
        probes.append(Probe(id=probe_id,probe_number=port,ring=3,position=position,
                            chamber_config_id=chamber_id,polarization=pol,channel_port=port))
        feeds[basis] = dict(probe_uuid=str(probe_id),ce_port=f"B{port}",polarization=pol)
        mapping.append(dict(probe_id=str(probe_id),output_port=port,position=position,polarization=pol))
    geometry=dict(lab_profile_id=str(lab_id),chamber_id=str(chamber_id),probe_azimuth_zenith_deg=[[0,90-position["elevation"]]],
                  probe_connections=[dict(index=0,radius_m=4,feeds=feeds)])
    geometry.update(geometry_source="chamber_wiring_design",tx_inputs={"0":"in1"},input_wiring={"in1":{
        "id":"input","source":"基站","source_pin":"DL1","target":"F64","target_pin":"in1"}},
        fit_points_m=[[0,0,0]],check_points_m=[[0.1,0,0]])
    for number,row in enumerate(feeds.values(),1):
        row.update(probe_number=number,value_db=None,measurement_provenance="unverified")
    raw = json.dumps(dict(source_sha256=source, mode="ota", direction="downlink",header={"carrier_hz":3600000000},
                          geometry=geometry,tx_ports=[0])).encode()
    package=tmp_path/"waveforms.zip"
    with ZipFile(package,"w") as archive:
        for role in ("baseline","dynamic"):
            archive.writestr(role+"/manifest.json",raw)
    digest=hashlib.sha256(package.read_bytes()).hexdigest()
    version=mpdb_projects.waveform_version([raw,raw],{},digest)
    folder=tmp_path/source/version
    folder.mkdir(parents=True)
    package=package.rename(folder/"project.zip")
    scene = dict(name="下行样本",mode="ota",direction="downlink",source_sha256=source,version=version,
                 package_sha256=digest,carrier_hz=3600000000)
    (folder/"scene.json").write_text(json.dumps(scene))
    with _TestingSessionLocal() as db:
        asset = ChannelAsset(name="隔离测试文件", source_type="vendor_file", allowed_targets=[],
                             center_frequency_hz=3600000000,payload={})
        db.add_all([asset,ChamberConfiguration(id=chamber_id,name="模拟暗室",chamber_radius_m=4,quiet_zone_diameter_m=1,is_active=True,ce_num_ota_ports=2),*probes]); db.flush()
        entry = dict(asset_id=str(asset.id),sha256=smu,direction="downlink",chamber_id=str(chamber_id),probe_mapping=mapping)
        lab = LabProfile(id=lab_id,chamber_config_id=chamber_id,name="隔离测试暗室",extra_metadata={"vrt_ota":[entry],"mpdb_ota_wiring_design":geometry})
        db.add(lab); db.commit()
        request = dict(mode="ota",asset_id=str(asset.id),asset_sha256=smu,lab_id=str(lab.id),
                       configuration_key=configuration_key(lab.id,"ota",entry),source_sha256=source,version=version,
                       package_sha256=digest,evidence="隔离回归构建记录")
    path="/api/v1/road-test/device-project-origins"
    assert client.post(path,json=request).status_code == 409
    monkeypatch.setattr(smu_project_inventory,"verify_channel_asset_smu_project_bytes",lambda db,asset:smu)
    assert client.post(path,json={**request,"configuration_key":"e"*64}).status_code == 409
    assert client.post(path,json={**request,"package_sha256":"e"*64}).status_code == 409
    for _ in range(2):
        response = client.post(path,json=request)
        assert response.status_code == 200, response.text
    with _TestingSessionLocal() as db:
        metadata = db.query(LabProfile).one().extra_metadata
        from app.models.device_project_origin import DeviceProjectOrigin
        origin = db.get(DeviceProjectOrigin,request["configuration_key"]).record
        assert origin["checked_at"]
        assert {key:origin[key] for key in request} == request
        assert metadata["vrt_ota"] == [entry]
    from app.services.road_test.device_projects import catalog
    with _TestingSessionLocal() as db:
        lab=db.query(LabProfile).one()
        channel=dict(id=request["asset_id"],kind="smu",sha256=smu,name="隔离测试文件")
        rows=catalog(db,[(lab,"ota",entry)],[channel],[scene],[])
        assert rows[0]["source_available"]
        import zlib
        with monkeypatch.context() as patch:
            def unreadable(*args):
                raise zlib.error("压缩数据损坏")
            patch.setattr(ZipFile, "read", unreadable)
            problems = []
            unavailable = catalog(db,[(lab,"ota",entry)],[channel],[scene],problems)
            assert not unavailable[0]["source_available"] and problems

        origin=db.get(DeviceProjectOrigin,request["configuration_key"])
        original=origin.record
        origin.record={**original,"asset_sha256":"e"*64};db.flush()
        errors=[]
        assert not catalog(db,[(lab,"ota",entry)],[channel],[scene],errors)[0]["source_available"]
        assert errors
        origin.record=original;db.commit()
        db.query(Probe).first().channel_port=27
        db.commit()
    assert client.post(path,json=request).status_code == 409
    with ZipFile(package,"a") as archive:
        archive.writestr("changed.txt","已换包")
    changed=hashlib.sha256(package.read_bytes()).hexdigest()
    (folder/"scene.json").write_text(json.dumps({**scene,"package_sha256":changed}))
    assert client.post(path,json={**request,"package_sha256":changed}).status_code == 409
    (folder/"scene.json").write_text("[]")
    assert client.post(path,json=request).status_code == 409
