"""为 CDL 界面回归启动隔离的模拟实验室。只接受测试运行器新建的目录。"""
import asyncio
import os
import sys
from pathlib import Path

import uvicorn


def main(seed_history=None):
    directory = Path(sys.argv[1]).resolve()
    database = directory / "lab.sqlite"
    if database.exists() or os.environ["DATABASE_URL"] != "sqlite:///" + str(database):
        raise ValueError("界面测试需要新建的隔离数据库")
    from app.main import app
    from app.db.database import init_db, SessionLocal
    from app.api.road_test import create_scenario
    from app.data.scenario_library import get_scenario_by_id
    from app.models.chamber import ChamberConfiguration
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    from app.models.probe import Probe
    from app.schemas.road_test import ScenarioCreate
    from app.services import channel_engine_client

    init_db()
    channel_engine_client.HARDWARE_ARTIFACTS_DIR = str(directory / "waveforms")
    with SessionLocal() as db:
        if seed_history is not None:
            seed_history(db)
        chamber = ChamberConfiguration(name="模拟暗室", chamber_type="type_c", chamber_radius_m=4,
            num_probes=8, num_polarizations=1, probe_distribution="ring", quiet_zone_diameter_m=2,
            ce_num_ota_ports=8, freq_min_mhz=3000, freq_max_mhz=4000)
        db.add(chamber)
        db.flush()
        mapping = []
        for port in range(1, 9):
            position = dict(azimuth=(port-1)*45, elevation=0, radius=4)
            probe = Probe(chamber_config_id=chamber.id, probe_number=port, ring=3, polarization="V",
                position=position if port != 3 else {"azimuth":90,"elevation":0},
                channel_port=port, is_active=port != 8)
            db.add(probe)
            db.flush()
            mapping.append(dict(probe_id=str(probe.id), output_port=port, polarization="V", position=position))
        registration = dict(kind="cdl_mock_calibration", name="仅覆盖中心 20 MHz", chamber_id=str(chamber.id),
            direction="downlink", probe_mapping=mapping, calibration=dict(mock_only=True,
            frequency_min_mhz=3490, frequency_max_mhz=3510, bandwidth_mhz=40,
            quiet_zone_diameter_m=2, valid_until="2099-01-01T00:00:00Z"))
        db.add(LabProfile(name="OTA模拟实验室", chamber_config_id=chamber.id,
                          extra_metadata={"vrt_ota":[registration]}))
        db.add(ChannelAsset(name="浏览器 CDL-C", source_type="standard_3gpp", allowed_targets=["asc_baked"],
                            payload={"cdl_model_name":"UMa CDL-C NLOS"}))
        db.add(ChannelAsset(name="回归未扫描的传导工程", source_type="vendor_file",
            associated_file_path=r"D:\User Emulations\rt2565-conducted.smu", center_frequency_hz=2565e6,
            bandwidth_mhz=100, allowed_targets=["vendor_file"], payload={"scd_config":{"band":"n41","mimo":"4x2"}}))
        db.add(LabProfile(name="回归传导实验室", extra_metadata={"vrt_conducted":[{
            "kind":"asc_manifest", "direction":"downlink", "asset_id":"66359398-1a6d-41db-8940-cfa8103ff28d",
            "sha256":"a"*64, "name":"回归传导模拟清单",
        }]}))
        db.commit()
        scene = get_scenario_by_id("3gpp-uma-handover-001").model_dump()
        scene["name"] = "校准复用道路"
        asyncio.run(create_scenario(ScenarioCreate.model_validate(scene), db))
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]))


if __name__ == "__main__":
    main()
