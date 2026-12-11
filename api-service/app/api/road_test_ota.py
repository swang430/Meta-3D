"""OTA独立准备；模拟证据不授予真实暗室执行资格。"""
import hashlib
import json
import math
import re
from typing import Annotated
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile
from app.services.road_test.scenario_reference import matching_registrations, scenario_digest
from app.services.road_test.scene_edits import SceneEdits, apply_scene_edits
from app.services.road_test.run_settings import (
    RoadTestSettings, check_asset_frequency, check_downlink_band, freeze_settings,
    manifest_frequency, resolve_network,
)
from app.services.road_test.road_project import TestChannelReference, RoadProjectReference, manifest_clock, project_playback, registrations_for_project
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from app.api.road_test import _get_custom_scenario
from app.data.scenario_library import get_scenario_by_id
from app.db.database import get_db
from app.models.lab_profile import LabProfile
from app.models.chamber import ChamberConfiguration
from app.models.probe import Probe
from app.models.channel_asset import ChannelAsset
from app.services.road_test import standard_cdl, cdl_chamber
from app.schemas.road_test import TestExecution, TestMode
from app.services.instrument_hal_service import get_hal_service, is_mock_driver
from app.services.road_test.vrt_execution_service import vrt_execution_service

router = APIRouter(prefix='/road-test/ota', tags=['Virtual Road Test'])


class Selection(BaseModel):
    scene_edits: SceneEdits | None = None
    test_settings: RoadTestSettings | None = None
    model_config = ConfigDict(extra='forbid')
    scenario_id: str = Field(min_length=1)
    lab_profile_id: UUID | None = None
    chamber_id: UUID | None = None
    asset_id: UUID | None = None
    direction: str = 'downlink'
    channel_reference: TestChannelReference | None = None
    road_project: RoadProjectReference | None = None
    device_configuration_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    calibration_id: str | None = Field(default=None, pattern=r'^(?:[0-9a-f]{64}|system_route_calibration)$')
    standard_station_id: str | None = None
    target_field_v_m: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    dut_profile_id: UUID | None = None
    sim_profile_id: UUID | None = None


def registrations(lab):
    metadata = lab.extra_metadata if isinstance(lab.extra_metadata,dict) else {}
    entries = metadata.get('vrt_ota', [])
    return [x for x in entries if isinstance(x, dict)] if isinstance(entries, list) else []


@router.get('/options')
def options(db: Session = Depends(get_db)):
    labs = db.query(LabProfile).filter(LabProfile.is_active.is_(True)).all()
    assets = {}
    for lab in labs:
        for r in registrations(lab):
            try:
                key = str(UUID(r['asset_id']))
            except (KeyError, ValueError, TypeError):
                continue
            simulated = r.get("kind") == "ota_manifest"
            assets[key] = dict(id=key, name=r.get("name") or "OTA 工程", mock_only=simulated)
    for model in db.query(ChannelAsset).filter_by(is_active=True, source_type="standard_3gpp"):
        assets[str(model.id)] = dict(id=str(model.id), name="标准 CDL · " + model.name, mock_only=True)
    from app.services.road_test.asset_profiles import list_active_dut_and_sim_options

    asset_profiles = list_active_dut_and_sim_options(db)
    return dict(labs=[dict(id=str(x.id), name=x.name, chamber_id=str(x.chamber_config_id) if x.chamber_config_id else None) for x in labs],
                chambers=[dict(id=str(x.id), name=x.name) for x in db.query(ChamberConfiguration).all()],
                assets=list(assets.values()),
                **asset_profiles)


def project_plan(db, lab, ref, bandwidth):
    from app.services.road_test.propsim_build import BuildScope, read_plan

    archive, prefix, plan = read_plan(db, BuildScope(**ref.model_dump(), lab_id=lab.id, bandwidth_mhz=bandwidth))
    if plan["mode"] != "ota" or prefix != "dynamic/" or plan["configuration"]["id"] != str(lab.chamber_config_id):
        raise ValueError("工程与本实验室绑定的暗室不符。")
    return archive, plan


def manifest_asset(registration, playback_files, playback_clock):
    directory = Path(registration['manifest_dir'])
    if not directory.is_absolute():
        raise ValueError('OTA工程目录必须是服务端绝对路径。')
    raw = (directory/'manifest.json').read_bytes()
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        raise ValueError('OTA 工程清单顶层必须是对象，请恢复与登记摘要一致的清单。')
    if doc.get('mode') != 'ota' or doc.get('direction') != 'downlink':
        raise ValueError('资产必须是下行 OTA 工程，传导工程不能代用。')
    links = doc['links']
    if not isinstance(links, list) or not links:
        raise ValueError('OTA资产缺少波形文件。')
    seen = set()
    for row in links:
        name = row['file']
        if not isinstance(name, str) or Path(name).name != name or not name.lower().endswith('.asc') or name in seen:
            raise ValueError('OTA波形文件名无效或重复。')
        seen.add(name)
        if (directory/name).is_symlink():
            raise ValueError('OTA波形不能通过符号链接引用外部文件。')
        if hashlib.sha256((directory/name).read_bytes()).hexdigest() != row['sha256']:
            raise ValueError('OTA波形内容与文件摘要不一致。')
    digest = hashlib.sha256(raw).hexdigest()
    if digest != registration['sha256']:
        raise ValueError('OTA清单内容与登记摘要不一致。')
    if playback_clock is not None:
        playback_clock.update(manifest_clock(doc))
    if playback_files is not None:
        playback_files['directory'] = str(directory)
    return dict(carrier_mhz=manifest_frequency(doc), id=registration['asset_id'], name=registration['name'], sha256=digest, links=links,
                mock_only=True, kind='ota_manifest', mock_ref='mock-ota:'+digest)


