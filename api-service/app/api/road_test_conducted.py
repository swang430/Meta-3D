"""传导准备与建档。设备控制由执行器负责。"""
import hashlib
import json
import math
import re
from pathlib import Path as Directory
from zipfile import BadZipFile
from uuid import UUID
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.api import vrt_port_calibration
from app.services.road_test.diagnostic_topology import check_device
from app.services.road_test.port_calibration import select_applicable
from app.services.road_test.conducted_diagnostic import DiagnosticRequest
from app.services.road_test.conducted_rehearsal import (
    ConductedRehearsalPreview, ConductedRehearsalRecord, load_rehearsal,
    preview_rehearsal, rehearsal_scope, save_rehearsal,
)
from app.services.road_test.cmw_network_source import (
    CmwNetworkSource,
    CmwTestCaseTemplate,
    build_diagnostic_lte_mac_profile,
    sources,
    test_case_templates,
)
from app.services.road_test.scenario_reference import matching_registrations, scenario_digest
from app.services.road_test.scene_edits import SceneEdits, apply_scene_edits
from app.services.road_test.run_settings import (
    effective_network,
    ConductedTestSettings, check_asset_frequency, check_downlink_band, freeze_settings,
    instrument_downlink_only, manifest_frequency, resolve_network,
)
from app.services.road_test.road_project import TestChannelReference, RoadProjectReference, manifest_clock, project_playback, registrations_for_project
from app.services.road_test.sinr_plan import Waveforms, Window, budget, render_waveforms
from app.api.road_test import _get_custom_scenario
from app.data.scenario_library import get_scenario_by_id
from app.db.database import get_db
from app.models.channel_asset import ChannelAsset
from app.models.lab_profile import LabProfile
from app.models.topology import Topology
from app.schemas.road_test import TestExecution, TestMode
from app.services.channel_emulator_binding import resolve_channel_emulator_binding
from app.services.instrument_hal_service import get_hal_service, is_mock_driver
from app.services.base_station_binding import resolve_base_station_binding
from app.services.channel_asset_service import _has_verified_smu_project_truth, vendor_scd_frequency_identity
from app.services.road_test.network_topology_service import network_topology_service
from app.services.road_test.vrt_execution_service import vrt_execution_service

router = APIRouter(prefix="/road-test/conducted", tags=["Virtual Road Test"])

router.include_router(vrt_port_calibration.router)


class ReceiverPowerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    reference_frame: int = Field(ge=0)
    targets_dbm: dict[int, float] = Field(default_factory=dict)


class Selection(BaseModel):
    diagnostic: DiagnosticRequest | None = None
    scene_edits: SceneEdits | None = None
    model_config = ConfigDict(extra="forbid")
    scenario_id: str = Field(min_length=1)
    direction: str = "downlink"
    lab_profile_id: UUID | None = None
    topology_id: UUID | None = None
    asset_id: UUID | None = None
    calibration_id: UUID | None = None
    simulated_calibration_id: UUID | None = None
    receiver_power: ReceiverPowerRequest | None = None
    test_settings: ConductedTestSettings | None = None
    channel_reference: TestChannelReference | None = None
    road_project: RoadProjectReference | None = None
    device_configuration_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    use_lab_wiring: Literal[True] | None = None
    dut_profile_id: UUID | None = None
    sim_profile_id: UUID | None = None


def _options(db, model):
    query = db.query(model).filter(model.is_active.is_(True))
    if model is Topology:
        return [{"id": t.id, "name": t.name} for t in network_topology_service.list(db, active_only=True)]
    if model is ChannelAsset:
        query = query.filter(ChannelAsset.source_type == "vendor_file", ChannelAsset.associated_file_path.ilike("%.smu"))
    return [{"id": str(row.id), "name": row.name} for row in query.order_by(model.name, model.id)]


