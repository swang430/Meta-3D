"""按已保存的波形与实验室接线，准备供 PROPSIM 使用的构建资料。"""

import csv
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from app.services.road_test.device_projects import verified_waveform
from uuid import UUID
from zipfile import ZipFile

from pydantic import Field

from app.models.lab_profile import LabProfile
from app.services.road_test.road_project import RoadProjectReference
from app.services.road_test.scenario_reference import scenario_digest


class BuildScope(RoadProjectReference):
    lab_id: UUID
    topology_id: UUID | None = None
    bandwidth_mhz: float = Field(gt=0, allow_inf_nan=False)


def _conducted_routes(db, lab, scope, scene, manifest):
    from app.api import road_test_conducted as api

    if scope.topology_id is None:
        raise ValueError("请选择已在本实验室确认的传导接线。")
    request = api.LabWiringRequest(lab_profile_id=lab.id, topology_id=scope.topology_id)
    _, _, topology, ports = api._validated_wiring(request, db)
    wiring = api._wiring_digest(topology)
    if api.lab_wirings(lab).get(str(topology.id)) != wiring:
        raise ValueError("所选接线与实验室已确认的版本不一致，请重新核对电缆。")
    tx_ports, rx_ports = sorted(scene["tx_ports"]), sorted(scene["rx_ports"])
    if (len(tx_ports), len(rx_ports)) != (4, 2):
        raise ValueError("本次传导准备使用四发两收接线，请选用对应的波形。")
    paths = {(tx_ports[p["tx"] - 1], rx_ports[p["rx"] - 1]): p for p in ports}
    links = []
    for item in manifest["links"]:
        key = (item["tx"], item["rx"])
        if key not in paths:
            raise ValueError(f"波形端口 {key} 缺少唯一的传导接线。")
        route = paths.pop(key)
        links.append(
            {
                **item,
                "input": route["input_port"],
                "output": route["output_port"],
                "emulator_input_reference_plane": f"{topology.channel_emulator.device_id}/in/{route['input_port']}",
                "emulator_output_reference_plane": f"{topology.channel_emulator.device_id}/out/{route['output_port']}",
                "tx_reference_plane": f"{topology.base_station.device_id}/out/{route['tx']}",
                "rx_reference_plane": f"{topology.dut.device_id}/in/{route['rx']}",
            }
        )
    if paths:
        raise ValueError(f"接线中存在缺少波形的发收端口对 {sorted(paths)}。")
    return (
        links,
        dict(id=str(topology.id), name=topology.name, wiring_sha256=wiring),
        "ASC 未加入现场电缆补偿",
    )


def _ota_routes(db, lab, scene, manifest):
    from app.services.mpdb_chamber import chamber_geometry_with_probes

    geom = manifest["geometry"]
    field = (
        "mpdb_ota_wiring_design"
        if geom.get("geometry_source") == "chamber_wiring_design"
        else "mpdb_ota_installation"
    )
    installation = (lab.extra_metadata or {}).get(field)
    if not isinstance(installation, dict) or str(lab.id) != geom.get("lab_profile_id"):
        raise ValueError(
            "波形采用的实验室和探头配置与本次选择不符，请按所选暗室重新生成。"
        )
    current, probes = chamber_geometry_with_probes(
        db, scene["carrier_hz"] / 1e6, scene["tx_ports"], installation
    )
    for key in (
        "chamber_id",
        "geometry_source",
        "tx_inputs",
        "input_wiring",
        "probe_connections",
        "probe_azimuth_zenith_deg",
        "fit_points_m",
        "check_points_m",
    ):
        if not geom.get(key) or current.get(key) != geom[key]:
            raise ValueError(
                "暗室输入、探头布局、极化接线或测试区已改变，请按当前暗室重新生成波形。"
            )
    feeds = {r["index"]: r["feeds"] for r in current["probe_connections"]}
    links = []
    for item in manifest["links"]:
        feed = feeds[item["probe"]][item["polarization"]]
        links.append(
            {
                **item,
                "input": current["tx_inputs"][str(item["tx"])],
                "output": feed["ce_port"],
                "probe_number": feed["probe_number"],
                "probe_polarization": feed["polarization"],
                "rx_reference_plane": f"探头 {feed['probe_number']} {feed['polarization']}",
                "input_wiring": current["input_wiring"][
                    current["tx_inputs"][str(item["tx"])]
                ],
                "calibration_record": dict(feed),
                "path_loss_db": feed.get("value_db"),
                "path_measurement": feed.get("measurement_provenance"),
            }
        )
    return (
        links,
        dict(
            id=geom["chamber_id"],
            name=current["chamber_name"],
            wiring_sha256=current["configuration_sha256"],
        ),
        geom["compensation"],
        {str(probe.id): probe.position for probe in probes},
    )