_ROUTE_CAL_SOURCE_LABELS = {
    "confirmed_route": "逐路实测采用",
    "emquest_output_import": "EMQuest 历史导入",
    "legacy_certificate": "既有路径损耗证书",
}


def _parse_ce_port_number(ce_port) -> int | None:
    if type(ce_port) is int and ce_port >= 1:
        return ce_port
    if not isinstance(ce_port, str):
        return None
    m = re.match(r"^(?:B|OUT|RF|PORT)?\s*0*([1-9]\d*)$", ce_port.strip(), re.IGNORECASE)
    return int(m.group(1)) if m else None


def _resolve_system_route_calibration(
    db,
    lab,
    chamber,
    frequency_mhz,
    *,
    expected_mapping: list[dict] | None = None,
    chamber_probes: list | None = None,
    bandwidth_mhz: float | None = None,
    quiet_zone_diameter_m: float | None = None,
):
    """只读检索当前实验室、当前暗室启用拓扑在系统校准中已采用的通路校准覆盖。

    必须按本次实际生效的 probe_mapping（探头编号、极化、物理输出端口）逐一核对，
    不能把拓扑内局部通路覆盖误判为本次测试全部探头已覆盖；
    且系统通路校准目前仅核对单个中心频点插入损耗，不含宽带带内覆盖与测试区静区验证，
    因此单频点全路覆盖只代表 center_frequency_covered=True，不得将宽带 OTA 校准判为通过。
    """
    if lab is None or not lab.is_active or chamber is None or lab.chamber_config_id != chamber.id:
        return None
    if type(frequency_mhz) not in (int, float) or not math.isfinite(frequency_mhz) or frequency_mhz <= 0:
        return None
    from app.models.switch_topology import SwitchTopology
    from app.services.mimo_ota.route_calibration_freeze import resolve_effective_route_compensation

    bw_valid = type(bandwidth_mhz) in (int, float) and math.isfinite(bandwidth_mhz) and bandwidth_mhz > 0
    band_min_mhz = float(frequency_mhz) - float(bandwidth_mhz) / 2.0 if bw_valid else None
    band_max_mhz = float(frequency_mhz) + float(bandwidth_mhz) / 2.0 if bw_valid else None
    qz_valid = (
        type(quiet_zone_diameter_m) in (int, float)
        and math.isfinite(quiet_zone_diameter_m)
        and quiet_zone_diameter_m > 0
    )

    def _pending_verifications() -> list[str]:
        items: list[str] = []
        if bw_valid and band_min_mhz is not None and band_max_mhz is not None:
            items.append(
                f"带宽覆盖 {band_min_mhz:g}–{band_max_mhz:g} MHz 待核对（当前系统校准仅核对了中心频点 {float(frequency_mhz):g} MHz）"
            )
        else:
            items.append("工作带宽范围待核对")
        if qz_valid:
            items.append(
                f"测试区直径 {float(quiet_zone_diameter_m):g} m 待核对（系统通路校准不含静区场均匀性验证）"
            )
        else:
            items.append("测试区直径待核对（系统通路校准不含静区场均匀性验证）")
        return items

    topo = (
        db.query(SwitchTopology)
        .filter(SwitchTopology.chamber_id == chamber.id, SwitchTopology.is_active.is_(True))
        .order_by(SwitchTopology.updated_at.desc())
        .first()
    )
    if topo is None:
        return None
    modes = topo.operating_modes if isinstance(topo.operating_modes, list) else []
    mode = next(
        (m.get("id") for m in modes if isinstance(m, dict) and m.get("id") and m.get("id") != "calibration"),
        "mimo_ota",
    )
    pending_verifications = _pending_verifications()
    try:
        frozen = resolve_effective_route_compensation(
            db, lab.id, mode, float(frequency_mhz), lock_sources=False
        )
    except ValueError as exc:
        return {
            "available": False,
            "center_frequency_covered": False,
            "bandwidth_verified": False,
            "quiet_zone_verified": False,
            "bandwidth_mhz": float(bandwidth_mhz) if bw_valid else None,
            "band_min_mhz": band_min_mhz,
            "band_max_mhz": band_max_mhz,
            "quiet_zone_diameter_m": float(quiet_zone_diameter_m) if qz_valid else None,
            "pending_verifications": pending_verifications,
            "topology_id": str(topo.id),
            "topology_name": topo.name,
            "operating_mode": mode,
            "frequency_mhz": float(frequency_mhz),
            "total_routes": len(expected_mapping or []),
            "covered_routes": 0,
            "missing_routes": len(expected_mapping or []),
            "sources": [],
            "warnings": [str(exc)],
            "provenance": "real",
        }
    entries = frozen.get("route_entries") or []
    warnings = list(frozen.get("warnings") or [])
    covered_index: dict[tuple[int, str, int], str] = {}
    for entry in entries:
        src = entry.get("source_kind")
        if src not in _ROUTE_CAL_SOURCE_LABELS or entry.get("value_db") is None:
            continue
        port_num = _parse_ce_port_number(entry.get("ce_port"))
        probe_num = entry.get("probe_id")
        pol = entry.get("polarization")
        if type(probe_num) is int and pol in ("V", "H") and port_num is not None:
            covered_index[(probe_num, pol, port_num)] = _ROUTE_CAL_SOURCE_LABELS[src]

    if not expected_mapping:
        return {
            "available": False,
            "center_frequency_covered": False,
            "bandwidth_verified": False,
            "quiet_zone_verified": False,
            "bandwidth_mhz": float(bandwidth_mhz) if bw_valid else None,
            "band_min_mhz": band_min_mhz,
            "band_max_mhz": band_max_mhz,
            "quiet_zone_diameter_m": float(quiet_zone_diameter_m) if qz_valid else None,
            "pending_verifications": pending_verifications,
            "topology_id": str(topo.id),
            "topology_name": topo.name,
            "operating_mode": mode,
            "frequency_mhz": float(frequency_mhz),
            "total_routes": 0,
            "covered_routes": 0,
            "missing_routes": 0,
            "sources": sorted(set(covered_index.values())),
            "warnings": warnings,
            "provenance": "real",
        }

    probes_list = chamber_probes if chamber_probes is not None else (
        db.query(Probe).filter(Probe.chamber_config_id == chamber.id, Probe.is_active.is_(True)).all()
    )
    probe_numbers = {str(p.id): p.probe_number for p in probes_list}
    matched_sources: set[str] = set()
    covered = 0
    for row in expected_mapping:
        probe_num = probe_numbers.get(str(row.get("probe_id")))
        pol = row.get("polarization")
        out_port = row.get("output_port")
        key = (probe_num, pol, out_port) if (type(probe_num) is int and pol in ("V", "H") and type(out_port) is int) else None
        if key is not None and key in covered_index:
            covered += 1
            matched_sources.add(covered_index[key])
    total = len(expected_mapping)
    missing = total - covered
    center_covered = total > 0 and missing == 0
    bandwidth_verified = False
    quiet_zone_verified = False
    return {
        "available": bool(center_covered and bandwidth_verified and quiet_zone_verified),
        "center_frequency_covered": center_covered,
        "bandwidth_verified": bandwidth_verified,
        "quiet_zone_verified": quiet_zone_verified,
        "bandwidth_mhz": float(bandwidth_mhz) if bw_valid else None,
        "band_min_mhz": band_min_mhz,
        "band_max_mhz": band_max_mhz,
        "quiet_zone_diameter_m": float(quiet_zone_diameter_m) if qz_valid else None,
        "pending_verifications": pending_verifications,
        "topology_id": str(topo.id),
        "topology_name": topo.name,
        "operating_mode": mode,
        "frequency_mhz": float(frequency_mhz),
        "total_routes": total,
        "covered_routes": covered,
        "missing_routes": missing,
        "sources": sorted(matched_sources),
        "warnings": warnings,
        "provenance": "real",
    }


