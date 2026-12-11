"""只增加模拟实验室、探头和接线。不得在这里生成信道、校准或报告。"""

import json
import os
from pathlib import Path
from uuid import UUID

from app.api.road_test_conducted import _wiring_digest
from app.db.database import SessionLocal
from app.main import app
from app.models.chamber import ChamberConfiguration
from app.models.instrument import (
    InstrumentCategory,
    InstrumentConnection,
    InstrumentModel,
)
from app.models.lab_profile import LabProfile
from app.models.probe import Probe
from app.models.report import TestReport
from app.models.test_plan import TestExecution
from app.schemas.road_test import TopologyCreate
from app.services.road_test.network_topology_service import network_topology_service


def setup(design, cmw):
    from tests.conftest import sample_topology_data

    with SessionLocal() as db:
        assert db.query(TestExecution).count() == db.query(TestReport).count() == 0
        assert all(row.driver_mode == "mock" for row in db.query(InstrumentCategory))
        for index, category in enumerate(
            db.query(InstrumentCategory).order_by(InstrumentCategory.category_key)
        ):
            connection = (
                db.query(InstrumentConnection)
                .filter_by(category_id=category.id)
                .one_or_none()
            )
            if connection is None or connection.endpoint:
                continue
            connection.endpoint = f"192.0.2.{20 + index}"
            for item in db.query(LabProfile):
                item.instrument_bindings = [
                    {**b, "connection_endpoint": connection.endpoint}
                    if b["category_id"] == str(category.id)
                    else b
                    for b in item.instrument_bindings or []
                ]
        if cmw:
            from tests.test_p2_44_base_station_binding_resolver import _cmw_profile

            category = (
                db.query(InstrumentCategory).filter_by(category_key="baseStation").one()
            )
            model = (
                db.query(InstrumentModel)
                .filter_by(category_id=category.id, model="CMW500")
                .one()
            )
            category.selected_model_id = model.id
            connection = (
                db.query(InstrumentConnection).filter_by(category_id=category.id).one()
            )
            connection.connection_params = {
                "base_station_adapter_profile": _cmw_profile()
            }
            for item in db.query(LabProfile):
                item.instrument_bindings = [
                    {**b, "instrument_model_id": str(model.id)}
                    if b["category_id"] == str(category.id)
                    else b
                    for b in item.instrument_bindings or []
                ]
        chamber = ChamberConfiguration(
            id=UUID(design["chamber_id"]),
            name=design["chamber_name"],
            chamber_radius_m=4,
            quiet_zone_diameter_m=0.2,
            num_probes=len(design["probe_connections"]),
            num_polarizations=2,
            ce_num_ota_ports=32,
        )
        lab = LabProfile(
            id=UUID(design["lab_profile_id"]),
            name="隔离模拟实验室",
            chamber_config_id=chamber.id,
            instrument_bindings=db.query(LabProfile)
            .filter_by(name="PC06A2入口甲")
            .one()
            .instrument_bindings,
        )
        db.add_all([chamber, lab])
        for p in design["probe_connections"]:
            az, zen = design["probe_azimuth_zenith_deg"][p["index"]]
            for feed in p["feeds"].values():
                db.add(
                    Probe(
                        id=UUID(feed["probe_uuid"]),
                        chamber_config_id=chamber.id,
                        probe_number=feed["probe_number"],
                        ring=3,
                        polarization=feed["polarization"],
                        channel_port=int(feed["ce_port"][1:]),
                        position={
                            "azimuth": az,
                            "elevation": 90 - zen,
                            "radius": p["radius_m"],
                        },
                    )
                )
        db.flush()
        data = sample_topology_data.__wrapped__()
        data["name"] = "模拟四发两收接线"
        data["topology_type"] = "MIMO_4x2"
        data["base_station"]["tx_ports"] = data["channel_emulator"]["input_ports"] = 4
        for port in (3, 4):
            data["connections"].append(
                dict(
                    data["connections"][0],
                    connection_id=f"tx-{port}",
                    source_port=port,
                    target_port=port,
                )
            )
        t = network_topology_service.create(db, TopologyCreate.model_validate(data))
        t = network_topology_service.set_validation_result(db, t.id, True, [])
        lab.extra_metadata = {
            "conducted_wirings": {str(t.id): _wiring_digest(t)},
            "mpdb_ota_wiring_design": design,
        }
        if sys.argv[3] == "cdl":
            chamber = ChamberConfiguration(
                name="八端口模拟暗室",
                chamber_type="type_c",
                chamber_radius_m=4,
                num_probes=8,
                num_polarizations=1,
                probe_distribution="ring",
                quiet_zone_diameter_m=2,
                ce_num_ota_ports=8,
                freq_min_mhz=1700,
                freq_max_mhz=3800,
            )
            db.add(chamber)
            db.flush()
            for port in range(1, 9):
                db.add(
                    Probe(
                        chamber_config_id=chamber.id,
                        probe_number=port,
                        ring=3,
                        polarization="V",
                        position={
                            "azimuth": (port - 1) * 45,
                            "elevation": 0,
                            "radius": 4,
                        },
                        channel_port=port,
                        is_active=True,
                    )
                )
            db.add(LabProfile(name="双频段模拟实验室", chamber_config_id=chamber.id))
        db.commit()


if __name__ == "__main__":
    import sys
    from contextlib import asynccontextmanager

    import uvicorn
    from app.services.instrument_hal_service import get_hal_service, is_mock_driver

    assert os.environ["USE_MOCK_INSTRUMENTS"] == "true"
    assert (
        Path(os.environ["DATABASE_URL"].removeprefix("sqlite:///")).resolve()
        == Path.cwd() / "browser.sqlite"
    )
    if sys.argv[1] == "setup":
        setup(json.loads(Path(sys.argv[2]).read_text()), sys.argv[3] == "cmw")
    else:
        original = app.router.lifespan_context

        @asynccontextmanager
        async def checked(application):
            async with original(application):
                drivers = get_hal_service().drivers
                assert drivers and all(is_mock_driver(d) for d in drivers.values()), (
                    "存在未核实为模拟的驱动"
                )
                Path("drivers.json").write_text(
                    json.dumps(
                        {k: type(d).__name__ for k, d in drivers.items()}, indent=2
                    )
                )
                yield

        app.router.lifespan_context = checked
        uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]))
