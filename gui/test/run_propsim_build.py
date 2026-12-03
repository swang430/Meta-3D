"""从真实 4×2 MPDB 查已有设备文件，并从独立设备文件查看来源。使用隔离的模拟登记。"""

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright
from run_vrt_cdl import API, GUI, local_service
from vrt_cdl_workflow import select


from propsim_build_workflow import build_in_browser


def serve(root, port):
    db_path = root / "lab.sqlite"
    if (
        db_path.exists()
        or os.environ["DATABASE_URL"] != "sqlite:///" + str(db_path)
        or os.environ["USE_MOCK_INSTRUMENTS"] != "true"
    ):
        raise ValueError("设备目录回归只允许使用全新模拟数据库")
    import uvicorn
    from app.db.database import init_db, SessionLocal
    from app.main import app
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    from tests.test_smu_project_inventory import _OLD_SCD
    from app.models.chamber import ChamberConfiguration
    from app.models.probe import Probe
    from app.models.instrument import (
        InstrumentConnection,
        InstrumentCategory,
        InstrumentModel,
    )
    from tests.conftest import sample_topology_data
    from app.api import road_test_conducted as api
    from app.schemas.road_test import TopologyCreate
    from app.services.road_test.network_topology_service import (
        network_topology_service as net,
    )
    from uuid import UUID

    d = json.loads((root / "design.json").read_text())
    init_db()
    with SessionLocal() as db:
        chamber = ChamberConfiguration(
            id=UUID(d["chamber_id"]),
            name=d["chamber_name"],
            chamber_radius_m=4,
            quiet_zone_diameter_m=0.2,
            ce_num_ota_ports=32,
        )
        lab = LabProfile(
            id=UUID(d["lab_profile_id"]),
            name="隔离模拟实验室",
            chamber_config_id=chamber.id,
            extra_metadata={"mpdb_ota_wiring_design": d},
        )
        db.add_all([chamber, lab])
        for pos in d["probe_connections"]:
            az, zen = d["probe_azimuth_zenith_deg"][pos["index"]]
            for f in pos["feeds"].values():
                db.add(
                    Probe(
                        id=UUID(f["probe_uuid"]),
                        chamber_config_id=chamber.id,
                        probe_number=f["probe_number"],
                        ring=3,
                        position={
                            "azimuth": az,
                            "elevation": 90 - zen,
                            "radius": pos["radius_m"],
                        },
                        polarization=f["polarization"],
                        channel_port=int(f["ce_port"][1:]),
                    )
                )
        db.commit()
        payload = sample_topology_data.__wrapped__()
        payload["name"] = "四发两收完整接线"
        payload["base_station"]["tx_ports"] = payload["channel_emulator"][
            "input_ports"
        ] = 4
        for i in (3, 4):
            payload["connections"].append(
                dict(
                    payload["connections"][0],
                    connection_id=f"tx-{i}",
                    source_port=i,
                    target_port=i,
                )
            )
        t = net.create(db, TopologyCreate.model_validate(payload))
        t = net.set_validation_result(db, t.id, True, [])
        lab.extra_metadata = {
            **lab.extra_metadata,
            "conducted_wirings": {str(t.id): api._wiring_digest(t)},
        }
        db.commit()
        category = InstrumentCategory(
            category_key="channelEmulator",
            category_name="信道仿真器",
            driver_mode="mock",
        )
        db.add(category)
        db.flush()
        model = InstrumentModel(
            category_id=category.id, vendor="模拟", model="PROPSIM F64", capabilities={}
        )
        db.add(model)
        db.flush()
        category.selected_model_id = model.id
        connection = InstrumentConnection(
            endpoint="192.0.2.10",
            category_id=category.id,
            connection_params={
                "smu_project_scan": {
                    "local_mount_root": str(root / "vendor"),
                    "instrument_root": "D:/回归专用",
                }
            },
        )
        lab.instrument_bindings = [
            dict(
                category_id=str(category.id),
                instrument_model_id=str(model.id),
                connection_endpoint=connection.endpoint,
                driver_mode="mock",
                role="primary_channel_emulator",
            )
        ]
        db.add(connection)
        db.flush()
        for file in sorted((root / "vendor").glob("*.smu")):
            mode = file.stem
            data = file.read_bytes()
            path = "D:\\回归专用\\" + file.name
            asset = ChannelAsset(
                name="模拟构建文件 " + mode,
                source_type="vendor_file",
                allowed_targets=[],
                instrument_connection_id=connection.id,
                associated_file_path=path,
                bandwidth_mhz=40,
                center_frequency_hz=2565000000,
                payload={
                    "scd_config": dict(_OLD_SCD, arfcn=513000, band="N41", mimo="4x2"),
                    "smu_project_truth": dict(
                        schema_version=1,
                        primary_group=0,
                        size_bytes=len(data),
                        sha256=sha256(data).hexdigest(),
                        instrument_path=path,
                        center_frequencies_hz={"0": 2565000000},
                    ),
                },
            )
            db.add(asset)
        db.commit()
    uvicorn.run(app, host="127.0.0.1", port=port)


