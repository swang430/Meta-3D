"""标准端口工程必须能离开工作台，并以同一批文件进入模拟执行。"""
import hashlib
import json
import os
import zipfile
from uuid import uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.api import mpdb_projects
from tests.test_road_test_executions import _isolated_db, _TestingSessionLocal

URL = "/api/v1/channel-assets/standard-cdl-projects"
ARGS = dict(name="端口验证", delay_spread_ns=150, speed_kmh=120, duration_s=0.01, seed=11)


def test_oversize_request_rejected_before_generation():
    response = TestClient(app).post(URL, json={**ARGS, "duration_s": 120, "speed_kmh": 350})
    assert response.status_code == 422, response.text


def test_download_contract_is_a_zip_file():
    get = app.openapi()["paths"][URL+"/{source}/{version}/package"]["get"]
    assert get["responses"]["200"].get("content", {}).get("application/zip", {}).get("schema") == {
        "type":"string", "format":"binary"}


def test_publishing_rejects_truncated_asc_even_with_matching_checksum(tmp_path):
    from app.api.standard_cdl_projects import publish, StandardConductedRequest
    stage = tmp_path/"stage"
    waveforms = stage/"waveforms"
    waveforms.mkdir(parents=True)
    raw = b"not an ASC\n"
    links = []
    for tx in range(4):
        for rx in range(2):
            name = f"CDLC_TX{tx}_RX{rx}_H.asc"
            (waveforms/name).write_bytes(raw)
            links.append(dict(tx=tx,rx=rx,file=name,sha256=hashlib.sha256(raw).hexdigest()))
    model = {k:v for k,v in ARGS.items() if k!="name"}
    manifest = dict(source_kind="standard_cdl_conducted",model_settings={**model,"clock_source":"时钟"},
                    mode="conducted",direction="downlink",tx_ports=list(range(4)),rx_ports=[0,1],links=links,
                    header=dict(carrier_hz=3.5e9,cir_count=17,taps=24,rate_hz=1600))
    (waveforms/"manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Header"):
        publish(stage, waveforms, StandardConductedRequest(**ARGS), tmp_path)


@pytest.mark.skipif(not os.getenv("CHANNEL_ENGINE_PATH"), reason="需要独立安装的 ChannelEgine")
def test_standard_port_project_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(mpdb_projects, "channel_data_root", lambda: tmp_path)
    client = TestClient(app)
    response = client.post(URL, json=ARGS)
    assert response.status_code == 201, response.text
    scene = response.json()
    assert "source_frames" not in scene and scene["source_kind"] == "standard_cdl_conducted"
    directory = tmp_path / "road-scenes" / scene["source_sha256"] / scene["version"]
    package = directory / "project.zip"
    assert hashlib.sha256(package.read_bytes()).hexdigest() == scene["package_sha256"]
    with zipfile.ZipFile(package) as z:
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["model_settings"]["delay_spread_ns"] == 150
        assert manifest["header"]["rate_hz"] > 778 and manifest["header"]["taps"] == 24
        assert (manifest["header"]["cir_count"]-1)/manifest["header"]["rate_hz"] == pytest.approx(.01)
        assert {(r["tx"],r["rx"]) for r in manifest["links"]} == {(t,r) for t in range(4) for r in range(2)}
        assert len({r["sha256"] for r in manifest["links"]}) == 8
        for link in manifest["links"]:
            raw = z.read(link["file"])
            assert hashlib.sha256(raw).hexdigest() == link["sha256"]
            rows = np.loadtxt(raw.splitlines()[12:])
            assert rows[0,3] == pytest.approx(.2099*150)
            assert rows[0,-3] == pytest.approx(8.6523*150)
            assert not np.allclose(rows[0,1::3], rows[-1,1::3])
    assert mpdb_projects._saved_scenes([])[0]["version"] == scene["version"]
    assert mpdb_projects.list_project_scenes() == []
    assert client.get(f"{URL}/{scene['source_sha256']}/{scene['version']}/package").content == package.read_bytes()
    again = client.post(URL, json=ARGS)
    assert again.status_code == 201 and again.json()["version"] == scene["version"]


