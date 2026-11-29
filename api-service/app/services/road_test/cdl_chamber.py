"""标准 CDL 按暗室接线核对模拟校准的适用范围。"""
import sys
from datetime import datetime, timezone

from app.models.probe import Probe
from app.services.road_test.scenario_reference import scenario_digest
from app.services.road_test.standard_cdl import verify_ports


def finite(value):
    return type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max


def positive(value):
    return finite(value) and value > 0


def position_ok(pos):
    return (isinstance(pos, dict) and set(pos) == {"azimuth", "elevation", "radius"}
            and all(finite(v) for v in pos.values()) and 0 <= pos["azimuth"] < 360
            and -90 <= pos["elevation"] <= 90 and pos["radius"] > 0)


def chamber_probes(db, chamber):
    return db.query(Probe).filter_by(chamber_config_id=chamber.id).order_by(Probe.probe_number).all()


def editable_probe(p):
    # 位置不完整的旧行也必须能用原编号在准备页修正。
    position = p.position if isinstance(p.position, dict) else {}
    return dict(id=str(p.id), probe_number=p.probe_number, polarization=p.polarization, ring=p.ring,
                channel_port=p.channel_port, is_active=p.is_active,
                position={k:v for k,v in position.items() if k in ("azimuth","elevation","radius") and finite(v)})



def band_gaps(low, high, frequency, bandwidth):
    begin, end = frequency - bandwidth / 2, frequency + bandwidth / 2
    gaps = []
    if begin < low:
        gaps.append(f"{begin:g}–{min(low, end):g} MHz")
    if end > high:
        gaps.append(f"{max(high, begin):g}–{end:g} MHz")
    return gaps


def coverage(c, frequency, bandwidth, diameter):
    if not isinstance(c, dict) or c.get("mock_only") is not True:
        return ["缺少仅供模拟的 OTA 校准范围。"]
    fields = ("frequency_min_mhz", "frequency_max_mhz", "bandwidth_mhz", "quiet_zone_diameter_m")
    if not all(positive(c.get(k)) for k in fields) or c[fields[1]] <= c[fields[0]]:
        return ["模拟校准的频段、带宽或测试区登记无效。"]
    problems = []
    try:
        expiry = datetime.fromisoformat(c["valid_until"])
        if not expiry.tzinfo or expiry <= datetime.now(timezone.utc):
            problems.append("模拟校准已过期或缺少时区。")
    except (ValueError, TypeError, KeyError):
        problems.append("模拟校准缺少有效截止时间。")
    if positive(frequency) and positive(bandwidth):
        gaps = band_gaps(c[fields[0]], c[fields[1]], frequency, bandwidth)
        if gaps:
            problems.append("校准未覆盖 " + "、".join(gaps) + "。")
        if c["bandwidth_mhz"] < bandwidth:
            problems.append(f"校准带宽 {c['bandwidth_mhz']:g} MHz，本次需要 {bandwidth:g} MHz。")
    if positive(diameter) and c["quiet_zone_diameter_m"] < diameter:
        problems.append(f"校准测试区直径 {c['quiet_zone_diameter_m']:g} m，暗室需要 {diameter:g} m。")
    return problems


def wiring(chamber, probes):
    probes = [p for p in probes if p.is_active]
    mapping, errors, ports = [], [], set()
    if chamber.num_polarizations not in (1, 2) or not 8 <= (chamber.num_probes or 0) <= 64:
        return [], ["标准 CDL 需要 8 至 64 个探头及单极化或双极化的暗室配置。"]
    count = chamber.num_probes * chamber.num_polarizations
    for p in probes:
        port, pos = p.channel_port, p.position
        if type(port) is not int or not 1 <= port <= min(count, chamber.ce_num_ota_ports or 0):
            errors.append(f"探头 #{p.probe_number}（{p.polarization}）的输出口 {port or '未填写'} 超出可用范围，请核对接线。")
            continue
        if port in ports:
            errors.append(f"输出口 {port} 重复用于探头 #{p.probe_number}，请核对接线。")
        ports.add(port)
        if not position_ok(pos):
            errors.append(f"输出口 {port} 的探头 #{p.probe_number} 缺少有效方位角、仰角或半径。")
            continue
        mapping.append(dict(probe_id=str(p.id), output_port=port, polarization=p.polarization, position=pos))
    for port in sorted(set(range(1, count+1)) - ports):
        index, pol = divmod(port-1, chamber.num_polarizations)
        errors.append(f"缺少输出口 {port} 到第 {index+1} 个位置（{('V','H')[pol]} 极化）的接线。")
    if not errors:
        try:
            verify_ports(chamber, probes)
        except ValueError as exc:
            errors.append(str(exc))
    return mapping, errors


def mapping_key(rows):
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("probe_id"), str) for r in rows):
        return None
    # JSON 里的整数坐标和相同值的小数坐标表示同一位置，先统一再取摘要。
    normalized = []
    for row in rows:
        pos = row.get("position")
        if (type(row.get("output_port")) is not int or row["output_port"] < 1
                or row.get("polarization") not in ("V", "H")
                or not position_ok(pos)):
            return None
        normalized.append(dict(probe_id=row["probe_id"], output_port=row["output_port"],
                               polarization=row["polarization"], position={k:float(v) for k,v in pos.items()}))
    return scenario_digest(sorted(normalized, key=lambda r:r["probe_id"]))


def changed_outputs(previous, current):
    if not mapping_key(previous):
        return "登记时的探头接线不完整，请按当前接线重新登记。"
    old = {r["output_port"]:r for r in previous}
    new = {r["output_port"]:r for r in current}
    changed = sorted(p for p in old.keys() | new.keys() if old.get(p) != new.get(p))
    ports = "、".join(str(p) for p in changed)
    return f"输出口 {ports} 的探头接线与校准登记不同。" if ports else "登记时的探头接线与当前暗室不同。"



def choose_calibration(entries, chamber, direction, mapping, frequency, bandwidth, selected_id):
    key = mapping_key(mapping)
    options = {}
    for r in entries:
        if (r.get("kind") not in ("ota_manifest", "cdl_mock_calibration") or r.get("chamber_id") != str(chamber.id)
                or r.get("direction") != direction):
            continue
        cal = r.get("calibration")
        if not isinstance(cal, dict) or cal.get("mock_only") is not True:
            continue
        mapped = mapping_key(r.get("probe_mapping"))
        try:
            ref = scenario_digest([mapped, cal])
        except (ValueError, TypeError):
            continue
        issues = coverage(cal, frequency, bandwidth, chamber.quiet_zone_diameter_m)
        if not mapped or mapped != key:
            issues.append(changed_outputs(r.get("probe_mapping"), mapping))
        options[ref] = dict(id=ref, name=r.get("name") or "模拟校准", reasons=issues, calibration=cal)
    eligible = [o for o in options.values() if not o["reasons"]]
    choice = options.get(selected_id) if selected_id else eligible[0] if len(eligible)==1 else None
    if choice and not choice["reasons"]:
        issue = None
    elif selected_id:
        issue = "所选模拟校准已失效，请重新选择。" if choice is None else " ".join(choice["reasons"])
    elif len(eligible)>1:
        issue = "有多条适用的模拟校准，请选择本次使用的一条。"
    elif options:
        issue = "没有覆盖本次条件的模拟校准，请核对下列记录或补充登记。"
    else:
        issue = "该暗室尚无下行模拟校准，请在此登记适用范围。"
    return choice if choice and not issue else None, list(options.values()), issue
