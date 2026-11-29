"""离线工作进程：标准 CDL-C 的共极化阵元端口响应，不经过暗室探头。"""
from contextlib import ExitStack
import hashlib
import inspect
import json
from pathlib import Path
import sys

import numpy as np
from channel_model_38901.simulator import ChannelSimulator


def generate(folder, params):
    carrier = 3_500_000_000
    speed, duration = params["speed_kmh"], params["duration_s"]
    # 进程独占引擎所用 numpy 全局随机源，避免并行请求互相改种子。
    np.random.seed(params["seed"])
    simulator = ChannelSimulator("UMa", carrier, "CDL-C", scale_to_scenario=False)
    simulator.set_antenna_config(1, 4, 1, 2, tx_element_pattern="Isotropic", rx_element_pattern="Isotropic")
    simulator.set_velocities(np.array([[speed / 3.6, 0, 0]]))
    generator = simulator.generator
    model = simulator.params.get_cdl_model_params("CDL-C")
    table_hash = hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest()
    # 此版表内以 1000 ns 为参考，故 209.9 ns 对应标准无量纲值 0.2099。
    if table_hash != "ea6d1d9ab2c1b7434b8fb622f45916e2c17fdd5b493240c1fca3e0e28951e73f":
        raise ValueError("引擎的 CDL-C 参数表不是本版本核对的标准表，不能按此时延基准生成。")
    # TR 38.901 表 7.5-3 给定归一化偏移；export_sos_parameters 实际从
    # 当前场景参数而非 CDL-C 表读取它。四种角扩展来自上面核对的表 7.7.1-3。
    offsets = generator.params.get_scenario_params(generator.config.scenario_name).get("ray_angle_offsets_deg")
    basis = (0.0447, 0.1413, 0.2492, 0.3715, 0.5129, 0.6797, 0.8844, 1.1481, 1.5195, 2.1551)
    if offsets != [signed for a in basis for signed in (a,-a)]:
        raise ValueError("实际子径角度偏移与 3GPP TR 38.901 表 7.5-3 不一致，未生成标准工程。")
    # TR 38.901 §7.5 步骤 8/10/11、表 7.5-3 和表 7.7.1-3。
    # 包含两端阵元空间相位、逐射线多普勒与共同初相；各端口不能独立抽相位。
    rays = generator.export_sos_parameters()
    coefficients = np.empty((24, 20, 4, 2), dtype=complex)
    frequencies = np.empty((24, 20))
    seen = set()
    for ray in rays:
        key = c, m, tx, rx = tuple(ray[k] for k in ("Cluster_ID", "Ray_ID", "Tx_Ant_ID", "Rx_Ant_ID"))
        if key in seen or not all(0 <= i < n for i,n in zip(key, coefficients.shape)):
            raise ValueError("引擎返回了重复或无法识别的子径端口。")
        seen.add(key)
        coefficients[key] = complex(ray["Weight_Real"], ray["Weight_Imag"])
        frequencies[c,m] = ray["Doppler_Hz"]
    if len(seen) != coefficients.size or not np.isfinite(coefficients).all() or not np.isfinite(frequencies).all():
        raise ValueError("引擎未给出完整、有限的逐子径端口复系数。")
    # §7.7.3：仅缩放时延，不改变簇功率和方向。按时延排序时同步重排系数。
    delays = np.array([c["delay_ns"] / 1000 * params["delay_spread_ns"] for c in model["clusters"]])
    order = delays.argsort()
    settings = dict(**params, model="CDL-C", standard="3GPP TR 38.901 表 7.7.1-3、§7.7.3",
                    delay_spread_source="工作台本次设定", model_table_sha256=table_hash,
                    ray_angles=dict(reference="3GPP TR 38.901 表 7.5-3 和表 7.7.1-3",
                                    normalized_offsets=offsets, cluster_spreads_deg=model["ray_spread_deg"]),
                    ray_generator_sha256=hashlib.sha256(Path(inspect.getfile(type(generator))).read_bytes()).hexdigest(),
                    arrays="收发均为沿 Y 轴半波长间隔的线阵；理想各向同性、同一线极化，只取共极化分量",
                    tx_positions_m=simulator.config.antenna_config.tx_positions.tolist(),
                    rx_positions_m=simulator.config.antenna_config.rx_positions.tolist(),
                    motion="接收阵列沿全局 +X 匀速运动，发射阵列静止",
                    power_reference="各簇线性平均功率和归一为 1；无路径损耗、绝对接收功率或设备电平校准",
                    clock_source="从零至设定时长等间隔取样，更新率不低于最大多普勒的四倍",
                    clusters=24, rays_per_cluster=20)
    steps = params["clock_intervals"]  # 与服务端资源检查共用同一个整数，不再从浮点量推算。
    if type(steps) is not int or not 1 <= steps <= 140_000:
        raise ValueError("工程超过每条通路 140001 个响应的上限，请缩短时长或降低车速。")
    rate, count = steps / duration, steps + 1
    header = dict(cir_count=count, taps=24, carrier_hz=carrier, rate_hz=rate,
                  flags=["Route_Open", "CIRUpdateRate_Locked", "CarrierFrequency_Locked"],
                  delay_resolution=5, sample_density=2)
    links = []
    with ExitStack() as stack:
        streams = []
        for tx in range(4):
            for rx in range(2):
                name = f"CDLC_TX{tx}_RX{rx}_H.asc"
                stream = stack.enter_context((folder/name).open("w", encoding="ascii", newline="\n"))
                # ASCII 列/单位沿用 PROPSIM User Reference §21.1；时延写 ns。
                stream.write(f"***** Header *****\n{count} CIRs\n24 Taps/CIR\n{carrier} Carrier_Frequency\n"
                             f"Route_Open\nCIRUpdateRate_Locked\nCarrierFrequency_Locked\n5 Delay_Resolution\n"
                             f"2 Sample_Density\n{rate!r} CIR_Update_Rate\n***** Tap data *****\n"
                             + "\t".join(["Delay\tRe\tIm"]*24) + "\n")
                streams.append(stream)
                links.append(dict(tx=tx, rx=rx, file=name))
        for start in range(0, count, 256):
            t = np.arange(start, min(start+256, count)) / rate
            phase = np.exp(2j*np.pi*t[:,None,None]*frequencies)
            h = np.einsum("bcm,cmp->bcp", phase, coefficients.reshape(24,20,8))[:,order,:]
            block = np.empty((len(t),24,3))
            block[:,:,0] = delays[order]
            for p,stream in enumerate(streams):
                block[:,:,1], block[:,:,2] = h[:,:,p].real, h[:,:,p].imag
                np.savetxt(stream, block.reshape(len(t),72), fmt="%.10g")
    for link in links:
        with (folder/link["file"]).open("rb") as source:
            link["sha256"] = hashlib.file_digest(source, "sha256").hexdigest()
    manifest = dict(schema_version=1, source_kind="standard_cdl_conducted", model_settings=settings,
                    mode="conducted", direction="downlink", tx_ports=list(range(4)), rx_ports=list(range(2)),
                    header=header, links=links)
    (folder/"manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    generate(Path(sys.argv[1]), json.loads(sys.argv[2]))