def _is_other_lab_or_chamber_calibration(db, lab, chamber, calibration_id: str) -> bool:
    for other in db.query(LabProfile).filter(LabProfile.is_active.is_(True)).all():
        for entry in registrations(other):
            if entry.get("kind") not in ("cdl_mock_calibration", "ota_manifest"):
                continue
            if lab is not None and other.id == lab.id and chamber is not None and entry.get("chamber_id") == str(chamber.id):
                continue
            try:
                key = cdl_chamber.mapping_key(entry.get("probe_mapping"))
                if key and scenario_digest([key, entry.get("calibration")]) == calibration_id:
                    return True
            except (ValueError, TypeError):
                continue
    return False


def resolve(db, selection, *, playback_files=None, generation_id=None, preview=False):
    from app.services.road_test.prepared_device import device_for_test, select_registered_device
    lab = db.get(LabProfile, selection.lab_profile_id) if selection.lab_profile_id else None
    reasons = []
    wp_issues: list[str] = []
    asset_issues: list[str] = []
    probe_issues: list[str] = []
    cal_issues: list[str] = []
    sys_cal_resolved = False
    sys_cal = None

    def add_reason(message: str, *buckets: list[str]) -> None:
        reasons.append(message)
        for bucket in buckets:
            bucket.append(message)

    device_carrier_hz = None
    try:
        selection = select_registered_device(db, selection, lab, "ota")
    except (TypeError, KeyError, ValueError) as exc:
        add_reason(f"设备工程配置无法核对：{exc}", asset_issues)
    ids = selection.model_dump(mode='json')
    freeze_settings(ids, selection.test_settings)
    for key in ("device_configuration_key", "calibration_id", "road_project", "target_field_v_m", "standard_station_id", "channel_reference", "dut_profile_id", "sim_profile_id"):
        if ids[key] is None:
            ids.pop(key)
    scenario = get_scenario_by_id(selection.scenario_id) or _get_custom_scenario(db, selection.scenario_id)
    if not scenario:
        raise HTTPException(404, '所选场景不存在。')
    scenario = apply_scene_edits(scenario, selection.scene_edits, ids)
    snapshot = scenario.model_dump(mode='json', exclude={'created_at','updated_at'})
    digest = scenario_digest(snapshot)
    pending = []
    network, frequency = resolve_network(selection, scenario, wp_issues)
    reasons.extend(wp_issues)
    chamber = db.get(ChamberConfiguration, selection.chamber_id) if selection.chamber_id else None
    if not lab or not lab.is_active:
        add_reason('请选择已启用的实验室。')
    if not selection.asset_id:
        add_reason("请选择本次测试信道。", asset_issues)
    if not chamber:
        add_reason('请选择本次 OTA 使用的暗室。', probe_issues)
    elif lab and lab.chamber_config_id != chamber.id:
        add_reason('所选暗室与实验室实际绑定不一致。', probe_issues)
    if selection.direction != 'downlink':
        add_reason('当前仅支持下行 OTA 模拟执行；其他方向需要独立资产与验证。', asset_issues)
    selected = db.get(ChannelAsset, selection.asset_id) if selection.asset_id else None
    if selection.channel_reference and selection.channel_reference.kind == "asc_manifest":
        raise HTTPException(409, "传导工程不能用于 OTA 暗室测试，请选择与暗室匹配的 OTA 工程。")
    manifest_selected = selection.channel_reference and selection.channel_reference.kind == "ota_manifest"
    if manifest_selected:
        selected = None
    elif selection.channel_reference:
        try:
            selection.channel_reference.verify(selected)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    standard = selected is not None and selected.source_type == "standard_3gpp"
    if standard and not selected.is_active:
        add_reason("所选标准模型已停用。", asset_issues)
    candidates = []
    if lab and lab.is_active and not standard:
        candidates = [r for r in registrations(lab) if all(r.get(k) == ids[k]
                      for k in ("asset_id", "scenario_id", "chamber_id", "direction"))]
    if selected is not None and selected.source_type == "vendor_file":
        candidates = [r for r in candidates if r.get("kind") != "ota_manifest"]
    if standard and selection.road_project:
        add_reason("RT 场景测试必须使用对应版本的 OTA 工程；标准 CDL 请从普通场景选择。", asset_issues)
    from_project = bool(manifest_selected and selection.road_project and not candidates and lab and chamber
                        and lab.is_active and lab.chamber_config_id == chamber.id)
    if manifest_selected:
        try:
            candidates = selection.channel_reference.manifest_entries(candidates, "ota_manifest")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not candidates and lab and selection.chamber_id and not from_project:
            add_reason("所选模拟清单与该实验室的文件摘要或场景登记不匹配，请更换清单或核对登记。", asset_issues)
    try:
        if selection.device_configuration_key:
            pin, ref, device_carrier_hz = device_for_test(db, selection, lab, "ota", snapshot)
            if ref:
                selection = selection.model_copy(update={"road_project":ref})
                ids["road_project"] = ref.model_dump(mode="json")
            candidates = [pin]
        candidates = registrations_for_project(selection.road_project, "ota", candidates)
    except (OSError, KeyError, ValueError, BadZipFile) as exc:
        candidates = []
        add_reason(f"道路工程清单无法核对：{exc}", asset_issues)
    matches = matching_registrations(candidates, snapshot, digest)
    asset, mapping, calibration = None, [], None
    playback = {}
    chamber_snapshot = None
    if chamber:
        chamber_snapshot = dict(id=str(chamber.id), name=chamber.name, quiet_zone_diameter_m=chamber.quiet_zone_diameter_m,
                                freq_min_mhz=chamber.freq_min_mhz, freq_max_mhz=chamber.freq_max_mhz)
    if not (lab and lab.is_active and chamber and lab.chamber_config_id == chamber.id and selection.asset_id):
        pending.append("探头接线登记和校准待核对：请先选择实验室、绑定的暗室和本次测试信道。")
    elif standard:
        model = (selected.payload or {}).get("cdl_model_name")
        asset = dict(id=str(selected.id), name=selected.name, model=model, kind="standard_cdl",
                     mock_only=True, links=[], sha256=None)
        try:
            asset.update(standard_cdl.model_settings(selected, scenario, selection.standard_station_id))
        except ValueError as exc:
            add_reason(str(exc), asset_issues)
        if selected.center_frequency_hz is not None:
            freq_errs: list[str] = []
            frequency = check_asset_frequency(frequency, selected.center_frequency_hz / 1e6, freq_errs)
            for err in freq_errs:
                add_reason(err, wp_issues)
        if selected.bandwidth_mhz is not None and selected.bandwidth_mhz != network.bandwidth_mhz:
            add_reason("本次带宽与标准 CDL 资产登记不符。", wp_issues)
        if not model or scenario.route.duration_s <= 0:
            add_reason("标准模型名称和路线时长必须有效。", asset_issues)
        probes = cdl_chamber.chamber_probes(db, chamber)
        mapping, errors = cdl_chamber.wiring(chamber, probes)
        for err in errors:
            add_reason(err, probe_issues)
        bw, diameter = network.bandwidth_mhz, chamber.quiet_zone_diameter_m
        if not cdl_chamber.positive(frequency):
            pending.append("请在本次网络设置中填写中心频率，再核对模拟校准。")
        if not cdl_chamber.positive(diameter):
            pending.append("请在暗室配置中填写测试区直径。")
        if not cdl_chamber.positive(bw):
            pending.append("请填写本次带宽。")
        if not all(map(cdl_chamber.positive, [chamber.freq_min_mhz, chamber.freq_max_mhz])) or chamber.freq_min_mhz >= chamber.freq_max_mhz:
            add_reason("请在暗室配置中核对支持的频率范围。", wp_issues)
        elif cdl_chamber.positive(frequency) and cdl_chamber.positive(bw):
            gaps = cdl_chamber.band_gaps(chamber.freq_min_mhz, chamber.freq_max_mhz, frequency, bw)
            if gaps:
                add_reason("暗室工作频段未覆盖 " + "、".join(gaps) + "。", wp_issues)
        choice, options, issue = cdl_chamber.choose_calibration(
            registrations(lab), chamber, selection.direction, mapping, frequency, bw, selection.calibration_id)
        sys_cal = _resolve_system_route_calibration(
            db,
            lab,
            chamber,
            frequency,
            expected_mapping=mapping if not errors else None,
            chamber_probes=probes,
            bandwidth_mhz=bw,
            quiet_zone_diameter_m=diameter,
        )
        sys_cal_resolved = True
        if preview:
            cal_opts = [{k:o[k] for k in ("id","name","reasons")} for o in options]
            if sys_cal and sys_cal["center_frequency_covered"]:
                cal_opts.insert(0, {
                    "id": "system_route_calibration",
                    "name": f"系统校准（{sys_cal['topology_name']} · 中心频点 {sys_cal['covered_routes']}/{sys_cal['total_routes']} 路已覆盖）",
                    "reasons": [] if sys_cal["available"] else list(sys_cal.get("pending_verifications") or []),
                })
            ids["calibration_options"] = cal_opts
            ids["chamber_probes"] = [cdl_chamber.editable_probe(p) for p in probes]
            if not errors:
                ids["wiring_sha256"] = cdl_chamber.mapping_key(mapping)
        if not errors and not pending:
            use_system_cal = (
                sys_cal is not None
                and sys_cal["available"]
                and (
                    selection.calibration_id == "system_route_calibration"
                    or (selection.calibration_id is None and issue is not None)
                )
            )
            if use_system_cal:
                ids["calibration_id"] = "system_route_calibration"
                calibration = {
                    "source": "system_route_calibration",
                    "topology_id": sys_cal["topology_id"],
                    "topology_name": sys_cal["topology_name"],
                    "operating_mode": sys_cal["operating_mode"],
                    "frequency_mhz": sys_cal["frequency_mhz"],
                    "covered_routes": sys_cal["covered_routes"],
                    "total_routes": sys_cal["total_routes"],
                    "sources": sys_cal["sources"],
                    "mock_only": False,
                }
            elif issue:
                if selection.calibration_id == "system_route_calibration":
                    if sys_cal and sys_cal["center_frequency_covered"] and not sys_cal["available"]:
                        issue = "；".join(sys_cal.get("pending_verifications") or [
                            "中心频点已全路覆盖，但带宽范围与测试区直径尚待核对。"
                        ])
                    else:
                        issue = "当前实验室暗室启用拓扑在系统校准中尚无完整覆盖该频率的通路校准，请先在「系统校准」补齐。"
                elif selection.calibration_id is None and sys_cal and sys_cal["center_frequency_covered"] and not sys_cal["available"]:
                    for item in sys_cal.get("pending_verifications") or []:
                        if item not in pending:
                            pending.append(item)
                    issue = None
                elif selection.calibration_id and _is_other_lab_or_chamber_calibration(db, lab, chamber, selection.calibration_id):
                    issue = "所选校准记录属于其他实验室或非当前暗室，不能跨实验室放行，请选择本实验室当前暗室的校准。"
                if issue:
                    add_reason(issue, cal_issues)
            else:
                ids["calibration_id"] = choice["id"]
                calibration = choice["calibration"]
    elif from_project:
        try:
            archive, plan = project_plan(db, lab, selection.road_project, network.bandwidth_mhz)
            scene = json.loads((archive.parent / "scene.json").read_text())
            if str(selection.asset_id) != scene["project_id"] or selection.channel_reference.sha256 != plan["manifest_sha256"]:
                raise ValueError("所选工程编号或波形摘要已改变。")
            mapping = plan["probe_mapping"]
            links = [{k: row[k] for k in ("file", "sha256", "tx", "probe", "polarization")} for row in plan["routes"]]
            asset = dict(id=scene["project_id"], name=scene["name"], sha256=plan["manifest_sha256"],
                         links=links, mock_only=True, kind="ota_manifest", mock_ref="mock-ota:"+plan["manifest_sha256"])
            if playback_files is not None:
                playback_files["directory"] = archive / "dynamic"
            matches = [asset]
            errors = []
            frequency = check_asset_frequency(frequency, plan["carrier_hz"]/1e6, errors)
            for err in errors:
                add_reason(err, wp_issues)
            if frequency and cdl_chamber.positive(chamber.freq_min_mhz) and cdl_chamber.positive(chamber.freq_max_mhz):
                gaps = cdl_chamber.band_gaps(chamber.freq_min_mhz, chamber.freq_max_mhz, frequency, network.bandwidth_mhz)
                if gaps:
                    add_reason("暗室工作频段未覆盖 " + "、".join(gaps), wp_issues)
            else:
                add_reason("暗室频段或本次中心频率尚未确认。", wp_issues)
            choice, options, issue = cdl_chamber.choose_calibration(
                registrations(lab), chamber, selection.direction, mapping, frequency, network.bandwidth_mhz, selection.calibration_id)
            if preview:
                ids["calibration_options"] = [{k:o[k] for k in ("id","name","reasons")} for o in options]
                ids["wiring_sha256"] = cdl_chamber.mapping_key(mapping)
            if issue:
                add_reason(issue, cal_issues)
            else:
                ids["calibration_id"] = choice["id"]
                calibration = choice["calibration"]
        except (KeyError, ValueError, TypeError, OSError, BadZipFile) as exc:
            add_reason(f"当前暗室的空口模拟工程无法核对：{exc}", asset_issues)
    elif len(matches) != 1:
        if candidates and not matches:
            add_reason('场景版本或内容已变化，请重新核对 OTA 登记。', asset_issues)
        else:
            add_reason('实验室缺少唯一匹配场景、暗室、方向和 OTA 资产的登记。', asset_issues)
    else:
        reg = matches[0]

        if reg.get('kind') != 'ota_manifest':
            from app.services.channel_asset_service import _has_verified_smu_project_truth
            if (selected and selected.is_active and selected.source_type == "vendor_file"
                    and (selected.associated_file_path or "").lower().endswith(".smu")
                    and _has_verified_smu_project_truth(selected.payload, selected.associated_file_path, selected.center_frequency_hz)
                    and selected.payload["smu_project_truth"]["sha256"] == reg.get("sha256")):
                asset = dict(id=str(selected.id), name=selected.name, instrument_path=selected.associated_file_path,
                             sha256=reg["sha256"], mock_only=False, kind="vendor_file", links=[])
                carrier = device_carrier_hz if device_carrier_hz is not None else selected.center_frequency_hz
                freq_errs = []
                frequency = check_asset_frequency(frequency, carrier / 1e6, freq_errs)
                for err in freq_errs:
                    add_reason(err, wp_issues)
            else:
                add_reason("OTA 设备工程尚未取得与登记一致的 .smu 文件摘要。", asset_issues)
            add_reason('真实 OTA 执行仍待暗室场、功率和安全停机现场验收。', asset_issues)
        else:
            try:
                asset = manifest_asset(reg, playback_files, None if selection.road_project else playback)
                freq_errs = []
                frequency = check_asset_frequency(frequency, asset.pop("carrier_mhz"), freq_errs)
                for err in freq_errs:
                    add_reason(err, wp_issues)
            except (KeyError, ValueError, TypeError, OSError) as exc:
                add_reason(f'OTA资产校验失败：{exc}', asset_issues)
        rows = reg.get('probe_mapping')
        probes = db.query(Probe).filter(Probe.chamber_config_id==selection.chamber_id, Probe.is_active.is_(True)).all() if chamber else []
        expected = {str(p.id):p for p in probes}
        try:
            if not isinstance(rows,list) or not rows or len(rows)!=len(expected) or len({r['probe_id'] for r in rows})!=len(rows):
                raise ValueError('需完整映射本暗室全部已启用探头，不能重复或遗漏。')
            ports = set()
            for row in rows:
                if not isinstance(row,dict):
                    raise ValueError('探头映射行格式无效。')
                p = expected.get(row['probe_id'])
                if not p:
                    raise ValueError('映射中的探头不属于本次暗室或未启用。')
                position = row['position']
                if set(position)!={'azimuth','elevation','radius'} or any(type(v) not in (float,int) or not math.isfinite(v) for v in position.values()) or not (0<=position['azimuth']<=360 and -90<=position['elevation']<=90 and position['radius']>0) or position!=p.position:
                    raise ValueError('探头位置缺失、无效或与暗室登记不符。')
                if row['polarization'] not in ('H','V') or row['polarization']!=p.polarization:
                    raise ValueError('探头极化与暗室登记不一致。')
                port=row['output_port']
                if type(port) is not int or port<1 or port!=p.channel_port or port in ports or not chamber.ce_num_ota_ports or port>chamber.ce_num_ota_ports:
                    raise ValueError('探头输出端口映射不一致或端口冲突。')
                ports.add(port)
            mapping=rows
        except (KeyError,TypeError,ValueError) as exc:
            add_reason(f'OTA探头映射校验失败：{exc}', probe_issues)
        calibration=reg.get('calibration') if isinstance(reg.get('calibration'),dict) else None
        try:
            c=calibration
            if c is None:
                raise ValueError('本次场景和暗室接线尚无适用的 OTA 校准记录，请核对测试区、频率和带宽。')
            expiry=datetime.fromisoformat(c['valid_until'])
            # 频段名称只确定频率范围，不能证明本次中心频率。
            if type(frequency) not in (int, float) or not math.isfinite(frequency) or frequency <= 0:
                raise ValueError('场景缺少可核对的中心频率，校准适用性尚未确认。')
            if not cdl_chamber.positive(network.bandwidth_mhz):
                raise ValueError('本次带宽须大于零。')
            numeric=[c[k] for k in ('frequency_min_mhz','frequency_max_mhz','bandwidth_mhz','quiet_zone_diameter_m')]
            if any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in numeric):
                raise ValueError('校准范围数值无效。')
            if not chamber or not (c['frequency_min_mhz']<=frequency<=c['frequency_max_mhz'] and chamber.freq_min_mhz<=frequency<=chamber.freq_max_mhz) or c['bandwidth_mhz']<network.bandwidth_mhz or c['quiet_zone_diameter_m']<chamber.quiet_zone_diameter_m or expiry.tzinfo is None or expiry<=datetime.now(timezone.utc):
                raise ValueError('校准已过期或未覆盖频率、带宽及暗室测试区域。')
            cal_gaps = cdl_chamber.band_gaps(c['frequency_min_mhz'], c['frequency_max_mhz'], frequency, network.bandwidth_mhz)
            if cal_gaps:
                raise ValueError('校准频段未完整覆盖本次工作带宽：缺少 ' + '、'.join(cal_gaps) + '。')
            chamber_gaps = cdl_chamber.band_gaps(chamber.freq_min_mhz, chamber.freq_max_mhz, frequency, network.bandwidth_mhz)
            if chamber_gaps:
                raise ValueError('暗室工作频段未完整覆盖本次工作带宽：缺少 ' + '、'.join(chamber_gaps) + '。')
            if c.get('mock_only') is not True:
                raise ValueError('真实 OTA 校准需要现场独立验收，不能使用传导校准代替。')
        except (KeyError,TypeError,ValueError,AttributeError) as exc:
            add_reason(f'OTA校准不适用：{exc}', cal_issues)
    if not all(is_mock_driver(get_hal_service().drivers.get(k)) for k in ('baseStation','channelEmulator')):
        add_reason('当前 OTA 工程和校准仅限模拟，基站和信道仿真器必须同时使用模拟驱动。')
    from app.services.demo_lab_guard import is_demo_lab_profile
    if is_demo_lab_profile(lab):
        from app.models.instrument import InstrumentCategory
        has_real_binding = any(
            isinstance(b, dict) and b.get("driver_mode") == "real"
            for b in (lab.instrument_bindings or [])
        )
        has_real_category = (
            db.query(InstrumentCategory.id)
            .filter(
                InstrumentCategory.category_key.in_(("baseStation", "channelEmulator", "positioner")),
                InstrumentCategory.driver_mode == "real",
            )
            .first()
            is not None
        )
        if has_real_binding or has_real_category:
            add_reason("离线演示实验室仅允许在模拟驱动下运行，当前绑定或仪表品类包含 real 驱动模式，已停止准备以防误操作真实仪器。")
    if standard and asset and chamber:
        chamber_snapshot.update(num_probes=chamber.num_probes, num_polarizations=chamber.num_polarizations,
                                probe_distribution=chamber.probe_distribution, chamber_radius_m=chamber.chamber_radius_m)
        ports = {r["output_port"] for r in mapping}
        if generation_id and not reasons and not pending:
            try:
                links, playback, directory = standard_cdl.read_waveforms(
                    generation_id, asset["model"], frequency * 1e6, ports, asset["tx_count"])
                asset.update(links=links, generation_id=generation_id, sha256=scenario_digest(links))
                if playback_files is not None:
                    playback_files["directory"] = str(directory)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                add_reason(f"标准 CDL 波形无法核对：{exc}", asset_issues)
    if selection.road_project:
        try:
            playback = project_playback(selection.road_project, "ota", asset, matches)
        except (OSError, ValueError, TypeError, KeyError, BadZipFile) as exc:
            add_reason(f"空口道路工程无法核对：{exc}", asset_issues)
    if selection.test_settings and selection.test_settings.playback_seconds is not None:
        add_reason("空口模拟按整段工程播放，不能缩短播放窗口。")
    band_errs: list[str] = []
    check_downlink_band(network, frequency, band_errs)
    for err in band_errs:
        add_reason(err, wp_issues)
    from app.services.road_test.asset_profiles import resolve_dut_and_sim
    dut_snap, sim_snap, asset_profile_reasons = resolve_dut_and_sim(
        db, selection.dut_profile_id, selection.sim_profile_id
    )
    for err in asset_profile_reasons:
        add_reason(err)
    if dut_snap is not None:
        ids["dut_profile_snapshot"] = dut_snap
    if sim_snap is not None:
        ids["sim_profile_snapshot"] = sim_snap
    if frequency is not None:
        ids["operating_frequency_mhz"] = frequency
    system_route_cal = (
        sys_cal
        if sys_cal_resolved
        else _resolve_system_route_calibration(
            db,
            lab,
            chamber,
            frequency,
            expected_mapping=mapping or None,
            bandwidth_mhz=network.bandwidth_mhz,
            quiet_zone_diameter_m=chamber.quiet_zone_diameter_m if chamber else None,
        )
    )
    if system_route_cal is not None:
        ids["system_route_calibration"] = system_route_cal
    if playback:
        if "full_duration_s" in playback:
            playback.update(start_s=0, duration_s=playback["full_duration_s"])
        ids["playback"] = playback
    if pending:
        ids["pending_checks"] = pending
    net_type_label = getattr(network.type, "value", network.type)
    if cal_issues:
        cal_detail = "；".join(cal_issues)
    elif calibration and calibration.get("source") == "system_route_calibration":
        src_text = "、".join(calibration.get("sources") or []) or "系统校准"
        cal_detail = (
            f"复用系统校准（{calibration['topology_name']} · {calibration['frequency_mhz']:g} MHz · "
            f"{calibration['covered_routes']}/{calibration['total_routes']} 路 · {src_text}）"
        )
    elif calibration:
        cal_detail = (
            f"{calibration['frequency_min_mhz']}–{calibration['frequency_max_mhz']} MHz · "
            f"{'仅模拟校准' if calibration.get('mock_only') else '真实校准待现场验收'}"
        )
    else:
        cal_detail = "待核对本实验室当前暗室校准"
    if system_route_cal is not None and not (calibration and calibration.get("source") == "system_route_calibration"):
        if system_route_cal["available"]:
            src_text = "、".join(system_route_cal["sources"]) or "系统校准"
            cal_detail += f"；系统校准已覆盖 {system_route_cal['covered_routes']}/{system_route_cal['total_routes']} 路（{src_text}）"
        elif system_route_cal.get("center_frequency_covered"):
            src_text = "、".join(system_route_cal["sources"]) or "系统校准"
            pending_text = "；".join(system_route_cal.get("pending_verifications") or [])
            cal_detail += (
                f"；中心频点 {system_route_cal['frequency_mhz']:g} MHz 已覆盖 "
                f"{system_route_cal['covered_routes']}/{system_route_cal['total_routes']} 路（{src_text}）"
                + (f"，{pending_text}" if pending_text else "")
            )
        elif system_route_cal["total_routes"] > 0:
            cal_detail += f"；系统校准中心频点当前覆盖 {system_route_cal['covered_routes']}/{system_route_cal['total_routes']} 路"
    adaptation_checks = [
        dict(
            key="working_point",
            label="工作点与通带覆盖",
            status="blocked" if wp_issues else ("pending" if frequency is None else "passed"),
            detail="；".join(wp_issues) if wp_issues else (
                f"{net_type_label} {network.band} · {frequency:g} MHz · 带宽 {network.bandwidth_mhz:g} MHz"
                if frequency is not None else "待填写本次中心频率"
            ),
        ),
        dict(
            key="ota_asset",
            label="OTA 工程归属（拒传导与孪生代用）",
            status="blocked" if asset_issues else ("pending" if not asset else "passed"),
            detail="；".join(asset_issues) if asset_issues else (
                f"{asset['name']}（{'仅模拟' if asset.get('mock_only') else '设备工程，真机待现场验收'}）"
                if asset else "待选择与暗室匹配的 OTA 工程"
            ),
        ),
        dict(
            key="probe_mapping",
            label="暗室探头极化与端口映射",
            status="blocked" if probe_issues else ("pending" if not mapping else "passed"),
            detail="；".join(probe_issues) if probe_issues else (
                f"已核对 {len(mapping)} 路暗室探头映射" if mapping else "待选择暗室并核对探头映射"
            ),
        ),
        dict(
            key="calibration",
            label="本实验室本暗室校准（不可跨实验室放行）",
            status="blocked" if cal_issues else ("pending" if not calibration else "passed"),
            detail=cal_detail,
        ),
    ]
    return dict(**ids,scenario_version=scenario.version,scenario_sha256=digest,scenario_snapshot=snapshot,
                lab_name=lab.name if lab else None,chamber=chamber_snapshot,asset=asset,
                binding=dict(execution_mode='simulated',mock_only=True),probe_mapping=mapping,calibration=calibration,
                adaptation_checks=adaptation_checks,ready=not reasons and not pending,reasons=reasons)


