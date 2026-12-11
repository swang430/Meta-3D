"""模拟培训专用的两条直连支路，只提供接线设计，校准结果由操作员采集。"""
from app.models.instrument import InstrumentCategory
from app.models.lab_profile import LabProfile
from app.models.switch_topology import SwitchTopology
from app.services.bootstrap import Seeder, SeedResult
from app.services.bootstrap.demo_lab import DEMO_OTA_LAB_NAME
from app.services.topology_revisions import add_revision


def seed_wiring(db):
    lab = db.query(LabProfile).filter_by(name=DEMO_OTA_LAB_NAME).one()
    name = "培训双极化接线"
    if db.query(SwitchTopology.id).filter_by(chamber_id=lab.chamber_config_id, name=name).first():
        return SeedResult(inserted=0, skipped=1)
    switch = db.query(InstrumentCategory).filter_by(category_key="rfSwitch").one()
    nodes, edges = [], []
    for output, pol in enumerate(("V", "H"), start=1):
        cable, source, probe = f"training-{pol}", f"output-{output}", f"probe-{pol}"
        y = 100 * output
        nodes.extend([
            dict(id=source, type="ce_port", label=f"B1.{output}", position=dict(x=40, y=y),
                 params=dict(ports=["out"])),
            dict(id=probe, type="probe", label=f"探头 0 · {pol}", position=dict(x=400, y=y),
                 params=dict(ports=["in"], probe_id=0, polarization=pol,
                             rf_path_selection=dict(connection_ids=[cable], switch_mappings=[]))),
        ])
        edges.append(dict(id=cable, source=source, source_pin="out", target=probe, target_pin="in"))
    graph = SwitchTopology(name=name, chamber_id=lab.chamber_config_id, switch_category_id=switch.id,
                           revision=1, created_by="bootstrap:training_wiring", is_default=True, is_active=True, nodes=nodes, connections=edges,
                           operating_modes=[
                               dict(id="mimo_ota", name="MIMO OTA 测试", active_connections=[e["id"] for e in edges]),
                               dict(id="calibration", name="校准接线", active_connections=[]),
                           ])
    graph.update_statistics()
    db.add(graph)
    db.flush()
    add_revision(db, graph, "import")
    return SeedResult(inserted=1, skipped=0)


training_wiring_seeder = Seeder(name="training_wiring", version=1,
                                description="模拟培训用双极化接线图", run=seed_wiring)