def mock_asset(directory: Directory, name: str, *, playback_clock: dict | None = None,
               standalone_selection: bool = False):
    raw = (directory / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    links = manifest["links"]
    if standalone_selection and manifest.get("source_kind") == "standard_cdl_conducted":
        raise ValueError("这份清单来自标准 CDL 传导工程，请从测试信道目录选择对应工程版本，以核对原包和子径依据。")
    if manifest.get("mode") != "conducted" or manifest.get("direction") != "downlink" or len(links) != 8:
        raise ValueError("清单必须包含下行传导的八路文件。")
    seen = set()
    verified = []
    for link in links:
        tx, rx, filename = link["tx"], link["rx"], link["file"]
        match = re.fullmatch(r"[A-Za-z0-9_-]+_TX(\d+)_RX(\d+)_H\.asc", filename)
        if (type(tx) != int or type(rx) != int or not match
                or (tx, rx) != tuple(map(int, match.groups()))
                or tx not in range(4) or rx not in range(2) or (tx, rx) in seen):
            raise ValueError("清单中的文件名、发收编号或八路组合不一致。")
        seen.add((tx, rx))
        with (directory / filename).open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if digest != link["sha256"]:
            raise ValueError(f"文件 {filename} 的内容与登记摘要不一致。")
        verified.append(dict(tx=tx, rx=rx, file=filename, sha256=digest))
    if playback_clock is not None:
        playback_clock.update(manifest_clock(manifest))
    digest = hashlib.sha256(raw).hexdigest()
    return {"carrier_mhz": manifest_frequency(manifest), "kind": "asc_manifest", "mock_only": True, "mock_ref": "mock-asc:" + digest,
            "name": name, "sha256": digest, "links": verified}


def _registrations(lab):
    metadata = lab.extra_metadata if lab and isinstance(lab.extra_metadata, dict) else {}
    entries = metadata.get("vrt_conducted")
    return [r for r in entries if isinstance(r, dict)] if isinstance(entries, list) else []


class ConductedOption(BaseModel):
    id: str
    name: str
    mock_only: bool | None = None


class LabOption(ConductedOption):
    current_topology_id: str | None = None


class ConductedOptions(BaseModel):
    labs: list[LabOption]
    topologies: list[ConductedOption]
    assets: list[ConductedOption]
    dut_profiles: list[dict] = Field(default_factory=list)
    sim_profiles: list[dict] = Field(default_factory=list)


@router.get("/options", response_model=ConductedOptions, response_model_exclude_unset=True)
def options(db: Session = Depends(get_db)):
    from app.services.road_test.asset_profiles import list_active_dut_and_sim_options

    assets = {a["id"]: a for a in _options(db, ChannelAsset)}
    for lab in db.query(LabProfile).filter(LabProfile.is_active.is_(True)):
        for r in _registrations(lab):
            if r.get("kind") == "asc_manifest" and isinstance(r.get("asset_id"), str):
                assets.setdefault(r["asset_id"], {"id": r["asset_id"], "name": r.get("name") or "八路传导（仅模拟）",
                                                  "mock_only": True})
    labs = []
    for option in _options(db, LabProfile):
        lab = db.get(LabProfile, UUID(option["id"]))
        current = current_topology_id(lab)
        labs.append({**option, **({"current_topology_id":current} if current else {})})
    asset_profiles = list_active_dut_and_sim_options(db)
    return {"labs": labs, "topologies": _options(db, Topology),
            "assets": list(assets.values()), **asset_profiles}


class Path(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    tx: int = Field(ge=1, le=4)
    rx: int = Field(ge=1, le=2)
    input_port: int = Field(ge=1)
    output_port: int = Field(ge=1)


def _wiring_tx_count(topology):
    # 两路输入必须是明确的两发接线，不能把少接了两根线的四发拓扑自动降级。
    return 2 if topology.topology_type == "MIMO_2x2" and topology.base_station.tx_ports == 2 else 4


def _mapping(rows, topology):
    try:
        paths = [Path.model_validate(row) for row in rows]
    except (TypeError, ValidationError):
        return [], "端口映射缺少有效的发射、接收或仿真器端口编号。"
    tx_count = _wiring_tx_count(topology)
    expected = {(tx, rx) for tx in range(1, tx_count + 1) for rx in (1, 2)}
    if len(paths) != len(expected) or {(p.tx, p.rx) for p in paths} != expected:
        return [], f"下行 {tx_count} 发两收需要 {len(expected)} 个互不重复的发收组合。"
    bs, emu, dut = topology.base_station, topology.channel_emulator, topology.dut
    if not all((bs.device_id, emu.device_id, dut.device_id)) or len({bs.device_id, emu.device_id, dut.device_id}) != 3:
        return [], "拓扑中三个设备的标识缺失或重复。"
    cables = {(c.source_device_id, c.source_port, c.target_device_id, c.target_port) for c in topology.connections}
    needed = set()
    for p in paths:
        if p.tx > bs.tx_ports or p.rx > dut.antenna_ports or p.input_port > emu.input_ports or p.output_port > emu.output_ports:
            return [], "端口映射使用了已登记设备范围以外的端口。"
        needed.add((bs.device_id, p.tx, emu.device_id, p.input_port))
        needed.add((emu.device_id, p.output_port, dut.device_id, p.rx))
    n = tx_count + 2
    if needed != cables or len(needed) != n or len(topology.connections) != n or len({c[:2] for c in needed}) != n or len({c[2:] for c in needed}) != n:
        return [], "端口映射与拓扑电缆不一致，或多个电缆占用了同一端口。"
    return [p.model_dump() for p in paths], None


def simulated_port_reference(topology, mapping, frequency, bandwidth, lab_id):
    """冻结模拟拓扑内两段电缆的设定；不进入现场校准库或设备补偿。"""
    connections = {(c.source_device_id, c.source_port, c.target_device_id, c.target_port): c
                   for c in topology.connections}
    rows = []
    for path in mapping:
        emu = topology.channel_emulator.device_id
        tx = connections[topology.base_station.device_id, path["tx"], emu, path["input_port"]]
        rx = connections[emu, path["output_port"], topology.dut.device_id, path["rx"]]
        rows.append({**path, "tx_cable": tx.connection_id, "rx_cable": rx.connection_id,
                     "tx_loss_db": tx.loss_db, "rx_loss_db": rx.loss_db})
    reference = dict(source="simulated_topology", mock_only=True, formal_eligible=False,
                     lab_id=str(lab_id), topology_sha256=_wiring_digest(topology),
                     frequency_mhz=frequency, bandwidth_mhz=bandwidth, ports=rows)
    return {**reference, "sha256":scenario_digest(reference)}


def _wiring_digest(topology):
    return scenario_digest(topology.model_dump(mode="json", include={"base_station","channel_emulator","dut","connections"}))


class LabWiringRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lab_profile_id: UUID
    topology_id: UUID
    confirmed_preview: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class WiringRequest(LabWiringRequest):
    scenario_id: str
    asset_id: UUID
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def _validated_wiring(request, db):
    from app.services.road_test.conducted_maintenance import lock_lab
    lab = lock_lab(db, request.lab_profile_id)
    topology_row = db.query(Topology).filter_by(id=request.topology_id, is_active=True, topology_type="conducted").with_for_update().first()
    try:
        topology = network_topology_service.get(db, str(topology_row.id)) if topology_row else None
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "所选拓扑缺少路测所需的设备或电缆。请更换传导接线方案。") from exc
    if not lab or not topology or not topology.is_validated or topology.validation_errors:
        raise HTTPException(409, "请选择启用的实验室和已验证的传导接线方案。")
    return lab, topology_row, topology, _topology_ports(topology)


def _topology_ports(topology):
    inputs = [(c.source_port,c.target_port) for c in topology.connections
              if c.source_device_id == topology.base_station.device_id and c.target_device_id == topology.channel_emulator.device_id]
    outputs = [(c.source_port,c.target_port) for c in topology.connections
               if c.source_device_id == topology.channel_emulator.device_id and c.target_device_id == topology.dut.device_id]
    missing_tx = sorted(set(range(1, _wiring_tx_count(topology) + 1)) - {tx for tx, _ in inputs})
    missing_rx = sorted(set(range(1, 3)) - {rx for _, rx in outputs})
    if missing_tx or missing_rx:
        missing = []
        if missing_tx:
            missing.append("基站发射口 " + "、".join(map(str, missing_tx)))
        if missing_rx:
            missing.append("车载接收口 " + "、".join(map(str, missing_rx)))
        raise HTTPException(409, "传导接线缺少" + "和".join(missing) + "。请核对电缆，或选择其他接线方案。")
    rows, error = _mapping([dict(tx=tx, rx=rx, input_port=i, output_port=o)
                            for tx,i in sorted(inputs) for o,rx in sorted(outputs, key=lambda output:output[1])], topology)
    if error:
        raise HTTPException(409, error + " 请核对所选接线方案中每根电缆两端的设备和端口。")
    return rows


def lab_wirings(lab):
    metadata = lab.extra_metadata or {}
    saved = metadata.get("conducted_wirings", {})
    if not isinstance(saved, dict):
        raise HTTPException(409, "无法读取实验室传导接线，请检查实验室配置。")
    # 可从旧登记复用有明确接线摘要的拓扑。显式重新确认的接线优先。
    legacy = {}
    for entry in _registrations(lab):
        key = entry.get("topology_id")
        if isinstance(key, str) and isinstance(entry.get("topology_sha256"), str):
            legacy.setdefault(key, set()).add(entry["topology_sha256"])
    wirings = {**{k: next(iter(v)) for k, v in legacy.items() if len(v) == 1}, **saved}
    for key, digest in wirings.items():
        try:
            UUID(key)
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError
        except (TypeError, ValueError, AttributeError) as exc:
            raise HTTPException(409, "实验室接线编号或摘要无效，请检查已保存的接线记录。") from exc
    return wirings


def current_topology_id(lab):
    if not lab:
        return None
    active = (lab.extra_metadata or {}).get("current_conducted_topology")
    if active:
        return active
    registered = lab_wirings(lab)
    return next(iter(registered)) if len(registered) == 1 else None


class MaintenanceRequest(LabWiringRequest):
    connection_id: str | None = None
    new_cable: str | None = Field(default=None, min_length=1, max_length=160)
    previous_revision: str
    emulator_ports: dict[str, int] | None = None


def maintenance_state(lab):
    metadata = lab.extra_metadata or {}
    changes = metadata.get("conducted_cable_changes", [])
    current = current_topology_id(lab)
    return dict(topology_id=current, changes=changes,
                revision=scenario_digest([current, lab_wirings(lab), changes]))


@router.get("/labs/{lab_id}/wiring")
def read_maintenance(lab_id: UUID, db: Session = Depends(get_db)):
    lab = db.get(LabProfile, lab_id)
    if not lab or not lab.is_active:
        raise HTTPException(404, "找不到启用的实验室。")
    return maintenance_state(lab)


@router.post("/maintenance")
async def maintain_wiring(request: MaintenanceRequest, db: Session = Depends(get_db)):
    from app.services.execution_exclusion_guard import release_unsafe_diagnostic, try_acquire_unsafe_diagnostic
    from app.services.instrument_test_lease import positioner_refresh_busy
    from app.services.road_test.conducted_runner import _unsettled
    from app.services.test_case_runner import has_active_case_run, has_running_case_run_row

    if (positioner_refresh_busy() or has_active_case_run() is not None
            or has_running_case_run_row(db) is not None or _unsettled(db)):
        raise HTTPException(409, "仪器正在使用或尚未确认停发，暂时不能登记改线。")
    token = try_acquire_unsafe_diagnostic("维护实验室传导接线")
    if not token:
        raise HTTPException(409, "设备正在使用或尚待确认停发，请在停止后登记改线。")
    try:
        return _save_maintenance(request, db)
    finally:
        release_unsafe_diagnostic(token)


def _save_maintenance(request, db):
    from app.services.road_test.conducted_maintenance import cable_change
    lab, row, topology, mapping = _validated_wiring(request, db)
    state = maintenance_state(lab)
    digest = _wiring_digest(topology)
    if state["revision"] != request.previous_revision or request.confirmed_preview != digest:
        raise HTTPException(409, "实验室或拓扑已更新，请重新读取后再保存。")
    key = str(row.id)
    metadata = dict(lab.extra_metadata or {})
    if request.connection_id is not None or request.new_cable is not None:
        edges = [c for c in topology.connections if c.connection_id == request.connection_id]
        if state["topology_id"] != key or len(edges) != 1 or not (request.new_cable or "").strip():
            raise HTTPException(422, "请在当前接线中选择一根电缆，填写新线标识。")
        event = cable_change(topology, mapping, edges[0], request.new_cable.strip())
        if not event["paths"]:
            raise HTTPException(422, "所选电缆无法对应到发收路径。")
        metadata["conducted_cable_changes"] = [*state["changes"], event]
    if request.emulator_ports is not None:
        if state["topology_id"] != key or request.connection_id or request.new_cable:
            raise HTTPException(409, "请从当前拓扑单独保存端口修改。")
        graph = topology.model_copy(deep=True)
        known = {c.connection_id for c in graph.connections}
        if set(request.emulator_ports) - known:
            raise HTTPException(409, "接线已改变，请重新读取端口。")
        for c in graph.connections:
            if c.connection_id in request.emulator_ports:
                port = request.emulator_ports[c.connection_id]
                if c.target_device_id == graph.channel_emulator.device_id:
                    c.target_port = port
                else:
                    c.source_port = port
        new_mapping = _topology_ports(graph)
        if graph.connections != topology.connections:
            # 新接法仅属于本实验室；保留其他实验室和历史工程所用的原图。
            blob = json.loads(row.devices)
            blob["connections"] = [c.model_dump(mode="json") for c in graph.connections]
            next_row = Topology(name=row.name, description=row.description, topology_type="conducted",
                                devices=json.dumps(blob), is_active=True, is_default=False)
            db.add(next_row)
            db.flush()
            key, digest = str(next_row.id), _wiring_digest(graph)
            graph.id = key
            changes = list(state["changes"])
            for old, new in zip(topology.connections, graph.connections):
                if old != new:
                    changes.append(cable_change(topology, mapping, old, "原端口已断开"))
                    changes.append(cable_change(graph, new_mapping, new, "电缆已改接"))
            metadata["conducted_cable_changes"] = changes
    if key != state["topology_id"] and request.emulator_ports is None and state["topology_id"]:
        try:
            previous = network_topology_service.get(db, state["topology_id"])
        except (KeyError, TypeError, ValueError):
            previous = None
        previous_edges = [c.model_dump(mode="json") for c in previous.connections] if previous else []
        changes = list(state["changes"])
        for c in topology.connections:
            if c.model_dump(mode="json") not in previous_edges:
                reason = "切换接线后启用的端口" if previous else "原拓扑已无法读取，须复校当前路径"
                changes.append(cable_change(topology, mapping, c, reason))
        metadata["conducted_cable_changes"] = changes
    metadata["current_conducted_topology"] = key
    metadata["conducted_wirings"] = {**metadata.get("conducted_wirings", {}), key:digest}
    lab.extra_metadata = metadata
    db.commit()
    return maintenance_state(lab)


@router.post("/lab-wiring")
def lab_wiring(request: LabWiringRequest, db: Session = Depends(get_db)):
    """为实验室确认传导接线，供不同工程和场景使用。"""
    lab, row, topology, mapping = _validated_wiring(request, db)
    key = str(row.id)
    digest = _wiring_digest(topology)
    preview = scenario_digest([str(lab.id), key, digest, mapping])
    registered = lab_wirings(lab).get(key) == digest
    if request.confirmed_preview:
        if request.confirmed_preview != preview:
            raise HTTPException(409, "预览后接线已改变，请重新核对端口。")
        if not registered:
            metadata = dict(lab.extra_metadata or {})
            metadata["conducted_wirings"] = {**metadata.get("conducted_wirings", {}), key: digest}
            lab.extra_metadata = metadata
            db.commit()
        registered = True
    return dict(preview=preview, port_mapping=mapping, registered=registered)


def check_independent_device_mode(db, digest):
    from app.api.road_test_ota import registrations as ota_registrations
    from app.models.device_project_origin import DeviceProjectOrigin
    ota_known = any(r.get("sha256") == digest and r.get("kind") in (None, "smu")
                    for profile in db.query(LabProfile) for r in ota_registrations(profile))
    origins = db.query(DeviceProjectOrigin).filter(
        DeviceProjectOrigin.record["asset_sha256"].as_string() == digest)
    if ota_known or any((r.record or {}).get("mode") == "ota" for r in origins):
        raise ValueError("此文件摘要已有空口工程来源，不能采用独立传导端口分配。请核对设备文件及其构建来源。")


def has_registered_device_ports(lab, topology_id, asset_id, asset_digest, topology_digest, mapping):
    return any(r.get("device_ports_registered") is True and r.get("direction") == "downlink"
               and r.get("topology_id") == topology_id and r.get("asset_id") == asset_id
               and r.get("sha256") == asset_digest and r.get("topology_sha256") == topology_digest
               and r.get("port_mapping") == mapping for r in _registrations(lab))


@router.post("/wiring")
def conducted_wiring(request: WiringRequest, db: Session = Depends(get_db)):
    """先预览各通路端口，仅在操作员确认同一份预览后登记。"""
    lab, topology_row, topology, rows = _validated_wiring(request, db)
    asset = db.query(ChannelAsset).filter_by(id=request.asset_id).with_for_update().first()
    try:
        TestChannelReference(kind="smu", sha256=request.sha256).verify(asset)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    try:
        check_independent_device_mode(db, request.sha256)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if str(asset.payload["scd_config"].get("mimo", "")).lower() != f"{_wiring_tx_count(topology)}x2":
        raise HTTPException(409, "设备工程的发收规模与当前传导接线不一致。")
    scenario = get_scenario_by_id(request.scenario_id) or _get_custom_scenario(db, request.scenario_id)
    if not scenario:
        raise HTTPException(404, "所选场景不存在。")
    snapshot = scenario.model_dump(mode="json", exclude={"created_at","updated_at"})
    active = current_topology_id(lab)
    if active and active != str(topology_row.id):
        raise HTTPException(409, "设备工程的端口分配须对应本实验室的当前接线。")
    key = dict(asset_id=str(asset.id), topology_id=str(topology_row.id), scenario_id=request.scenario_id, direction="downlink")
    entry = dict(**key, device_ports_registered=True, sha256=request.sha256, scenario_sha256=scenario_digest(snapshot),
                 scenario_version=scenario.version, reference_scenario=snapshot, port_mapping=rows, topology_sha256=_wiring_digest(topology))
    token = scenario_digest([str(lab.id), entry])
    metadata = dict(lab.extra_metadata or {})
    entries = metadata.get("vrt_conducted", [])
    if not isinstance(entries, list):
        raise HTTPException(409, "已有传导登记无法读取，请先修复实验室记录。")
    matching = matching_registrations([r for r in entries if isinstance(r,dict) and r.get("kind") != "asc_manifest" and all(r.get(k)==v for k,v in key.items())],
                                      snapshot, entry["scenario_sha256"])
    previous = matching[0] if len(matching) == 1 else {}
    old_rows, _ = _mapping(previous.get("port_mapping", []), topology)
    equivalent = (len(matching) == 1 and previous.get("kind") != "asc_manifest"
                  and previous.get("sha256") == request.sha256
                  and sorted(old_rows, key=lambda row:(row["tx"],row["rx"])) == rows)
    if matching and not equivalent:
        raise HTTPException(409, "已有登记与本次端口预览冲突，请核对原登记。")
    existing = has_registered_device_ports(lab, str(topology_row.id), str(asset.id), request.sha256, entry["topology_sha256"], rows)
    if request.confirmed_preview:
        if request.confirmed_preview != token:
            raise HTTPException(409, "预览后场景、文件或接线已改变，请重新核对端口。")
        if not existing:
            updated = ([{**r, **entry} if r is previous else r for r in entries] if equivalent else [*entries,entry])
            lab.extra_metadata = {**metadata,"vrt_conducted":updated}
            db.commit()
    return dict(preview=token, port_mapping=rows, registered=bool(existing or request.confirmed_preview))


_PENDING_CALIBRATION = "逐端口传导校准待核对：请先完成逐路接线核对。"


def _project_working_point(asset, network, frequency_mhz, device_carrier_hz, diagnostic):
    scd = asset.payload["scd_config"]
    working_point = vendor_scd_frequency_identity(scd, allow_legacy_nr=True)
    center_hz = device_carrier_hz if device_carrier_hz is not None else working_point.center_frequency_hz
    evidence = {"center_frequency_hz": center_hz,
                "bandwidth_mhz": working_point.bandwidth_mhz}
    reasons = []
    if diagnostic is not None and frequency_mhz is None:
        reasons.append("测试载频未知，无法核对工程与测试是否同频。")
    if frequency_mhz is not None and frequency_mhz * 1e6 != center_hz:
        reasons.append("场景指定的中心频率与工程工作点不一致。")
    lte = network.type == "LTE"
    if not lte and scd.get("mimo", "").lower() != "4x2":
        reasons.append("现有真实 NR 传导流程仅支持四发两收。")
    same_b41 = lte and network.band.upper() == "B41" and scd["band"].upper() in {"N41", "B41"}
    if lte and (not same_b41 or scd.get("mimo", "").lower() != "2x2"):
        reasons.append("此 LTE 传导流程需要 B41 的两发两收传导设备工程。")
    if scd["band"].casefold() != network.band.casefold() and not same_b41:
        reasons.append("工程登记的频段与场景不一致。")
    bandwidth_matches = (working_point.bandwidth_mhz >= network.bandwidth_mhz if lte
                         else working_point.bandwidth_mhz == network.bandwidth_mhz)
    if not bandwidth_matches:
        reasons.append("工程登记的带宽与场景不一致。")
    return evidence, reasons


def real_preflight(db, hal, lab, asset, network, *, calibration_id=None, scope=None, mapping=(), duration_s=0, frequency_mhz=None, scenario_snapshot=None, device_carrier_hz=None, test_settings=None, diagnostic=None, topology=None):
    """核对真实设备所需的已登记证据；此处不取得控制权。"""
    evidence, reasons = _project_working_point(asset, network, frequency_mhz, device_carrier_hz, diagnostic)
    center_hz = evidence["center_frequency_hz"]
    working_point = vendor_scd_frequency_identity(asset.payload["scd_config"], allow_legacy_nr=True)
    lte = network.type == "LTE"
    if not lte and scope is not None and scope.get("tx_power_dbm") is None:
        reasons.append("需要唯一的基站小区功率工作点，物理端口功率另从现场读数核对。")
    try:
        station = resolve_base_station_binding(db, hal, lab)
    except ValueError as exc:
        reasons.append(f"实验室的基站绑定未就绪：{exc}")
    else:
        if diagnostic is not None and topology is not None:
            reasons.extend(check_device(db, topology.base_station, station, "基站", frequency_mhz))
        evidence["base_station_binding_digest"] = station.binding_digest
        if lte:
            if (station.manifest is None or station.manifest.adapter_id != "cmw500" or not station.profile
                    or not station.profile.lte_2x2_internal_route or station.status != "configured"):
                reasons.append("LTE 传导需要绑定 CMW500 并登记两路输出的内部接线。")
            else:
                evidence["lte_station"] = {"resolution": {"adapter": "cmw500", "status": station.status,
                    "execution_mode": station.execution_mode, "profile": station.profile.model_dump(mode="json")}}
        evidence["base_station_connection_id"] = station.instrument_connection_id
        if station.execution_mode != "real" or not station.instrument_connection_id or station.status not in ("configured", "not_applicable"):
            reasons.append("该实验室未绑定可用于此次执行的真实基站。")
    scope = {**(scope or {}), "center_frequency_hz": center_hz,
             "bandwidth_mhz": working_point.bandwidth_mhz,
             "base_station_binding_digest": evidence.get("base_station_binding_digest")}
    if lte:
        scope.pop("tx_power_dbm", None)
        scope.update(bandwidth_mhz=network.bandwidth_mhz, f64_bandwidth_mhz=working_point.bandwidth_mhz,
                     lte_rs_epre_dbm=test_settings.lte_rs_epre_dbm if test_settings else None)
        if scope["lte_rs_epre_dbm"] is None or not test_settings or test_settings.lte_window_subframes is None:
            reasons.append("请明确填写 CMW500 下行参考信号功率和每次测量的子帧数。")
    calibration = (select_applicable(db, calibration_id, scope, mapping, duration_s=duration_s, scenario_snapshot=scenario_snapshot)
                   if mapping and diagnostic is None else dict(id=None, applicable=False, reasons=[], scope=scope, ports=[]))
    evidence["calibration"] = calibration
    if diagnostic is None:
        reasons.extend(calibration["reasons"] if mapping else [_PENDING_CALIBRATION])
    else:
        evidence["diagnostic_power_policy"] = "not_evaluated"
    return evidence, reasons


def device_entries(db, version):
    for lab in db.query(LabProfile).filter_by(is_active=True):
        for entry in _registrations(lab):
            if (entry.get("kind") not in (None, "smu") or entry.get("direction") != "downlink"
                    or entry.get("road_project_version") != version):
                continue
            try:
                UUID(str(entry["asset_id"]))
            except (ValueError, KeyError):
                continue
            if re.fullmatch("[0-9a-f]{64}", str(entry.get("sha256", ""))):
                yield entry


def device_projects(db, version):
    return sorted({(entry["asset_id"], entry["sha256"]) for entry in device_entries(db, version)})


def verified_device_mapping(db, selection, mapping):
    channel = selection.channel_reference
    version = selection.road_project.version
    for entry in device_entries(db, version):
        if entry["asset_id"] == str(selection.asset_id) and entry["sha256"] == channel.sha256:
            try:
                known = [Path.model_validate(row).model_dump() for row in entry["port_mapping"]]
            except (KeyError, TypeError, ValidationError):
                continue
            if sorted(known, key=lambda row: (row["tx"], row["rx"])) == mapping:
                return
    raise ValueError("缺少与该设备文件、下行方向及逐路端口分配一致的设备工程依据。")


def project_selection_entries(db, selection, lab, topology, scenario_sha256, scenario_version):
    """只从当前工程取波形，只从所选实验室取接线。设备工程另核对来源关系。"""
    from app.api.mpdb_projects import _scene_library
    from zipfile import ZipFile
    ref = selection.road_project
    key = str(selection.topology_id)
    if not lab or not lab.is_active or not topology or not topology.is_validated or topology.validation_errors:
        raise ValueError("请为所选实验室确认已验证的传导接线。")
    if lab_wirings(lab).get(key) != _wiring_digest(topology):
        raise ValueError("本实验室尚未确认该套接线，或电缆已改变，请重新核对端口。")
    mapping = _topology_ports(topology)
    entry = dict(asset_id=str(selection.asset_id), scenario_sha256=scenario_sha256,
                 scenario_version=scenario_version, topology_sha256=_wiring_digest(topology), port_mapping=mapping)
    channel = selection.channel_reference
    directory = _scene_library() / ref.source_sha256 / ref.version
    scene = json.loads((directory / "scene.json").read_text())
    if (scene.get("mode") != "conducted" or scene.get("direction") != "downlink"
            or scene.get("source_sha256") != ref.source_sha256 or scene.get("version") != ref.version
            or len(scene["tx_ports"]) != (_wiring_tx_count(topology) if channel.kind == "smu" else 4) or len(scene["rx_ports"]) != 2):
        raise ValueError("本次准备要求已保存的下行工程，其端口数必须与传导接线一致。")
    if channel.kind == "smu":
        if scene.get("source_kind") == "standard_cdl_conducted":
            raise ValueError("此标准传导工程只提供模拟波形。")
        # 文件和道路版本的对应关系必须有设备工程登记佐证。只读身份，不复用其他实验室的校准和接线。
        verified_device_mapping(db, selection, mapping)
        return [{**entry, "road_project_version": ref.version, "sha256": channel.sha256}]
    if channel.kind != "asc_manifest" or entry["asset_id"] != scene["project_id"]:
        raise ValueError("模拟播放必须使用本次选择的传导工程。")
    with ZipFile(directory / "project.zip") as archive:
        digest = hashlib.sha256(archive.read("manifest.json")).hexdigest()
    if channel.sha256 != digest:
        raise ValueError("原包的模拟播放清单与所选版本不一致。")
    return [{**entry, "kind":"asc_manifest", "sha256":digest, "name":scene["name"],
             "project_archive":directory / "project.zip"}]


def diagnostic_project_entries(db, selection, scenario_sha256, scenario_version):
    """工程归属取自同一文件的记录。实际接线只取本次选择的拓扑。"""
    from app.api.road_test_ota import registrations as ota_registrations
    from app.models.device_project_origin import DeviceProjectOrigin
    from app.services.road_test.device_projects import configuration_key, returned_devices
    from app.services.road_test.propsim_return import BuildResult, verify_dependencies
    asset_id, digest = str(selection.asset_id), selection.channel_reference.sha256
    facts = []
    records = []
    for lab in db.query(LabProfile).filter_by(is_active=True):
        for mode, entries in (("conducted", _registrations(lab)), ("ota", ota_registrations(lab))):
            records.extend((lab, mode, entry) for entry in entries)
    records.extend(returned_devices(db, []))
    keys = set()
    selected_sources = []
    for lab, mode, entry in records:
        if (entry.get("kind") in (None, "smu") and entry.get("asset_id") == asset_id
                and entry.get("sha256") == digest and entry.get("direction") == "downlink"):
            facts.append((mode, entry))
            key = configuration_key(lab.id, mode, entry)
            keys.add(key)
            if not selection.device_configuration_key or selection.device_configuration_key == key:
                selected_sources.append(entry)
    if selection.device_configuration_key and selection.device_configuration_key not in keys:
        raise ValueError("所选配置与设备工程的来源或文件摘要不同。")
    asset = db.get(ChannelAsset, selection.asset_id)
    if not asset or not asset.is_active:
        raise ValueError("所选设备工程不存在或已停用。")
    for row in db.query(DeviceProjectOrigin).filter(DeviceProjectOrigin.record["asset_sha256"].as_string() == digest):
        stored = row.record
        if "result" not in stored:
            continue
        if row.configuration_key not in keys or stored.get("mode") != "conducted":
            raise ValueError("该设备文件的构建回执与当前传导来源不一致。")
        result = BuildResult.model_validate(stored["result"])
        # 模拟只使用登记时冻结的工程身份，不访问仪器共享盘。
        if not all(is_mock_driver(get_hal_service().drivers.get(k)) for k in ("baseStation", "channelEmulator")):
            verify_dependencies(db, asset, result.dependencies)
    if {mode for mode, _ in facts} != {"conducted"}:
        raise ValueError("无法从该设备文件的来源唯一确认它是下行传导工程。")
    ref = selection.road_project
    if ref and not any(e.get("road_project_version") == ref.version and e.get("source_sha256") == ref.source_sha256
                       for e in selected_sources):
        raise ValueError("所选道路工程版本与设备文件的来源不匹配。")
    return [dict(asset_id=asset_id, sha256=digest, scenario_sha256=scenario_sha256,
                 scenario_version=scenario_version, road_project_version=ref.version if ref else None)]


def resolve(db: Session, selection: Selection, *, playback_files=None, verify_saved: bool = False,
            rehearsal_losses: dict[str, float] | None = None):
    from app.services.road_test.prepared_device import device_for_test, select_registered_device
    rehearsal = rehearsal_losses is not None or selection.simulated_calibration_id is not None
    if rehearsal and (selection.calibration_id or (rehearsal_losses is not None and selection.simulated_calibration_id)
                      or not selection.channel_reference or selection.channel_reference.kind != "smu"
                      or not all(is_mock_driver(get_hal_service().drivers.get(k)) for k in ("baseStation", "channelEmulator"))):
        raise HTTPException(409, "演练只支持模拟设备工程，不能与实测校准或其他演练混用。")
    lab = db.get(LabProfile, selection.lab_profile_id) if selection.lab_profile_id else None
    current = current_topology_id(lab)
    mismatch = bool(current and selection.topology_id and str(selection.topology_id) != current)
    if current and selection.topology_id is None:
        selection = selection.model_copy(update={"topology_id":UUID(current)})
    scenario = get_scenario_by_id(selection.scenario_id) or _get_custom_scenario(db, selection.scenario_id)
    if not scenario:
        raise HTTPException(404, "所选场景不存在。")
    edit_record = {}
    scenario = apply_scene_edits(scenario, selection.scene_edits, edit_record)
    requested_network = effective_network(scenario, selection.test_settings)
    selected_binding = None
    if (selection.diagnostic is None and lab and selection.channel_reference and selection.channel_reference.kind == "smu"
            and requested_network.type == "LTE" and requested_network.band.upper() == "B41"
            and all(is_mock_driver(get_hal_service().drivers.get(k)) for k in ("baseStation", "channelEmulator"))):
        # 只按所选实验室自动进入模拟；不能因为全局装载了模拟驱动而改变正式请求。
        try:
            selected_binding = resolve_channel_emulator_binding(db, get_hal_service(), lab)
        except ValueError as exc:
            raise HTTPException(409, f"实验室的信道仿真器绑定未就绪：{exc}") from exc
        if selected_binding.execution_mode == "simulated":
            selection = selection.model_copy(update={"diagnostic": DiagnosticRequest()})
    # 演练只走设备工程诊断；不支持的请求不能落入常规工程共享盘复核。
    if rehearsal and (selection.diagnostic is None or requested_network.type != "LTE"
                      or requested_network.band.upper() != "B41"):
        raise HTTPException(409, "请先选择模拟仪器和 LTE B41 两发两收传导诊断。")
    reasons = ["所选接线与实验室当前采用的拓扑不同，请按现用拓扑重新准备。"] if mismatch else []
    if lab and not current and len(lab_wirings(lab)) > 1:
        reasons.append("实验室登记了多套传导拓扑，请在实验室的射频拓扑中选定当前接线。")
    execution_blockers = []
    device_carrier_hz = None
    try:
        if selection.diagnostic is None:
            selection = select_registered_device(db, selection, lab, "conducted")
    except (TypeError, KeyError, ValueError) as exc:
        reasons.append(f"设备工程配置无法核对：{exc}")
    if selection.channel_reference and selection.channel_reference.kind == "smu":
        from app.models.device_project_origin import DeviceProjectOrigin
        origin = db.get(DeviceProjectOrigin, selection.device_configuration_key) if selection.device_configuration_key else None
        if not (origin and (origin.record or {}).get("result")):
            try:
                check_independent_device_mode(db, selection.channel_reference.sha256)
            except ValueError as exc:
                reasons.append(str(exc))
    ids = selection.model_dump(mode="json")
    if selection.diagnostic is None:
        ids.pop("diagnostic")
    elif selection.calibration_id or selection.receiver_power:
        reasons.append("真机诊断不使用正式校准，也不按估计的接收端功率调整输出。")
    if selection.device_configuration_key is None:
        ids.pop("device_configuration_key")
    if selection.channel_reference is None:
        ids.pop("channel_reference")
    if selection.road_project is None:
        ids.pop("road_project")
    freeze_settings(ids, selection.test_settings)
    if selection.receiver_power is None:
        ids.pop("receiver_power")
    if selection.calibration_id is None:
        ids.pop("calibration_id")
    if selection.simulated_calibration_id is None:
        ids.pop("simulated_calibration_id")
    ids.pop("scene_edits", None)
    ids.update(edit_record)
    scenario_snapshot = scenario.model_dump(mode="json", exclude={"created_at", "updated_at"})
    scenario_sha256 = scenario_digest(scenario_snapshot)
    pending = []
    network, frequency = resolve_network(selection, scenario, reasons)
    settings = selection.test_settings
    instrument_goal = settings is not None and settings.traffic.type == "cmw_dl_throughput"
    has_lte_diagnostic_fields = bool(
        instrument_goal
        or (
            settings
            and any(
                getattr(settings, field) is not None
                for field in (
                    "source_execution_id",
                    "source_test_case_id",
                    "lte_transmission_mode",
                    "lte_uldl_configuration",
                    "lte_special_subframe",
                    "lte_rmc_version",
                )
            )
        )
    )
    if selection.diagnostic is not None:
        if not instrument_downlink_only((ids.get("test_settings") or {}).get("traffic") or {}):
            execution_blockers.append("本诊断只测 CMW500 独立窗口的下行吞吐量，不测 FTP 或其他应用业务；请修改本次测量目标。")
    elif has_lte_diagnostic_fields:
        reasons.append("CMW500 LTE 帧结构参数、测试用例来源和仪表下行吞吐目标只适用于 LTE B41 两发两收传导诊断。")
    if settings and settings.source_test_case_id:
        case_matches = test_case_templates(db, settings.source_test_case_id)
        if not case_matches:
            if not verify_saved:
                reasons.append("所选测试用例不存在或未配置 LTE 网络参数，请重新选择或直接填写本次参数。")
        else:
            template = case_matches[0]
            ids["network_test_case"] = template.model_dump(mode="json")
            if network is not None:
                effective_case = dict(
                    expected_network=network.type,
                    band=network.band,
                    bandwidth_mhz=network.bandwidth_mhz,
                    center_frequency_mhz=frequency,
                    lte_rs_epre_dbm=settings.lte_rs_epre_dbm,
                    lte_window_subframes=settings.lte_window_subframes,
                    lte_transmission_mode=settings.lte_transmission_mode,
                    uldl_configuration=settings.lte_uldl_configuration,
                    special_subframe=settings.lte_special_subframe,
                    rmc_version=settings.lte_rmc_version,
                )
                original_case = {
                    **template.settings.model_dump(),
                    "lte_transmission_mode": template.lte_transmission_mode,
                    "uldl_configuration": template.uldl_configuration,
                    "special_subframe": template.special_subframe,
                    "rmc_version": template.rmc_version,
                }
                ids["network_test_case_changes"] = {
                    k: {"original": v, "effective": effective_case[k]}
                    for k, v in original_case.items()
                    if effective_case[k] != v
                }
    if settings and settings.source_execution_id:
        choices = sources(db, settings.source_execution_id)
        if not choices:
            reasons.append("来源执行不存在、未完成或缺少真实接入和吞吐回执，请重新选择。")
        else:
            source = choices[0]
            ids["network_source"] = source.model_dump(mode="json")
            mac = source._mac
            has_direct_mac_override = any(
                getattr(settings, field) is not None
                for field in (
                    "lte_transmission_mode",
                    "lte_uldl_configuration",
                    "lte_special_subframe",
                    "lte_rmc_version",
                )
            )
            if has_direct_mac_override:
                from app.hal.cmw500_command_profile import (
                    CMW500_LTE_BANDWIDTH_TOKEN_BY_MHZ,
                    CMW500_LTE_FULL_RB_RMC_BY_BANDWIDTH,
                )
                base_profile = mac.profile if mac is not None else None
                bw_token = CMW500_LTE_BANDWIDTH_TOKEN_BY_MHZ.get(network.bandwidth_mhz) if network is not None else None
                rmc_plan = CMW500_LTE_FULL_RB_RMC_BY_BANDWIDTH.get(bw_token or "") if bw_token else None
                rmc_required = bool(rmc_plan and rmc_plan.tdd_dl_version_required)
                frozen, missing_blockers, invalid_reasons = build_diagnostic_lte_mac_profile(
                    bandwidth_mhz=network.bandwidth_mhz if network is not None else None,
                    duplex_mode=network.duplex_mode if network is not None else None,
                    transmission_mode=(
                        settings.lte_transmission_mode
                        if settings.lte_transmission_mode is not None
                        else getattr(base_profile, "transmission_mode", None)
                    ),
                    uldl_configuration=(
                        settings.lte_uldl_configuration
                        if settings.lte_uldl_configuration is not None
                        else getattr(base_profile, "uldl_configuration", None)
                    ),
                    special_subframe=(
                        settings.lte_special_subframe
                        if settings.lte_special_subframe is not None
                        else getattr(base_profile, "special_subframe", None)
                    ),
                    rmc_version=(
                        settings.lte_rmc_version
                        if settings.lte_rmc_version is not None
                        else (getattr(base_profile, "rmc_version", None) if rmc_required else None)
                    ),
                    window_subframes=(
                        settings.lte_window_subframes
                        if settings.lte_window_subframes is not None
                        else (base_profile.statistical_window.count if base_profile is not None else None)
                    ),
                )
                execution_blockers.extend(missing_blockers)
                reasons.extend(invalid_reasons)
                if frozen is not None:
                    ids["diagnostic_mac_profile"] = frozen.model_dump(mode="json")
            elif (network is None or mac is None or mac.profile.duplex != "tdd" or source.duplex_mode != "tdd"
                    or network.duplex_mode != "TDD" or source.mimo_layers != 2
                    or source.lte_transmission_mode != mac.profile.transmission_mode
                    or source.settings.bandwidth_mhz != network.bandwidth_mhz):
                reasons.append("来源执行的 LTE 双工、传输模式、两层、带宽或上下行帧结构无法与本次 B41 核对，请更换来源或直接填写本次帧结构参数。")
            else:
                from app.hal.base_station_mac_profile import FrozenMacTestProfile
                profile = mac.profile
                if settings.lte_window_subframes is not None:
                    window = profile.statistical_window.model_copy(update={"count": settings.lte_window_subframes})
                    profile = profile.model_copy(update={"statistical_window": window})
                ids["diagnostic_mac_profile"] = FrozenMacTestProfile.freeze(profile).model_dump(mode="json")
            if network is not None:
                effective = dict(expected_network=network.type, band=network.band, bandwidth_mhz=network.bandwidth_mhz,
                                 center_frequency_mhz=frequency, lte_rs_epre_dbm=settings.lte_rs_epre_dbm,
                                 lte_window_subframes=settings.lte_window_subframes)
                ids["network_source_changes"] = {k: {"original": v, "effective": effective[k]}
                    for k, v in source.settings.model_dump().items() if effective[k] != v}
    elif selection.diagnostic is not None:
        frozen, missing_blockers, invalid_reasons = build_diagnostic_lte_mac_profile(
            bandwidth_mhz=network.bandwidth_mhz if network is not None else None,
            duplex_mode=network.duplex_mode if network is not None else None,
            transmission_mode=settings.lte_transmission_mode if settings else None,
            uldl_configuration=settings.lte_uldl_configuration if settings else None,
            special_subframe=settings.lte_special_subframe if settings else None,
            rmc_version=settings.lte_rmc_version if settings else None,
            window_subframes=settings.lte_window_subframes if settings else None,
        )
        execution_blockers.extend(missing_blockers)
        reasons.extend(invalid_reasons)
        if frozen is not None:
            ids["diagnostic_mac_profile"] = frozen.model_dump(mode="json")
    if selection.direction != "downlink":
        reasons.append("当前只支持下行传导。")
    if not lab or not lab.is_active:
        reasons.append("请选择已启用的实验室。")
    record = db.get(Topology, selection.topology_id) if selection.topology_id else None
    topology = None
    if record and record.is_active and record.topology_type == "conducted":
        try:
            topology = network_topology_service.get(db, str(record.id))
        except (ValueError, KeyError, TypeError):
            reasons.append("接线拓扑的设备或电缆登记不完整。")
    # 诊断稍后用当前电缆重新核对每条路径，不依赖过去点击验证后留下的标志。
    topology_ready = bool(topology and (selection.diagnostic is not None or
                                       (topology.is_validated and not topology.validation_errors)))
    if selection.diagnostic is not None and topology:
        for slot, label in (("base_station", "基站"), ("channel_emulator", "信道仿真器"), ("dut", "接收设备")):
            if getattr(topology, slot).device_type != slot:
                reasons.append(f"所选拓扑的{label}位置与其中声明的设备类型不一致。")
    if not topology:
        reasons.append("请选择与设备工程匹配的下行传导接线方案。")
    elif topology.base_station.tx_ports < _wiring_tx_count(topology) or topology.dut.antenna_ports < 2:
        reasons.append(f"接线方案有 {topology.base_station.tx_ports} 个发射口、{topology.dut.antenna_ports} 个接收口；请更换与工程匹配的接线方案。")
        topology_ready = False
    elif not topology_ready:
        reasons.append("请先验证所选传导接线方案并处理端口冲突。")
    registration_key = {key: ids[key] for key in ("scenario_id", "direction", "topology_id")}
    candidates = [entry for entry in _registrations(lab)
                  if all(entry.get(key) == value for key, value in registration_key.items())]
    explicit_wiring = selection.diagnostic is None and selection.use_lab_wiring is True
    if explicit_wiring and not (selection.road_project and selection.channel_reference):
        raise HTTPException(422, "按实验室接线配置时，请同时选择道路工程版本和本次播放文件。")
    if not explicit_wiring:
        ids.pop("use_lab_wiring", None)
    try:
        if selection.diagnostic is not None and selection.channel_reference and selection.channel_reference.kind == "smu":
            candidates = diagnostic_project_entries(db, selection, scenario_sha256, scenario.version)
        elif selection.device_configuration_key:
            pin, ref, device_carrier_hz = device_for_test(db, selection, lab, "conducted", scenario_snapshot)
            if ref:
                selection = selection.model_copy(update={"road_project":ref})
                ids["road_project"] = ref.model_dump(mode="json")
            if device_carrier_hz is not None:
                frequency = check_asset_frequency(frequency, device_carrier_hz / 1e6, reasons)
            candidates = [pin]
        elif explicit_wiring:
            scoped = matching_registrations(candidates, scenario_snapshot, scenario_sha256)
            candidates = project_selection_entries(db, selection, lab, topology, scenario_sha256, scenario.version)
            current = candidates[0]
            exact = [r for r in scoped if r.get("asset_id") == current["asset_id"]
                     and r.get("sha256") == current["sha256"] and r.get("port_mapping") == current["port_mapping"]
                     and r.get("topology_sha256") == current["topology_sha256"]]
            if len(exact) == 1 and "receiver_power_evidence" in exact[0]:
                current["receiver_power_evidence"] = exact[0]["receiver_power_evidence"]
        else:
            candidates = registrations_for_project(selection.road_project, "conducted", candidates)
    except (OSError, KeyError, ValueError, TypeError, BadZipFile) as exc:
        candidates = []
        reasons.append(f"道路工程清单无法核对：{exc}")
    candidates = [r for r in candidates if r.get("asset_id") == ids["asset_id"]]
    asset = db.get(ChannelAsset, selection.asset_id) if selection.asset_id else None
    manifest_selected = selection.channel_reference and selection.channel_reference.kind in ("asc_manifest", "ota_manifest")
    if manifest_selected:
        asset = None
    elif selection.channel_reference:
        try:
            selection.channel_reference.verify(asset)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if selection.channel_reference.kind == "cdl":
            raise HTTPException(409, "标准 CDL 探头波形不能用于传导测试。")
    if asset is not None and asset.source_type == "vendor_file":
        candidates = [r for r in candidates if r.get("kind") != "asc_manifest"]
    if manifest_selected:
        try:
            candidates = selection.channel_reference.manifest_entries(candidates, "asc_manifest")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not candidates and lab and selection.topology_id:
            reasons.append("所选模拟清单与该实验室的文件摘要或场景登记不匹配，请更换清单或核对登记。")
    matches = matching_registrations(candidates, scenario_snapshot, scenario_sha256)
    if (not matches and current and selection.channel_reference
            and selection.channel_reference.kind == "smu" and not selection.road_project
            and not selection.device_configuration_key and topology and current == str(selection.topology_id)):
        # 独立设备文件已由工程师登记其端口分配。新场景仍单独核对工作点和校准。
        digest = _wiring_digest(topology)
        if lab_wirings(lab).get(current) == digest:
            mapping = _topology_ports(topology)
            known = has_registered_device_ports(lab, current, ids["asset_id"], selection.channel_reference.sha256, digest, mapping)
            if known:
                matches = [dict(sha256=selection.channel_reference.sha256, port_mapping=mapping, topology_sha256=digest)]
    if candidates and not matches:
        reasons.append("场景工作条件已变化，或旧登记缺少可核对的场景原文，请重新核对并登记。")
    summary = None
    playback = {}
    mock_registration = matches[0] if len(matches) == 1 and matches[0].get("kind") == "asc_manifest" else None
    if mock_registration:
        if topology and _wiring_tx_count(topology) != 4:
            reasons.append("八路模拟清单需要四发两收的实际映射，不能改用两发接线。")
        try:
            from app.services.road_test.road_project import waveform_files
            location = mock_registration.get("project_archive") or mock_registration["manifest_dir"]
            with waveform_files(location) as files:
                summary = mock_asset(files, mock_registration["name"],
                                     playback_clock=None if selection.road_project else playback,
                                     standalone_selection=selection.road_project is None)
            frequency = check_asset_frequency(frequency, summary.pop("carrier_mhz"), reasons)
            summary["id"] = ids["asset_id"]
            if playback_files is not None:
                playback_files["directory"] = location
        except (KeyError, TypeError, ValueError, OSError) as exc:
            reasons.append(f"模拟资产清单校验失败：{exc}")
        drivers = get_hal_service().drivers
        if not all(is_mock_driver(drivers.get(key)) for key in ("baseStation", "channelEmulator")):
            reasons.append("八路 ASC 清单仅限模拟，基站和信道仿真器必须同时使用模拟驱动。")
    elif asset and asset.is_active and asset.source_type == "vendor_file" and _has_verified_smu_project_truth(
        asset.payload, asset.associated_file_path, asset.center_frequency_hz
    ) and (asset.associated_file_path or "").lower().endswith(".smu"):
        if not selection.channel_reference:
            try:
                check_independent_device_mode(db, asset.payload["smu_project_truth"]["sha256"])
            except ValueError as exc:
                reasons.append(str(exc))
        summary = {"id": str(asset.id), "name": asset.name, "sha256": asset.payload["smu_project_truth"]["sha256"],
                   "instrument_path": asset.associated_file_path,
                   "instrument_connection_id": str(asset.instrument_connection_id) if asset.instrument_connection_id else None}
    elif asset and asset.source_type == "vendor_file":
        reasons.append("请到信道工作台扫描 F64 工程并确认同步，核对文件摘要及工作频率。")
    elif not selection.asset_id:
        reasons.append("请选择本次测试信道。")
    elif lab and topology_ready:
        reasons.append("所选信道未匹配到有效的设备文件或传导模拟清单，请核对实验室登记。")
    mapping = []
    if not (lab and lab.is_active and topology_ready and summary):
        pending.append("请先选择启用的实验室、传导射频拓扑和信道工程，再自动核对接线。"
                       if selection.diagnostic is not None else
                       "传导接线登记待核对：先确认实验室、传导接线方案和所选信道文件。")
    elif selection.diagnostic is not None and not mock_registration:
        try:
            mapping = _topology_ports(topology)
        except HTTPException as exc:
            reasons.append(str(exc.detail))
    elif not matches and not candidates:
        reasons.append("没有与本次场景及接线相符的端口登记，请核对后登记。")
    elif len(matches) > 1:
        reasons.append("匹配到多条传导登记，请核对实验室配置并保留唯一适用项。")
    elif matches and matches[0].get("sha256") != summary["sha256"]:
        reasons.append("已登记的文件摘要已改变，请确认实际工程后重新登记。")
    elif matches and "topology_sha256" in matches[0] and matches[0]["topology_sha256"] != _wiring_digest(topology):
        reasons.append("登记的端口与当前拓扑不一致。请在实验室的射频拓扑中保存现用接线。")
    elif topology and matches:
        mapping, error = _mapping(matches[0].get("port_mapping"), topology)
        if error:
            reasons.append(error)
    binding = None
    if lab and topology and mapping:
        from app.services.road_test.conducted_maintenance import recalibration_reasons
        notes = recalibration_reasons(lab, dict(base_station_id=topology.base_station.device_id,
            channel_emulator_id=topology.channel_emulator.device_id, dut_id=topology.dut.device_id), mapping, None)
        if notes and (mock_registration or selection.diagnostic):
            ids["wiring_notes"] = notes
            from app.services.road_test.conducted_maintenance import affected_paths
            changes = (lab.extra_metadata or {}).get("conducted_cable_changes", [])
            ids["wiring_revision"] = scenario_digest([c for c in changes if affected_paths(
                c, mapping, topology.base_station.device_id, topology.channel_emulator.device_id, topology.dut.device_id)])
    if mock_registration:
        if selection.calibration_id:
            reasons.append("模拟资产不能使用真实传导校准记录。")
        binding = {"execution_mode": "simulated", "mock_only": True}
    elif summary and lab and lab.is_active:
        try:
            bound = selected_binding or resolve_channel_emulator_binding(db, get_hal_service(), lab)
        except ValueError as exc:
            reasons.append(f"实验室的信道仿真器绑定未就绪：{exc}")
        else:
            binding = {"execution_mode": bound.execution_mode, "binding_digest": bound.binding_digest,
                       "instrument_connection_id": bound.instrument_connection_id,
                       "instrument_model_id": bound.instrument_model_id}
            if bound.execution_mode == "simulated" and selection.diagnostic is not None:
                hal = get_hal_service()
                try:
                    station = resolve_base_station_binding(db, hal, lab)
                    if (station.execution_mode != "simulated" or station.status != "configured"
                            or getattr(bound.manifest, "adapter_id", None) != "propsim_f64"
                            or getattr(station.manifest, "adapter_id", None) != "cmw500"
                            or getattr(hal.drivers.get("baseStation"), "adapter_id", None) != "cmw500"
                            or not all(is_mock_driver(hal.drivers.get(k)) for k in ("baseStation", "channelEmulator"))):
                        raise ValueError("本实验室须使用模拟 CMW500 和模拟 PROPSIM F64。")
                    if topology:
                        reasons.extend(check_device(db, topology.base_station, station, "基站", frequency))
                        reasons.extend(check_device(db, topology.channel_emulator, bound, "信道仿真器", frequency))
                    binding["base_station_binding_digest"] = station.binding_digest
                    binding["simulated_device_project"] = True
                except ValueError as exc:
                    reasons.append(f"模拟绑定未就绪：{exc}")
                working_point, errors = _project_working_point(asset, network, frequency, device_carrier_hz, selection.diagnostic)
                binding["project_working_point"] = working_point
                reasons.extend(errors)
                if not settings or settings.lte_rs_epre_dbm is None or settings.lte_window_subframes is None:
                    reasons.append("请填写本次参考信号功率（RS-EPRE）和每个测量窗口的子帧数。")
            if bound.execution_mode == "real":
                if rehearsal:
                    raise HTTPException(409, "真机传导不能使用模拟端口校准。")
                if not current:
                    reasons.append("尚无法确定本实验室当前的传导拓扑，请先在实验室的射频拓扑中保存现用接线。")
                if selection.diagnostic is not None and topology:
                    reasons.extend(check_device(db, topology.channel_emulator, bound, "信道仿真器", frequency))
                # 接线标识和实际电缆资料均参与比对，改接或更换电缆会使旧记录失效。
                wiring_digest = _wiring_digest(topology) if topology else None
                scope = {"lab_profile_id": str(lab.id), "topology_id": ids["topology_id"],
                         "topology_sha256": wiring_digest if topology else None, "scenario_sha256": scenario_sha256,
                         "asset_sha256": summary["sha256"], "channel_emulator_binding_digest": bound.binding_digest,
                         "direction": selection.direction,
                         "base_station_id": topology.base_station.device_id if topology else None,
                         "channel_emulator_id": topology.channel_emulator.device_id if topology else None,
                         "dut_id": topology.dut.device_id if topology else None,
                         "tx_power_dbm": scenario.base_stations[0].tx_power_dbm if len(scenario.base_stations) == 1 else None}
                if network.type != scenario.network.type and not (
                        selection.diagnostic is not None and ids.get("diagnostic_mac_profile") and network.type == "LTE"):
                    reasons.append("本次协议与已登记的真实基站配置不一致。")
                evidence, blockers = real_preflight(db, get_hal_service(), lab, asset, network,
                                                    calibration_id=selection.calibration_id, scope=scope, mapping=mapping,
                                                    duration_s=scenario.route.duration_s, scenario_snapshot=scenario_snapshot,
                                                    frequency_mhz=frequency,device_carrier_hz=device_carrier_hz,
                                                    test_settings=selection.test_settings, diagnostic=selection.diagnostic, topology=topology)
                if frequency is None:
                    frequency = evidence["center_frequency_hz"] / 1e6
                if evidence["calibration"].get("id"):
                    ids["calibration_id"] = evidence["calibration"]["id"]
                binding["real_preflight"] = evidence
                for blocker in blockers:
                    if blocker == _PENDING_CALIBRATION:
                        pending.append(blocker)
                    else:
                        reasons.append(blocker)
            if (bound.status != "configured" or not asset.instrument_connection_id
                    or not asset.instrument_model_id
                    or str(asset.instrument_connection_id) != bound.instrument_connection_id
                    or str(asset.instrument_model_id) != bound.instrument_model_id):
                reasons.append("工程所属的仪器型号或连接与实验室绑定不一致。")
        if topology and str(asset.payload["scd_config"].get("mimo", "")).lower() != f"{_wiring_tx_count(topology)}x2":
            reasons.append("工程登记的天线规模与当前下行传导接线不一致。")
    if selection.diagnostic is not None and topology and (
        topology.topology_type != "MIMO_2x2" or topology.base_station.tx_ports != 2 or topology.dut.antenna_ports != 2
    ):
        reasons.append("所选接线的天线规模与两发两收诊断不一致。")
    if selection.diagnostic is not None and not (
        binding and (binding.get("execution_mode") == "real" or binding.get("simulated_device_project")) and network and network.type == "LTE"
        and network.band.upper() == "B41" and selection.channel_reference and selection.channel_reference.kind == "smu"
        and topology and _wiring_tx_count(topology) == 2 and not mock_registration
    ):
        reasons.append("此诊断只支持 LTE B41 两发两收的已选传导设备工程，且两个仪器必须同时使用真机或模拟。")
    if selection.diagnostic is not None and topology and binding:
        binding["topology_sha256"] = _wiring_digest(topology)
    elif explicit_wiring and binding and matches:
        binding["topology_sha256"] = matches[0]["topology_sha256"]
    if selection.road_project:
        try:
            playback = project_playback(selection.road_project, "conducted", summary, matches)
        except (OSError, ValueError, TypeError, KeyError, BadZipFile) as exc:
            reasons.append(f"道路工程无法核对：{exc}")

    if mock_registration or selection.test_settings or selection.road_project:
        requested = selection.test_settings.playback_seconds if selection.test_settings else None
        full = playback.get("full_duration_s") if mock_registration else scenario.route.duration_s
        duration_source = playback.get("duration_source") if mock_registration else "场景预设运行时长"
        if selection.diagnostic is not None and playback.get("source_duration_s") is not None:
            full = min(full, playback["source_duration_s"])
            duration_source = "场景预设运行时长与所选工程源轨迹时长中的较短者；不代表设备播放位置"
        if full is None or not math.isfinite(full) or full <= 0:
            reasons.append("未取得可用的播放时长。")
        else:
            if requested is not None and (not mock_registration or requested > full):
                reasons.append("仅模拟清单可从起点缩短播放时长，且不能超过整段时长。")
            playback.update(start_s=0, duration_s=full if requested is None else requested,
                            full_duration_s=full, duration_source=duration_source)
    if binding and binding.get("execution_mode") == "simulated" and summary and not (summary.get("mock_only") or binding.get("simulated_device_project")):
        reasons.append("模拟绑定需要模拟专用播放清单，不能启动设备工程。")
    if selection.receiver_power is not None:
        from app.services.road_test.receiver_power_plan import registered_plan
        try:
            if not summary or len(matches) != 1 or not binding:
                raise ValueError("请先选定与当前场景、工程和端口匹配的登记")
            calibration = (binding.get("real_preflight") or {}).get("calibration") or {}
            plan = registered_plan(matches[0], summary["sha256"], network.bandwidth_mhz,
                                   selection.receiver_power.reference_frame,
                                   selection.receiver_power.targets_dbm, calibration)
            binding["receiver_power_plan"] = plan
            if binding.get("execution_mode") == "real" and not plan["verified_operating_point"]:
                reasons.append("需核对工程电平参考面、输出范围及目标平均功率工作点，方可按此预测发射。")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            reasons.append(f"接收功率计划未通过核对：{exc}")
    check_downlink_band(network, frequency, reasons)
    from app.services.road_test.asset_profiles import resolve_dut_and_sim
    for key in ("dut_profile_id", "sim_profile_id"):
        if ids.get(key) is None:
            ids.pop(key, None)
    dut_snap, sim_snap, asset_profile_reasons = resolve_dut_and_sim(
        db, selection.dut_profile_id, selection.sim_profile_id
    )
    reasons.extend(asset_profile_reasons)
    if dut_snap is not None:
        ids["dut_profile_snapshot"] = dut_snap
    if sim_snap is not None:
        ids["sim_profile_snapshot"] = sim_snap
    if mock_registration and summary and summary.get("mock_only") and topology and mapping and frequency is not None:
        ids["calibration"] = simulated_port_reference(topology, mapping, frequency, network.bandwidth_mhz, lab.id)
    if frequency is not None:
        ids["operating_frequency_mhz"] = frequency
    if playback:
        ids["playback"] = playback
    if binding is None and selection.diagnostic is not None and not pending:
        pending.append("无法核对所选实验室绑定的仪器，请检查实验室和信道工程。")
    elif binding is None and selection.diagnostic is None:
        pending.append("仪器绑定和逐端口校准待核对：先确认实验室和信道文件。")
    if pending:
        ids["pending_checks"] = pending
    if selection.diagnostic is not None:
        ids["idle_cell_configuration_available"] = bool(binding and binding.get("execution_mode") == "real" and not reasons and not pending)
    elif binding and binding.get("execution_mode") == "real" and network.type == "LTE":
        execution_blockers.append("真实 LTE 传导不支持正式业务执行；请选择 LTE B41 两发两收传导诊断，并选择 CMW500 仪表下行吞吐量。")
    reasons.extend(execution_blockers)
    snapshot = {**ids, "scenario_version": scenario.version, "scenario_sha256": scenario_sha256,
            "scenario_snapshot": scenario_snapshot, "lab_name": lab.name if lab else None,
            "asset": summary, "binding": binding, "port_mapping": mapping, "ready": not reasons and not pending, "reasons": reasons}
    if rehearsal:
        if (not snapshot["ready"] or not binding or binding.get("execution_mode") != "simulated"
                or binding.get("simulated_device_project") is not True or frequency is None):
            raise HTTPException(409, "；".join(reasons + pending) or "请先核对模拟两发两收传导设备工程。")
        scope = rehearsal_scope(snapshot, network)
        if rehearsal_losses is not None:
            reference = simulated_port_reference(topology, mapping, frequency, network.bandwidth_mhz, lab.id)
            return preview_rehearsal(scope, reference, rehearsal_losses)
        saved = load_rehearsal(db, lab.id, selection.simulated_calibration_id)
        if scenario_digest(saved["scope"]) != scenario_digest(scope):
            raise HTTPException(409, "接线、设备、工程或测试条件已改变，请取消引用或重新演练。")
        snapshot["simulated_calibration"] = saved
    return snapshot


class ConductedRehearsalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection: Selection
    losses_db: dict[str, Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]] = Field(default_factory=dict)


