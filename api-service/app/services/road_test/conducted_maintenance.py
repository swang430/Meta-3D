"""工程师在实验室登记的传导接线与换线历史。接线资料不代表实物已被仪器识别。"""
from datetime import datetime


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