def exercise(page, url, mpdb_zip, root, scenes):
    page.on(
        "response",
        lambda r: (
            print("回登记", r.status, r.text()[:280], flush=True)
            if r.url.endswith("/propsim-build/return") or "/project-capabilities/" in r.url
            else None
        ),
    )
    page.goto(url)
    page.get_by_role("tab", name="信道工作台").click()
    page.locator("label").get_by_text("RT 动态", exact=True).click()
    panel = page.get_by_role("heading", name="从 MPDB 创建信道工程").locator(
        "xpath=../.."
    )
    with page.expect_response(
        lambda r: r.url.endswith("/mpdb-projects/import"), timeout=90000
    ) as imported:
        panel.locator("input[type=file]").first.set_input_files(mpdb_zip)
    assert all(
        imported.value.json()["source_sha256"] == s["source_sha256"] for s in scenes
    )
    page.get_by_role("tab", name="测试管理", exact=True).click()
    page.get_by_role("tab", name="虚拟路测").click()
    page.get_by_role("button", name="选择测试信道", exact=True).click()
    for scene in sorted(scenes, key=lambda s: s["mode"]):
        mode = scene["mode"]
        if mode == "ota":
            page.locator("label").get_by_text("OTA", exact=True).click()
        build_in_browser(
            page,
            scene,
            "隔离模拟实验室",
            "模拟构建文件 " + mode,
            root / "vendor" / (mode + ".smu"),
            root / "vendor" / "模拟配套文件.bin",
            root,
        )
        if mode == "conducted":
            with page.expect_response(lambda r: "/project-capabilities/" in r.url and "playback_mode=real" in r.url) as checked:
                page.locator("label").get_by_text("真机播放", exact=True).click()
            rows = checked.value.json()["registrations"]
            assert len(rows) == 1 and rows[0]["selection"]["channel_reference"]["kind"] == "smu", checked.value.text()
            assert rows[0]["selection"]["device_configuration_key"] and not rows[0]["ready"]
            expect(page.get_by_role("button", name="配置本次传导测试")).to_be_visible()
        else:
            expect(page.get_by_role("button", name="核对本次空口设备工程")).to_be_visible(timeout=30000)


