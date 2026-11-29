from types import SimpleNamespace
from uuid import uuid4
import json
import zipfile

import pytest

from app.services.road_test import standard_cdl
from app.services.road_test.road_project import RoadProjectReference, registrations_for_project


def test_generated_channels_use_actual_files_and_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(standard_cdl.ce, "HARDWARE_ARTIFACTS_DIR", str(tmp_path))
    key = str(uuid4())
    directory = tmp_path / key
    directory.mkdir()
    raw = "***** Header *****\n2 CIRs\n1 Taps/CIR\n1000 CIR_Update_Rate\n3500000000 Carrier_Frequency\n***** Tap data *****\n0 1 0\n0 0 1\n"
    for tx in (1, 2):
        (directory / f"CDL-C_In{tx}_Out1.asc").write_text(raw)
    links, clock, _ = standard_cdl.read_waveforms(key, "CDL-C", 3.5e9, {1}, 2)
    assert len(links) == 2 and clock["full_duration_s"] == 0.001
    path = directory / links[0]["file"]
    path.write_text(raw.replace("0 0 1", "0 1 0"))
    changed, _, _ = standard_cdl.read_waveforms(key, "CDL-C", 3.5e9, {1}, 2)
    assert changed[0]["sha256"] != links[0]["sha256"]
    path.write_text(raw.replace("0 0 1", "0 nan 1"))
    with pytest.raises(ValueError, match="抽头数值无效"):
        standard_cdl.read_waveforms(key, "CDL-C", 3.5e9, {1}, 2)
    path.unlink()
    with pytest.raises(ValueError, match="全部输出端口"):
        standard_cdl.read_waveforms(key, "CDL-C", 3.5e9, {1}, 2)


def test_rt_mode_checked_in_scene_and_package(tmp_path, monkeypatch):
    from app.api import mpdb_projects
    ref = RoadProjectReference(source_sha256="a"*64, version="b"*64)
    directory = tmp_path / ref.source_sha256 / ref.version
    directory.mkdir(parents=True)
    monkeypatch.setattr(mpdb_projects, "_scene_library", lambda: tmp_path)
    (directory / "scene.json").write_text(json.dumps({"mode":"conducted"}))
    with pytest.raises(ValueError, match="传导.*OTA"):
        registrations_for_project(ref, "ota", [])
    with zipfile.ZipFile(directory / "project.zip", "w") as archive:
        archive.writestr("manifest.json", json.dumps({"mode":"ota", "direction":"downlink"}))
    with pytest.raises(ValueError, match="OTA.*传导"):
        registrations_for_project(ref, "conducted", [{"kind":"asc_manifest"}])


def test_simulated_generation_service_cannot_supply_standard_waveforms(monkeypatch):
    import asyncio
    async def placeholder(self, **kwargs):
        assert kwargs["cluster_model_name"] == "CDL-C" and kwargs["input_mode"] == "standard"
        return SimpleNamespace(success=True, asc_files_path="dummy", mock_waveform=True)
    monkeypatch.setattr(standard_cdl.ce.ChannelEngineClient, "synthesize_hardware_pipeline", placeholder)
    setup = dict(asset={"model":"CDL-C","tx_count":4,"condition":"NLOS"}, scenario_snapshot={"route":{"total_distance_m":3,"duration_s":2}},
                 chamber_id=str(uuid4()), operating_frequency_mhz=3500)
    with pytest.raises(ValueError, match="占位波形"):
        asyncio.run(standard_cdl.generate(None, setup))


def test_standard_tx_and_explicit_condition():
    station = SimpleNamespace(bs_id="A", antenna_config="4T4R")
    scene = SimpleNamespace(base_stations=[station, SimpleNamespace(bs_id="B", antenna_config="2T2R")])
    asset = SimpleNamespace(payload={"cdl_model_name":"CDL-D"}, is_los=True, ue_velocity_mps=None, k_factor_db=None)
    with pytest.raises(ValueError, match="一座发射基站"):
        standard_cdl.model_settings(asset, scene, None)
    settings = standard_cdl.model_settings(asset, scene, "A")
    assert settings["tx_count"] == 4 and settings["condition"] == "LOS"
    asset.payload["cdl_model_name"] = "CDL-D NLOS"
    with pytest.raises(ValueError, match="视距条件"):
        standard_cdl.model_settings(asset, scene, "B")
    asset.k_factor_db = 3
    with pytest.raises(ValueError, match="K 因子"):
        standard_cdl.model_settings(asset, scene, "A")
