"""标准 CDL 使用既有 OTA 合成服务，保存实际 ASC，以供模拟播放及启动复查。"""
import hashlib
import math
import re
from pathlib import Path
from uuid import UUID, uuid4

from app.services import channel_engine_client as ce
from app.services.cdl_model_parser import parse_cdl_model_name


def model_settings(asset, scenario, station_id):
    if asset.k_factor_db is not None:
        raise ValueError("标准 CDL 生成器使用模型自带的直达与散射功率比，尚不能应用资产单独登记的 K 因子。")
    name = (asset.payload or {}).get("cdl_model_name")
    parsed = parse_cdl_model_name(name)
    condition = parsed.condition
    if asset.is_los is not None:
        condition = "LOS" if asset.is_los else "NLOS"
        if {token.upper() for token in name.split()} & {"LOS", "NLOS"} and parsed.condition != condition:
            raise ValueError("模型名称中的视距条件与资产登记不一致。")
    stations = [s for s in scenario.base_stations if station_id is None or s.bs_id == station_id]
    if len(stations) != 1:
        raise ValueError("请为标准 CDL 选择本次使用的一座发射基站。")
    station = stations[0]
    antenna = re.fullmatch(r"([1-9][0-9]*)T[1-9][0-9]*R", station.antenna_config.upper())
    if not antenna:
        raise ValueError("所选基站未登记可识别的收发端口数。")
    return dict(model=name, condition=condition, station_id=station.bs_id, tx_count=int(antenna[1]),
                ue_velocity_mps=asset.ue_velocity_mps)


def verify_ports(chamber, probes):
    if not 8 <= chamber.num_probes <= 64 or chamber.num_polarizations not in (1, 2):
        raise ValueError("标准 CDL 生成器需要 8 至 64 个探头，采用单极化或双极化。")
    positions = []
    by_angle = {}
    for probe in sorted(probes, key=lambda p: p.probe_number):
        angle = (probe.position["azimuth"], probe.position["elevation"])
        key = ce.probe_angle_key(*angle)
        if key in by_angle and by_angle[key][0] != angle and chamber.probe_distribution != "ring":
            raise ValueError(f"输出口 {by_angle[key][1]} 和 {probe.channel_port} 的位置在生成精度内重合，请核对方位角和仰角。")
        if key not in by_angle:
            positions.append(angle)
            by_angle[key] = angle, probe.channel_port
    if chamber.probe_distribution == "ring":
        positions = [(i * 360 / chamber.num_probes, 0) for i in range(chamber.num_probes)]
    if len(positions) != chamber.num_probes:
        raise ValueError("探头实际位置数量与所选暗室不一致。")
    for probe in probes:
        index, pol = divmod(probe.channel_port - 1, chamber.num_polarizations)
        pos = probe.position
        if (not 0 <= index < len(positions) or (pos["azimuth"], pos["elevation"]) != positions[index]
                or pos["radius"] != chamber.chamber_radius_m
                or probe.polarization != ("V", "H")[pol]):
            raise ValueError(f"标准 CDL 输出口 {probe.channel_port} 的位置或极化与暗室登记不符。")


def read_waveforms(generation_id, model, carrier_hz, outputs, tx_count):
    directory = Path(ce.HARDWARE_ARTIFACTS_DIR) / str(UUID(generation_id))
    links = []
    clock = None
    pairs = set()
    for path in sorted(directory.glob("*.asc")):
        match = re.fullmatch(re.escape(model.replace(" ", "_")) + r"_In(\d+)_Out(\d+)\.asc", path.name)
        if not match or path.is_symlink():
            raise ValueError("生成的 ASC 名称与标准模型或端口不符。")
        pair = tuple(int(v) for v in match.groups())
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        with path.open(encoding="ascii") as f:
            if f.readline().strip() != "***** Header *****":
                raise ValueError("未取得标准模型生成的 ASC 文件头。")
            fields = {}
            for _ in range(4):
                value, key = f.readline().split()
                fields[key] = value
            count, rate = int(fields["CIRs"]), float(fields["CIR_Update_Rate"])
            taps = int(fields["Taps/CIR"])
            if (count < 2 or not math.isfinite(rate) or rate <= 0 or float(fields["Carrier_Frequency"]) != carrier_hz
                    or taps <= 0 or f.readline().strip() != "***** Tap data *****"):
                raise ValueError("标准 CDL 波形的载频、响应数或播放时钟不符。")
            rows = 0
            for rows, line in enumerate(f, 1):
                values = [float(token) for token in line.split()]
                if (len(values) != 3 * taps or not all(map(math.isfinite, values))
                        or any(delay < 0 for delay in values[::3])):
                    raise ValueError(f"{path.name} 第 {rows} 行抽头数值无效。")
            if rows != count:
                raise ValueError("标准 CDL 声明和实际响应行数不符。")
        if pair in pairs or (clock and clock != (count, rate)):
            raise ValueError("标准 CDL 端口重复或播放时间不一致。")
        pairs.add(pair)
        clock = count, rate
        links.append(dict(file=path.name, sha256=digest))
    expected = {(tx, port) for tx in range(1, tx_count + 1) for port in outputs}
    if not clock or pairs != expected:
        raise ValueError("标准 CDL 波形未覆盖本暗室登记的全部输出端口。")
    return links, {"full_duration_s": (clock[0]-1)/clock[1], "duration_source":"标准 CDL 文件首末响应间隔"}, directory


async def generate(db, setup):
    model = setup["asset"]["model"]
    parsed = parse_cdl_model_name(model)
    condition = setup["asset"]["condition"]
    route = setup["scenario_snapshot"]["route"]
    speed = route["total_distance_m"] * 3.6 / route["duration_s"]
    generation_id = str(uuid4())
    result = await ce.ChannelEngineClient(db).synthesize_hardware_pipeline(
        chamber_id=UUID(setup["chamber_id"]), frequency_hz=setup["operating_frequency_mhz"] * 1e6,
        cdl_model_name=model, input_mode="standard", scenario_name=parsed.scenario_name,
        cluster_model_name=parsed.cluster_model_name, force_condition=condition,
        tx_antenna=ce.AntennaConfig(num_cols=setup["asset"]["tx_count"]),
        is_los=condition == "LOS", ue_velocity_kph=speed, ue_velocity_mps=setup["asset"].get("ue_velocity_mps"),
        session_id=generation_id, calibration_entries=[],
    )
    if not result.success or not result.asc_files_path:
        raise ValueError("标准 CDL 波形生成失败：" + result.message)
    if result.mock_waveform is not False:
        raise ValueError("生成服务返回了占位波形或未声明波形来源。")
    return generation_id