def main(workflow=exercise):
    parser = argparse.ArgumentParser()
    parser.add_argument("mpdb_zip", type=Path)
    parser.add_argument("conducted", type=Path)
    parser.add_argument("ota", type=Path)
    parser.add_argument("chamber_design", type=Path)
    args = parser.parse_args()
    scenes = [
        json.loads((f / "scene.json").read_text()) for f in (args.conducted, args.ota)
    ]
    scene = scenes[0]
    with ZipFile(args.mpdb_zip) as archive:
        assert (
            sha256(archive.read("R0B0S0D.mpdb")).hexdigest() == scene["source_sha256"]
        )
    assert (len(scene["tx_ports"]), len(scene["rx_ports"]), scene["source_frames"]) == (
        4,
        2,
        38,
    )
    with TemporaryDirectory(prefix="vrt-device-catalog-") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        for scene, folder in zip(scenes, (args.conducted, args.ota)):
            dest = (
                root
                / "channels"
                / "road-scenes"
                / scene["source_sha256"]
                / scene["version"]
            )
            dest.mkdir(parents=True)
            for name in ("scene.json", "project.zip"):
                shutil.copyfile(folder / name, dest / name)
        shutil.copyfile(args.chamber_design, root / "design.json")
        (root / "vendor").mkdir()
        for mode in ("conducted", "ota"):
            outputs = 2 if mode == "conducted" else 32
            channels = range(4 * outputs)
            lines = [
                "[Device 0]",
                "Type=Base station",
                "TXAntennas=4",
                "[Device 1]",
                "Type=Mobile station",
                f"RXAntennas={outputs}",
                "[Link 0]",
                "Type=Downlink",
                "TXDevice=0",
                "RXDevice=1",
                "ChannelGroup=0",
                "[Channel Group 0]",
                "CenterFrequency=2565000000 Hz",
                "Channels=" + ",".join(map(str, channels)),
            ]
            for index in range(4):
                connector = str(index + 1) if mode == "conducted" else f"in{index + 1}"
                lines.extend(
                    (
                        f"[Input {index}]",
                        "Emulator=0",
                        "Unit=0",
                        f"Connector={connector}",
                    )
                )
            for index in range(outputs):
                connector = str(index + 1) if mode == "conducted" else f"B{index + 1}"
                lines.extend(
                    (
                        f"[Output {index}]",
                        "Emulator=0",
                        "Unit=0",
                        f"Connector={connector}",
                    )
                )
            for index in channels:
                lines.extend(
                    (
                        f"[Channel {index}]",
                        f"Input={index // outputs}",
                        f"Output={index % outputs}",
                        "CirSourceFile=模拟配套文件.bin",
                    )
                )
            (root / "vendor" / (mode + ".smu")).write_text(
                "\n".join(lines) + "\n", encoding="utf-8"
            )
        if workflow is not exercise:
            original = (root / "vendor" / "conducted.smu").read_bytes()
            (root / "vendor" / "另一份传导.smu").write_bytes(original + ";隔离工程第二份".encode())
        (root / "vendor" / "模拟配套文件.bin").write_bytes(b"simulation evidence only")
        env = {
            **os.environ,
            "USE_MOCK_INSTRUMENTS": "true",
            "BOOTSTRAP_ON_STARTUP": "true",
            "DATABASE_URL": "sqlite:///" + str(root / "lab.sqlite"),
            "META3D_CHANNEL_DATA_DIR": str(root / "channels"),
            "LOG_DIR": str(root / "logs"),
            "PYTHONPATH": str(API) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        }
        api = local_service(
            stack,
            root,
            "模拟实验室",
            env,
            [
                str(API / ".venv/bin/python"),
                str(Path(__file__).resolve()),
                "serve",
                tmp,
            ],
            API,
            "/api/openapi.json",
        )
        url = local_service(
            stack,
            root,
            "测试界面",
            {**env, "PC06A1_API_TARGET": api, "VRT_VITE_CACHE": str(root / "vite")},
            [
                str(GUI / "node_modules/.bin/vite"),
                "--config",
                "test/pc06a1Vite.config.mjs",
                "--configLoader",
                "runner",
                "--port",
            ],
            GUI,
            "/",
        )
        with sync_playwright() as runner:
            browser = runner.chromium.launch(channel="chrome")
            try:
                workflow(browser.new_page(), url, args.mpdb_zip, root, scenes)
            finally:
                browser.close()
    print(
        "已用四发两收数据从浏览器下载八路传导和 128 路暗室构建资料，核对每路内容，拒绝错版本，再登记隔离模拟设备文件。"
    )


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(Path(sys.argv[2]).resolve(), int(sys.argv[3]))
    else:
        main()