class Preparation(Selection):
    adaptation_checks: list[dict] = Field(default_factory=list)
    system_route_calibration: dict | None = None
    calibration_options: list[dict] = Field(default_factory=list)
    chamber_probes: list[dict] = Field(default_factory=list)
    wiring_sha256: str | None = None
    pending_checks: list[str] = Field(default_factory=list)
    operating_frequency_mhz: float | None = None
    dut_profile_snapshot: dict | None = None
    sim_profile_snapshot: dict | None = None
    playback: dict | None = None
    scenario_version: str
    scenario_sha256: str
    scenario_snapshot: dict
    lab_name: str | None
    chamber: dict | None
    asset: dict | None
    binding: dict
    probe_mapping: list[dict]
    calibration: dict | None
    ready: bool
    reasons: list[str]


Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class ChamberCalibration(BaseModel):
    road_project: RoadProjectReference | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    lab_profile_id: UUID
    chamber_id: UUID
    wiring_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    name: str = Field(min_length=1, max_length=100)
    frequency_min_mhz: Positive
    frequency_max_mhz: Positive
    bandwidth_mhz: Positive
    quiet_zone_diameter_m: Positive
    valid_until: datetime


@router.post('/cdl-calibrations', status_code=201)
def register_calibration(request: ChamberCalibration, db: Session=Depends(get_db)) -> dict[str, str]:
    from app.services.road_test.conducted_maintenance import lock_lab
    lab = lock_lab(db, request.lab_profile_id)
    chamber = db.get(ChamberConfiguration, request.chamber_id)
    if not lab or not chamber or lab.chamber_config_id != chamber.id:
        raise HTTPException(409, "请重新选择实验室及其绑定的暗室。")
    if request.road_project:
        try:
            _, plan = project_plan(db, lab, request.road_project, request.bandwidth_mhz)
        except (KeyError, ValueError, TypeError, OSError, BadZipFile) as exc:
            raise HTTPException(409, f"工程的探头接线无法核对：{exc}") from exc
        mapping, errors = plan["probe_mapping"], []
    else:
        mapping, errors = cdl_chamber.wiring(chamber, cdl_chamber.chamber_probes(db, chamber))
    key = cdl_chamber.mapping_key(mapping)
    if errors or key != request.wiring_sha256:
        raise HTTPException(409, "暗室接线已变化，请重新核对。" + " ".join(errors))
    cal = request.model_dump(mode="json", exclude={"name","lab_profile_id","chamber_id","wiring_sha256","road_project"})
    cal["mock_only"] = True
    problems = cdl_chamber.coverage(cal, None, None, None)
    if problems:
        raise HTTPException(422, " ".join(problems))
    entries = (lab.extra_metadata or {}).get("vrt_ota", [])
    if not isinstance(entries, list):
        raise HTTPException(409, "实验室原有 OTA 登记无法读取，请核对后再保存。")
    ref = scenario_digest([key, cal])
    _, options, _ = cdl_chamber.choose_calibration(registrations(lab), chamber, "downlink",
                                                    mapping, None, None, ref)
    if not any(o["id"] == ref for o in options):
        entry = dict(kind="cdl_mock_calibration", name=request.name, direction="downlink", chamber_id=str(chamber.id),
                     calibration=cal, probe_mapping=mapping)
        lab.extra_metadata = {**(lab.extra_metadata or {}), "vrt_ota":[*entries, entry]}
        db.commit()
    return {"id":ref}


@router.post('/prepare',response_model=Preparation, response_model_exclude_unset=True)
def prepare(selection: Selection, db: Session=Depends(get_db)):
    return resolve(db,selection,preview=True)


@router.post('/executions',response_model=TestExecution,status_code=201)
async def create(selection: Selection,db: Session=Depends(get_db)):
    setup = resolve(db, selection)
    if setup["ready"] and (setup["asset"] or {}).get("kind") == "standard_cdl":
        try:
            generation_id = await standard_cdl.generate(db, setup)
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        db.expire_all()
        current = resolve(db, selection)
        if current != setup:
            raise HTTPException(409, "生成期间模型或测试条件已变化，请重新准备。")
        setup = resolve(db, selection, generation_id=generation_id)
        if not setup["ready"]:
            raise HTTPException(409, "；".join(setup["reasons"]))
    row=vrt_execution_service.create(db,mode=TestMode.OTA,scenario_id=selection.scenario_id,ota_setup=setup)
    return vrt_execution_service.to_test_execution(row)