class ConductedRehearsalSave(ConductedRehearsalRequest):
    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: UUID


@router.post("/rehearsals/preview", response_model=ConductedRehearsalPreview)
def preview_port_rehearsal(request: ConductedRehearsalRequest, db: Session = Depends(get_db)):
    return resolve(db, request.selection, rehearsal_losses=request.losses_db)


@router.post("/rehearsals", response_model=ConductedRehearsalRecord)
def save_port_rehearsal(request: ConductedRehearsalSave, db: Session = Depends(get_db)):
    preview = resolve(db, request.selection, rehearsal_losses=request.losses_db)
    return save_rehearsal(db, preview, request.preview_sha256, request.idempotency_key)


class CalibrationApplicability(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str | None
    applicable: bool
    reasons: list[str]
    scope: dict
    ports: list[dict]
    evidence_sha256: str | None = None


class ConductedPreflight(BaseModel):
    diagnostic_power_policy: Literal["not_evaluated"] | None = Field(default=None, description="本阶段诊断不核验功率，不代表已校准或已确认安全余量。")
    model_config = ConfigDict(extra="allow")
    center_frequency_hz: float | None
    bandwidth_mhz: float | None
    calibration: CalibrationApplicability


class ConductedBinding(BaseModel):
    model_config = ConfigDict(extra="allow")
    execution_mode: str | None
    real_preflight: ConductedPreflight | None = None


class ConductedPreparation(Selection):
    calibration: dict | None = None
    simulated_calibration: ConductedRehearsalRecord | None = None
    diagnostic_mac_profile: dict | None = None
    network_test_case: CmwTestCaseTemplate | None = None
    network_test_case_changes: dict | None = None
    network_source: CmwNetworkSource | None = None
    network_source_changes: dict | None = None
    wiring_revision: str | None = None
    wiring_notes: list[str] = Field(default_factory=list)
    idle_cell_configuration_available: bool = False
    pending_checks: list[str] = Field(default_factory=list)
    operating_frequency_mhz: float | None = None
    dut_profile_snapshot: dict | None = None
    sim_profile_snapshot: dict | None = None
    playback: dict | None = None
    scenario_sha256: str
    scenario_version: str
    scenario_snapshot: dict
    lab_name: str | None
    asset: dict | None
    binding: ConductedBinding | None
    port_mapping: list[Path]
    ready: bool
    reasons: list[str]


@router.post("/prepare", response_model=ConductedPreparation, response_model_exclude_unset=True)
def prepare(selection: Selection, db: Session = Depends(get_db)):
    return resolve(db, selection)


class IdleCellReadback(BaseModel):
    center_frequency_hz: int
    bandwidth_mhz: float
    lte_rs_epre_dbm: float
    cell_off: Literal[True]


@router.post("/configure-idle-cell", response_model=IdleCellReadback, responses={409: {"description": "设备占用，或无法确认停发与配置回读。"}})
async def configure_idle_cell(selection: Selection, db: Session = Depends(get_db)):
    """单独按用例写入已停发的小区，不启动执行，不加载 F64 工程。"""
    from app.services.execution_exclusion_guard import release_unsafe_diagnostic, try_acquire_unsafe_diagnostic
    from app.services.instrument_test_lease import instrument_test_lease, positioner_refresh_busy
    from app.services.road_test.conducted_runner import _unsettled
    from app.services.road_test.conducted_hardware import configure_idle_b41
    from app.services.road_test.measurement_evidence import real_driver_pair
    from app.services.test_case_runner import has_active_case_run, has_running_case_run_row

    if (selection.diagnostic is None or _unsettled(db) or positioner_refresh_busy()
            or has_active_case_run() is not None or has_running_case_run_row(db) is not None):
        raise HTTPException(409, "仅限空闲设备的 LTE B41 传导诊断。")
    token = try_acquire_unsafe_diagnostic("按传导用例配置停发小区")
    if not token:
        raise HTTPException(409, "仪器正由其他操作占用。")
    try:
        snapshot = resolve(db, selection)
        if not snapshot.get("idle_cell_configuration_available"):
            raise HTTPException(409, "；".join(snapshot["reasons"]) or "用例、接线或设备绑定尚未核实。")
        def validate(hal):
            db.expire_all()
            current = resolve(db, selection)
            if (not real_driver_pair(hal.drivers, "LTE") or not current.get("idle_cell_configuration_available")
                    or current.get("binding") != snapshot["binding"]
                    or current.get("diagnostic_mac_profile") != snapshot.get("diagnostic_mac_profile") or _unsettled(db)):
                return "当前设备、接线或用例配置已变化。"
        # 借用仪器资源页已建立的会话并独占操作；不抢面板。CMW 的远程会话释放会执行
        # ensure_safe_idle，遇到外部已开小区时可能替对方停发，此独立配置入口不应触发它。
        async with instrument_test_lease("按传导用例配置停发小区", control_f64=False, control_uxm=False,
                                         enable_monitoring=False, validate_before_remote=validate):
            drivers = get_hal_service().drivers
            scope = snapshot["binding"]["real_preflight"]["calibration"]["scope"]
            from app.services.road_test.conducted_runner import _record_shutdown
            from app.schemas.road_test import ExecutionStatus
            row = None
            def record_station(state, cell):
                nonlocal row
                if state == "pending":
                    row = vrt_execution_service.create(db, mode=TestMode.CONDUCTED, scenario_id=selection.scenario_id,
                        topology_id=snapshot["topology_id"], conducted_setup={**snapshot, "ready": False,
                        "reasons": ["仅用于单独配置停发小区后的复核，不可启动播放。"]}, notes="单独配置停发小区，未启动播放")
                    _record_shutdown(db, row, [], cell, station_only=True)
                    vrt_execution_service.stop(db, str(row.id), expected_status=ExecutionStatus.IDLE)
                elif state == "closed":
                    _record_shutdown(db, row, None)
                elif state == "unconfirmed":
                    vrt_execution_service.fail(db, str(row.id), "停发配置失败，小区关闭未确认；未操作信道仿真器。")
                    raise RuntimeError(f"小区关闭未确认，请在执行 {row.id} 复核停止；未操作信道仿真器。")
            hz, bw, power = await configure_idle_b41(drivers["baseStation"], drivers["channelEmulator"], scope,
                mac_profile=snapshot.get("diagnostic_mac_profile"),
                station_binding=snapshot["binding"]["real_preflight"].get("lte_station"), record_station=record_station)
            _record_shutdown(db, row, None)  # 配置与小区关闭均已回读。
            return dict(center_frequency_hz=hz, bandwidth_mhz=bw, lte_rs_epre_dbm=power, cell_off=True)
    except (RuntimeError, ValueError, OSError) as exc:
        raise HTTPException(409, f"停发配置未确认：{exc}") from exc
    finally:
        release_unsafe_diagnostic(token)


@router.post("/executions", response_model=TestExecution, status_code=201)
def create(selection: Selection, db: Session = Depends(get_db)):
    snapshot = resolve(db, selection)
    row = vrt_execution_service.create(db, mode=TestMode.CONDUCTED, scenario_id=selection.scenario_id,
                                       topology_id=snapshot["topology_id"], conducted_setup=snapshot)
    return vrt_execution_service.to_test_execution(row)




@router.post("/sinr-preview")
def sinr_preview(windows: list[Window] = Body(..., min_length=1, max_length=4096)):
    """逐接收口对照系统仿真的统计窗口；仅返回离线预测。"""
    return {"windows":[budget(window) for window in windows],"formal_measurement":False,"rf_enabled":False}




@router.post("/sinr-waveforms")
def sinr_waveforms(request: Waveforms):
    """生成带来源的离线复基带样本，供仿真检查。"""
    try:
        return render_waveforms(request)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422,str(exc)) from exc