def instrument_for_build(db, lab):
    from app.services.channel_emulator_binding import resolve_channel_emulator_binding
    from app.services.instrument_hal_service import get_hal_service

    try:
        binding = resolve_channel_emulator_binding(db, get_hal_service(), lab)
        if (
            binding.status != "configured"
            or not binding.manifest
            or binding.manifest.adapter_id != "propsim_f64"
        ):
            raise ValueError("实验室尚未绑定 PROPSIM F64")
        return dict(
            connection_id=binding.instrument_connection_id,
            model_id=binding.instrument_model_id,
            binding_sha256=binding.binding_digest,
            execution_mode=binding.execution_mode,
        )
    except ValueError as exc:
        return dict(pending=str(exc))


def read_plan(db, scope):
    from app.api import mpdb_projects as api

    folder = api._scene_library() / scope.source_sha256 / scope.version
    scene = json.loads((folder / "scene.json").read_text())
    if (
        not isinstance(scene, dict)
        or scene.get("version") != scope.version
        or scene.get("source_sha256") != scope.source_sha256
        or scene.get("direction") != "downlink"
        or scene.get("source_kind") == "standard_cdl_conducted"
        or scene.get("mode") not in ("ota", "conducted")
    ):
        raise ValueError("请选择此 MPDB 已保存的下行波形版本。")
    archive = folder / "project.zip"
    scene, manifest = verified_waveform(
        SimpleNamespace(
            source_sha256=scope.source_sha256,
            version=scope.version,
            mode=scene["mode"],
            package_sha256=scene.get("package_sha256"),
        )
    )
    lab = db.get(LabProfile, scope.lab_id)
    if not lab or not lab.is_active:
        raise ValueError("请选择启用的实验室。")
    ota = scene["mode"] == "ota"
    if ota and scope.topology_id is not None:
        raise ValueError("暗室波形采用实验室绑定的暗室，请清除传导接线选择。")
    prefix = "dynamic/" if ota else ""
    with ZipFile(archive) as source:
        raw = source.read(prefix + "manifest.json")
        if ota:
            routes, config, compensation, positions = _ota_routes(db, lab, scene, manifest)
        else:
            routes, config, compensation = _conducted_routes(db, lab, scope, scene, manifest)
        names = source.namelist()
        for row in routes:
            member = row["file"]
            if (
                Path(member).name != member
                or not member.endswith(".asc")
                or names.count(prefix + member) != 1
            ):
                raise ValueError(f"缺少唯一的波形文件 {member}。")
    observed = [
        (row["tx"], row["probe"], row["polarization"])
        if ota
        else (row["tx"], row["rx"])
        for row in routes
    ]
    required = (
        {
            (tx, p["index"], pol)
            for tx in scene["tx_ports"]
            for p in manifest["geometry"]["probe_connections"]
            for pol in ("theta", "phi")
        }
        if ota
        else {(t, r) for t in scene["tx_ports"] for r in scene["rx_ports"]}
    )
    if (
        set(observed) != required
        or len(observed) != len(required)
        or len({r["file"] for r in routes}) != len(routes)
    ):
        raise ValueError(
            f"通路清单存在重复或缺项，缺少的端口组合为 {sorted(required - set(observed))}。"
        )
    center_mhz = scene["carrier_hz"] / 1e6
    band = [center_mhz - scope.bandwidth_mhz / 2, center_mhz + scope.bandwidth_mhz / 2]
    if band[0] <= 0:
        raise ValueError("带宽超过本次工作频率可覆盖的范围。")
    coverage = []
    for r in routes:
        path = (
            f"探头 {r['probe_number']} {r['probe_polarization']}，输出 {r['output']}"
            if ota
            else f"{r['tx_reference_plane']} 至 {r['rx_reference_plane']}，输入 {r['input']}、输出 {r['output']}"
        )
        r["calibration_scope"] = {
            "reference": path,
            "required_band_mhz": band,
            "verified_band_mhz": None,
            "status": "待按测试工作点核对",
            "reason": "只有中心频点的路径依据"
            if r.get("path_measurement") == "real"
            else "当前构建资料缺少整段频率的实测依据",
        }
        if path not in coverage:
            coverage.append(path)
    notes = [
        f"工作频段 {band[0]:g} 至 {band[1]:g} MHz。构建资料不证明以下通路的全带宽校准有效，准备测试时按实际参考面核对："
        + "；".join(coverage)
    ]

    if not ota and scene.get("time_source") is None:
        notes.append("当前波形按源帧顺序排列，文件头的更新率不能作为道路行驶时间。")
    plan = dict(
        source_sha256=scope.source_sha256,
        version=scope.version,
        package_sha256=scene["package_sha256"],
        manifest_sha256=hashlib.sha256(raw).hexdigest(),
        mode=scene["mode"],
        lab_id=str(lab.id),
        lab_name=lab.name,
        target=instrument_for_build(db, lab),
        timing={
            k: manifest[k]
            for k in (
                "source_times_s",
                "time_source",
                "speed_m_s",
                "original_times_s",
                "frame_ids",
                "rate_source",
                "distances_m",
            )
            if k in manifest
        },
        configuration=config,
        carrier_hz=scene["carrier_hz"],
        bandwidth_mhz=scope.bandwidth_mhz,
        source_frames=scene["source_frames"],
        time_source=scene.get("time_source"),
        waveform_header=manifest["header"],
        routes=routes,
        calibration_notes=notes,
        compensation=compensation,
        smu_built=False,
        hardware_verified=False,
    )
    if ota:
        from app.hal.propsim_f64 import RealPropsimF64Driver

        geometry = manifest["geometry"]
        probe_mapping = []
        for probe in geometry["probe_connections"]:
            for feed in probe["feeds"].values():
                probe_mapping.append(
                    dict(
                        probe_id=feed["probe_uuid"],
                        polarization=feed["polarization"],
                        output_port=int(
                            RealPropsimF64Driver._ce_port_to_output_num(feed["ce_port"])
                        ),
                        position=positions[feed["probe_uuid"]],
                    )
                )
        plan["probe_mapping"] = probe_mapping
    plan["timing"].setdefault("source_times_s", scene.get("source_times_s"))
    if ota:
        plan["input_wiring"] = manifest["geometry"]["input_wiring"]
    else:
        tx_order = {n: i for i, n in enumerate(sorted(scene["tx_ports"]), 1)}
        rx_order = {n: i for i, n in enumerate(sorted(scene["rx_ports"]), 1)}
        plan["port_mapping"] = [
            dict(
                tx=tx_order[r["tx"]],
                rx=rx_order[r["rx"]],
                input_port=r["input"],
                output_port=r["output"],
            )
            for r in routes
        ]
    stable = {k: v for k, v in plan.items() if k not in ("lab_name", "configuration")}
    stable["configuration"] = {k: v for k, v in config.items() if k != "name"}
    plan["handoff_sha256"] = scenario_digest(stable)
    return archive, prefix, plan