@pytest.mark.skipif(not os.getenv("CHANNEL_ENGINE_PATH"), reason="需要独立安装的 ChannelEgine")
def test_simulated_wiring_reuses_only_ports_not_old_asset_or_level(tmp_path, monkeypatch):
    from app.services.road_test.road_project import RoadProjectReference, registrations_for_project, project_playback
    from app.api.road_test_conducted import mock_asset

    monkeypatch.setattr(mpdb_projects, "channel_data_root", lambda: tmp_path)
    scene = TestClient(app).post(URL, json=ARGS).json()
    ref = RoadProjectReference(**{k:scene[k] for k in ("version","source_sha256")})
    mapping = [dict(tx=t, rx=r, input_port=t, output_port=r) for t in range(1,5) for r in (1,2)]
    old = dict(kind="asc_manifest", asset_id=str(uuid4()), direction="downlink", sha256="a"*64,
               manifest_dir="/old-project", port_mapping=mapping, receiver_power_plan={"bogus":True})
    matches = registrations_for_project(ref, "conducted", [old, {**old,"kind":"smu"}])
    assert len(matches) == 1 and matches[0]["asset_id"] == scene["project_id"]
    new = matches[0]
    assert new["port_mapping"] == mapping and "receiver_power_plan" not in new
    from pathlib import Path
    asset = mock_asset(Path(new["manifest_dir"]), "端口验证")
    assert new["sha256"] == asset["sha256"] != old["sha256"]
    playback = project_playback(ref,"conducted",asset,matches)
    assert playback["model_settings"]["delay_spread_ns"] == 150
    assert playback["source_kind"] == scene["source_kind"] and "source_frames" not in playback
    with pytest.raises(ValueError):
        project_playback(ref, "conducted", {"mock_only":False}, [{"road_project_version":ref.version}])
    (tmp_path/"road-scenes"/ref.source_sha256/ref.version/"project.zip").write_bytes(b"tamper")
    with pytest.raises(ValueError):
        project_playback(ref,"conducted",asset,matches)


@pytest.mark.skipif(not os.getenv("CHANNEL_ENGINE_PATH"), reason="需要独立安装的 ChannelEgine")
def test_highway_select_start_and_archive(client, sample_topology_data, tmp_path, monkeypatch):
    import time
    from app.models.lab_profile import LabProfile
    from app.models.report import TestReport
    from app.services.pdf_generator import PDFGenerator
    from reportlab.platypus import Paragraph

    monkeypatch.setattr(mpdb_projects, "channel_data_root", lambda: tmp_path)
    scene = client.post(URL, json=ARGS).json()
    rt = "/api/v1/road-test"
    row = next(x for x in client.get(rt+"/test-channels").json() if x.get("project"))
    assert row["kind"] == scene["source_kind"] and row["modes"] == ["conducted"]
    scenario_id = "highway-high-speed-001"
    template = client.post(rt+"/conducted/prepare",json={"scenario_id":scenario_id}).json()
    data = sample_topology_data
    data["base_station"]["tx_ports"] = data["channel_emulator"]["input_ports"] = 4
    for p in (3,4):
        data["connections"].append(dict(data["connections"][0],connection_id=f"bs-{p}",source_port=p,target_port=p))
    topology = client.post(rt+"/topologies", json=data).json()["id"]
    assert client.post(rt+"/topologies/"+topology+"/validate").is_success
    old = dict(kind="asc_manifest",scenario_id=scenario_id, scenario_sha256=template["scenario_sha256"],
               scenario_version=template["scenario_version"], direction="downlink",topology_id=topology,
               asset_id=str(uuid4()), sha256="a"*64,manifest_dir="/not-used",
               port_mapping=[dict(tx=t,rx=r,input_port=t,output_port=r) for t in range(1,5) for r in (1,2)])
    with _TestingSessionLocal() as db:
        lab = LabProfile(name="独立模拟实验室",extra_metadata={"vrt_conducted":[old]})
        db.add(lab)
        db.commit()
        lid = str(lab.id)
    cap = client.get(f"{rt}/project-capabilities/{scene['source_sha256']}/{scene['version']}", params={"lab_id":lid}).json()
    assert cap["registrations"], cap
    match, = cap["registrations"]
    assert match["ready"], match["reasons"]
    assert match["selection"]["asset_id"] == scene["project_id"]
    record = client.post(rt+"/conducted/executions", json=match["selection"]).json()
    url = rt+"/executions/"+record["execution_id"]
    assert client.post(url+"/control", json={"action":"start"}).is_success
    for _ in range(100):
        if client.get(url+"/status").json()["status"] == "completed":
            break
        time.sleep(0.05)
    assert client.get(url+"/status").json()["status"] == "completed"
    archived = client.post(url+"/archive-report")
    assert archived.is_success, archived.text
    with _TestingSessionLocal() as db:
        stored = db.query(TestReport).one()
        setup = stored.content_data["conducted_setup"]
        assert setup["road_project"]["version"] == scene["version"]
        assert setup["playback"]["model_settings"] == scene["model_settings"]
        assert setup["asset"]["mock_only"] and len(setup["asset"]["links"]) == 8
        rendered = PDFGenerator()._generate_vrt_kpi_summary_section({}, {"conducted_setup": setup})
        text = " ".join(p.getPlainText() for p in rendered if isinstance(p, Paragraph))
        assert "150.0 ns" in text and "源轨迹时长" not in text
        for item in setup["asset"]["links"]:
            assert item["sha256"] in text
