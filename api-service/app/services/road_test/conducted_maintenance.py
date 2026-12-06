"""工程师在实验室登记的传导接线与换线历史。接线资料不代表实物已被仪器识别。"""
from datetime import datetime, timezone


def affected_paths(edge, mapping, station, emulator, dut):
    endpoints = edge["start"], edge["end"]
    if endpoints == (station, emulator):
        fields = ("tx", "input_port")
    elif endpoints == (emulator, dut):
        fields = ("output_port", "rx")
    else:
        return []
    return [p for p in mapping if (p[fields[0]], p[fields[1]]) ==
            (edge["source_port"], edge["target_port"])]


def cable_change(topology, mapping, connection, description):
    edge = dict(start=connection.source_device_id, end=connection.target_device_id,
                source_port=connection.source_port, target_port=connection.target_port)
    paths = affected_paths(edge, mapping, topology.base_station.device_id,
                           topology.channel_emulator.device_id, topology.dut.device_id)
    return dict(**edge, topology_id=topology.id, connection_id=connection.connection_id,
                new_cable=description, changed_at=datetime.now(timezone.utc).isoformat(), paths=paths)


def recalibration_reasons(lab, scope, mapping, measured_at):
    affected = set()
    for edge in (lab.extra_metadata or {}).get("conducted_cable_changes", []):
        if measured_at and datetime.fromisoformat(edge["changed_at"]) < measured_at:
            continue
        paths = affected_paths(edge, mapping, scope["base_station_id"], scope["channel_emulator_id"], scope["dut_id"])
        affected.update((p["tx"], p["rx"]) for p in paths)
    if not affected:
        return []
    pairs = "、".join(f"{tx}→{rx}" for tx, rx in sorted(affected))
    if measured_at is None:
        return [f"已登记换线，涉及的发射→接收路径：{pairs}。正式测试按这些路径的实测校准时间核对。"]
    return [f"已登记换线，须复校的发射→接收路径：{pairs}。"]


def retained_wiring_matches(db, lab, previous, current, mapping, retained):
    """局部复校跨接线版本时，只复用设备和两段物理电缆均相同的发收路径。"""
    from app.api.road_test_conducted import _wiring_digest, lab_wirings
    from .network_topology_service import network_topology_service

    saved = lab_wirings(lab)
    graphs = []
    for scope in (previous, current):
        key = scope.get("topology_id")
        if not key or key not in saved or saved[key] != scope.get("topology_sha256"):
            return False
        graph = network_topology_service.get(db, key)
        if graph is None or _wiring_digest(graph) != saved[key]:
            return False
        graphs.append(graph)
    def retained_graph(graph):
        edges = []
        for connection in graph.connections:
            event = dict(start=connection.source_device_id, end=connection.target_device_id,
                         source_port=connection.source_port, target_port=connection.target_port)
            paths = affected_paths(event, mapping, graph.base_station.device_id, graph.channel_emulator.device_id,
                                   graph.dut.device_id)
            if any((p["tx"], p["rx"]) in retained for p in paths):
                edges.append(connection.model_dump(mode="json"))
        return (graph.base_station, graph.channel_emulator, graph.dut,
                sorted(edges, key=lambda edge: edge["connection_id"]))
    return retained_graph(graphs[0]) == retained_graph(graphs[1])


def lock_lab(db, lab_id):
    from app.models.lab_profile import LabProfile
    if db.get_bind().dialect.name == "sqlite":
        # SQLite 不执行 FOR UPDATE。先取得写锁，再读要核对的版本。
        db.query(LabProfile).filter_by(id=lab_id).update(
            {LabProfile.id: LabProfile.id}, synchronize_session=False)
        db.expire_all()

    return db.query(LabProfile).filter_by(id=lab_id, is_active=True).populate_existing().with_for_update().first()