def write_bundle(target, archive, prefix, plan):
    with ZipFile(archive) as source, ZipFile(target, "w", allowZip64=True) as out:
        for row in plan["routes"]:
            name = row["file"]
            digest = hashlib.sha256()
            with (
                source.open(prefix + name) as src,
                out.open("ASC/" + name, "w") as dest,
            ):
                while block := src.read(1024 * 1024):
                    digest.update(block)
                    dest.write(block)
            if digest.hexdigest() != row["sha256"]:
                raise ValueError(f"通路 {name} 的波形文件与清单摘要不符。")
        out.writestr(
            "build-manifest.json", json.dumps(plan, ensure_ascii=False, indent=2)
        )
        text = io.StringIO()
        writer = csv.writer(text)
        writer.writerow(
            ["ASC 文件", "发射端口", "仿真器输入", "仿真器输出", "接收参考面"]
        )
        for r in plan["routes"]:
            writer.writerow(
                [r["file"], r["tx"], r["input"], r["output"], r["rx_reference_plane"]]
            )
        out.writestr("连接器对照.csv", text.getvalue().encode("utf-8-sig"))
        result_template = dict(
            status="pending",
            handoff_sha256=plan["handoff_sha256"],
            asset_sha256="",
            evidence="",
            dependencies_complete=False,
            dependencies=[],
        )
        out.writestr(
            "构建回执模板.json",
            json.dumps(result_template, ensure_ascii=False, indent=2),
        )
        out.writestr(
            "回登记说明.txt",
            "完成 PROPSIM 构建并保存结果后填写回执模板。status 填 built；asset_sha256 填实际设备文件的 SHA-256；evidence 填可复查的构建记录位置。dependencies 逐项填相对设备文件目录的 file 和实际 sha256。确认列全后把 dependencies_complete 改为 true。模板初始状态不能登记为已构建。",
        )
        out.writestr(
            "构建说明.txt",
            "在 PROPSIM 按连接器对照为每条通路选择 ASC，核对工作频率、带宽及许可，执行 Build & Finish emulation。请保留厂商生成的完整工程目录及其中全部配套文件（PROPSIM User Reference §3.1.6）。\n"
            + "\n".join(plan["calibration_notes"]),
        )
