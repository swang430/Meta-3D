import hashlib
import json
from datetime import datetime, timezone
from app.config import settings
import os
from uuid import uuid4
from zipfile import ZipFile

from app.api import mpdb_projects
from app.models.channel_asset import ChannelAsset
from app.models.lab_profile import LabProfile
from tests.test_road_test_executions import _isolated_db, _TestingSessionLocal
from tests.test_smu_project_inventory import _OLD_SCD


def test_catalog_uses_file_identity_and_keeps_unverified_smu_visible(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "meta3d_channel_data_dir", tmp_path / "persistent")
    digest = "ab" * 32
    path = "file.SMU"
    with _TestingSessionLocal() as db:
        model = ChannelAsset(name="CDL-C", source_type="standard_3gpp", allowed_targets=[], payload={})
        known = ChannelAsset(name="已扫描", source_type="vendor_file", allowed_targets=[],
            associated_file_path=path, center_frequency_hz=3600000000, payload={
                "scd_config": dict(_OLD_SCD, mimo="4x2"),
                "smu_project_truth":{"schema_version":1, "primary_group":0, "sha256":digest, "size_bytes":17,
                                     "instrument_path":path, "center_frequencies_hz":{"0":3600000000}}})
        unknown = ChannelAsset(name="已登记待核验", source_type="vendor_file", allowed_targets=[],
                               payload={}, associated_file_path="unverified.smu")
        db.add_all([model, known, unknown]); db.flush()
        registration = dict(asset_id=str(known.id), direction="downlink", sha256=digest)
        db.add(LabProfile(name="模式登记", extra_metadata={
            "vrt_conducted":[registration],
            "vrt_ota":[dict(registration, sha256="cd"*32), dict(registration, kind="ota_manifest")]}))
        db.commit()
        selection = {"scenario_id":"3gpp-uma-handover-001", "asset_id":str(known.id),
                     "channel_reference":{"kind":"smu","sha256":"cd"*32}}
    for mode in ("ota", "conducted"):
        response = client.post(f"/api/v1/road-test/{mode}/prepare", json=selection)
        assert response.status_code == 409 and "摘要已改变" in response.json()["detail"]
    rows = {r["name"]:r for r in client.get("/api/v1/road-test/test-channels").json()}
    assert rows["CDL-C"]["modes"] == ["ota"]
    assert rows["已扫描"]["modes"] == ["conducted"]
    assert rows["已登记待核验"]["modes"] == []
    assert "扫描摘要" in rows["已登记待核验"]["reason"]


def test_saved_and_generated_project_listed_once_after_working_directory_changes(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "meta3d_channel_data_dir", tmp_path / "persistent")
    source, project = uuid4(), uuid4()
    folder = mpdb_projects.project_storage() / str(source)
    folder.mkdir()
    raw = b"source"
    with ZipFile(folder / "source.zip", "w") as a:
        a.writestr("R0B0S0D.mpdb",raw)
    timing = dict(frame_ids=[0],tx_ports=[0],rx_ports=[0],source_times_s=None,time_source=None)
    monkeypatch.setattr(mpdb_projects, "_read_source_evidence", lambda folder: (hashlib.sha256(raw).hexdigest(), timing))
    (folder / "timing.json").write_text(json.dumps(dict(timing, source_times_s=[0,9999])))
    with ZipFile(folder / f"{project}.zip", "w") as a:
        a.writestr("manifest.json",json.dumps(dict(source={"mpdb":hashlib.sha256(raw).hexdigest()},
            mode="conducted",direction="downlink",frames=[0],header={"carrier_hz":2e9},
            links=[dict(tx=0,rx=0,file="wave.asc",sha256=hashlib.sha256(b"wave").hexdigest())])))
        a.writestr("wave.asc",b"wave")
    def rows():
        return [r for r in client.get("/api/v1/road-test/test-channels").json() if r["kind"]=="mpdb"]
    broken = mpdb_projects.project_storage() / str(uuid4())
    broken.mkdir()
    (broken / "timing.json").write_text("null")
    os.utime(folder, (1,1))
    os.utime(folder / f"{project}.zip", (100,100))
    monkeypatch.chdir(tmp_path)
    assert len(rows()) == 1 and rows()[0]["project"]["project_id"] == str(project)
    candidate = rows()[0]["project"]
    assert candidate["carrier_hz"] == 2e9 and candidate.get("generated_at") is None
    assert datetime.fromisoformat(candidate["package_modified_at"]) == datetime.fromtimestamp(100, timezone.utc)
    saved = mpdb_projects.register_scene(source,project,mpdb_projects.SceneName(name="固定版本"))
    assert saved["source_times_s"] is None
    assert [(r["name"],r["modes"]) for r in rows()] == [("固定版本",["conducted"])]
    archived = mpdb_projects._scene_library() / saved["source_sha256"] / saved["version"] / "project.zip"
    os.utime(archived, (101,101))
    listed = rows()[0]["project"]
    assert listed.get("generated_at") is None
    assert datetime.fromisoformat(listed["package_modified_at"]) == datetime.fromtimestamp(101, timezone.utc)
    archived.unlink()
    assert rows()[0]["reason"] == "已保存的工程文件缺失。"
    assert rows()[0]["project"].get("package_modified_at") is None
    mpdb_projects.register_scene(source, project, mpdb_projects.SceneName(name="固定版本"))
    assert rows()[0]["reason"] is None
    assert mpdb_projects._file_digest(archived) == saved["package_sha256"]
