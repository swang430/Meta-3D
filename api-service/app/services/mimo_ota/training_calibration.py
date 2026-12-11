"""培训库中外接源的模拟通路损耗，仅供本机全模拟执行生成 ASC。"""
from datetime import datetime
import math
from uuid import UUID

from app.hal.base_station_compatibility import canonical_payload_digest
from app.models.chamber import ChamberConfiguration
from app.models.external_source_calibration import ExternalSourceCalibrationSession
from app.models.switch_topology import SwitchTopology
from app.services.calibration.replacement import current_events, replacement_conflict
from app.services.mimo_ota.route_calibration_freeze import frozen_route_output_ports

KEY = "training_waveform_calibration"


def select_training_calibration(db, frozen):
    """只选同一实验室、同一修订、同一接法、同一频点的完整模拟采集。"""
    rows = frozen["route_entries"]
    if not rows or any(row["source_kind"] != "unavailable" for row in rows):
        return None
    topology = db.get(SwitchTopology, UUID(frozen["topology_id"]))
    chamber = db.get(ChamberConfiguration, UUID(frozen["chamber_id"]))
    if not topology or not chamber or not topology.is_active:
        return None
    try:
        ports = frozen_route_output_ports(frozen, chamber.num_probes, chamber.num_polarizations)
    except ValueError:
        return None
    if sorted(ports) != list(range(1, chamber.num_probes * chamber.num_polarizations + 1)):
        return None
    sessions = db.query(ExternalSourceCalibrationSession).filter_by(
        lab_id=UUID(frozen["lab_profile_id"]), topology_id=topology.id,
        topology_revision=topology.revision, operating_mode=frozen["operating_mode"],
        stage="completed", measurement_provenance="simulated",
    ).order_by(ExternalSourceCalibrationSession.updated_at.desc(),
               ExternalSourceCalibrationSession.id.desc()).all()
    candidates = {}
    for session in sessions:
        for point in session.session_payload.get("route_readings", {}).values():
            if point.get("frequency_mhz") == frozen["frequency_mhz"] and point.get("provenance") == "simulated":
                candidates.setdefault((session.chain_id, session.route_digest, session.ce_port,
                                       session.probe_id, session.polarization), (session, point))
    events = current_events(db, chamber.id)
    inputs = []
    references = set()
    for row, port in zip(rows, ports):
        key = tuple(row[k] for k in ("chain_id", "route_digest", "ce_port", "probe_id", "polarization"))
        if key not in candidates:
            return None
        session, point = candidates[key]
        reference = tuple((session.session_payload.get(field) or "").strip() for field in
                          ("reference_antenna_description", "reference_antenna_position"))
        references.add(reference)
        if not all(reference) or len(references) != 1:
            return None
        loss = point.get("net_loss_db")
        if type(loss) not in (int, float) or not math.isfinite(loss):
            return None
        measured = datetime.fromisoformat(point["measured_at"].replace("Z", "+00:00"))
        if replacement_conflict(events, topology.id, frozen["operating_mode"], session.chain_id,
                                session.route_digest, measured):
            return None
        inputs.append(dict(port_id=port, chain_id=session.chain_id, source_id=str(session.id),
                           cable_loss_db=loss, probe_gain_dbi=0.0, cable_phase_deg=0.0,
                           measured_at=point["measured_at"], route_digest=session.route_digest))
    return dict(route_snapshot=frozen["digest"], revision=topology.revision,
                frequency_mhz=frozen["frequency_mhz"], provenance="simulated",
                reference_antenna_description=reference[0], reference_antenna_position=reference[1],
                formal_eligible=False, entries=inputs)


def waveform_entries(db, saved, frozen, current_entries):
    """执行前复核换线和拓扑；使用建用例执行时保存的值，不用后来采集的数值替换。"""
    body = dict(saved)
    digest = body.pop("digest", None)
    if digest != canonical_payload_digest(body) or body["route_snapshot"] != frozen["digest"]:
        raise ValueError("培训校准与本次执行不符，请重新准备测试。")
    if not all(isinstance(body.get(key), str) and body[key].strip()
               for key in ("reference_antenna_description", "reference_antenna_position")):
        raise ValueError("培训校准缺少参考天线或参考位置，请重新准备测试。")
    topology = db.get(SwitchTopology, UUID(frozen["topology_id"]))
    if not topology or not topology.is_active or topology.revision != body["revision"]:
        raise ValueError("培训接线已经更新，请重新校准并准备测试。")
    chamber = db.get(ChamberConfiguration, UUID(frozen["chamber_id"]))
    if chamber is None or topology.chamber_id != chamber.id:
        raise ValueError("本次暗室与已保存的培训校准不符。")
    ports = frozen_route_output_ports(frozen, chamber.num_probes, chamber.num_polarizations)
    expected = list(range(1, chamber.num_probes * chamber.num_polarizations + 1))
    routes = [(row["chain_id"], port) for row, port in zip(frozen["route_entries"], ports)]
    saved_routes = [(row["chain_id"], row["port_id"]) for row in body["entries"]]
    if (sorted(ports) != expected or sorted(row["port_id"] for row in current_entries) != expected
            or saved_routes != routes):
        raise ValueError("当前暗室的探头和极化端口与培训校准不符，请重新准备测试。")
    events = current_events(db, topology.chamber_id)
    phases = {r["port_id"]:r["cable_phase_deg"] for r in current_entries}
    entries = []
    for row in body["entries"]:
        if replacement_conflict(events, topology.id, frozen["operating_mode"], row["chain_id"],
                                row["route_digest"], datetime.fromisoformat(row["measured_at"].replace("Z", "+00:00"))):
            raise ValueError("培训通路已登记换件，请重新校准并准备测试。")
        entries.append(dict(port_id=row["port_id"], chain_id=row["chain_id"], source_id=row["source_id"],
                            cable_loss_db=row["cable_loss_db"], probe_gain_dbi=0.0,
                            cable_phase_deg=phases[row["port_id"]]))
    return entries
