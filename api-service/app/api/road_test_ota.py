"""OTA独立准备；模拟证据不授予真实暗室执行资格。"""
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile
from app.services.road_test.scenario_reference import matching_registrations, scenario_digest
from app.services.road_test.run_settings import (
    ConductedTestSettings, check_asset_frequency, check_downlink_band, freeze_settings,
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
from app.services.road_test import standard_cdl
from app.schemas.road_test import TestExecution, TestMode
from app.services.instrument_hal_service import get_hal_service, is_mock_driver
from app.services.road_test.vrt_execution_service import vrt_execution_service

router = APIRouter(prefix='/road-test/ota', tags=['Virtual Road Test'])


class Selection(BaseModel):
    test_settings: ConductedTestSettings | None = None
    model_config = ConfigDict(extra='forbid')
    scenario_id: str = Field(min_length=1)
    lab_profile_id: UUID | None = None
    chamber_id: UUID | None = None
    asset_id: UUID | None = None
    direction: str = 'downlink'
    channel_reference: TestChannelReference | None = None
    road_project: RoadProjectReference | None = None
    standard_station_id: str | None = None
    target_field_v_m: float | None = Field(default=None, gt=0, allow_inf_nan=False)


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
    return dict(labs=[dict(id=str(x.id), name=x.name) for x in labs],
                chambers=[dict(id=str(x.id), name=x.name) for x in db.query(ChamberConfiguration).all()],
                assets=list(assets.values()))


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


def resolve(db, selection, *, playback_files=None, generation_id=None):
    ids = selection.model_dump(mode='json')
    freeze_settings(ids, selection.test_settings)
    for key in ("road_project", "target_field_v_m", "standard_station_id", "channel_reference"):
        if ids[key] is None:
            ids.pop(key)
    scenario = get_scenario_by_id(selection.scenario_id) or _get_custom_scenario(db, selection.scenario_id)
    if not scenario:
        raise HTTPException(404, '所选场景不存在。')
    snapshot = scenario.model_dump(mode='json', exclude={'created_at','updated_at'})
    digest = scenario_digest(snapshot)
    pending = []
    reasons = []
    network, frequency = resolve_network(selection, scenario, reasons)
    lab = db.get(LabProfile, selection.lab_profile_id) if selection.lab_profile_id else None
    chamber = db.get(ChamberConfiguration, selection.chamber_id) if selection.chamber_id else None
    if not lab or not lab.is_active:
        reasons.append('请选择已启用的实验室。')
    if not selection.asset_id:
        reasons.append("请选择本次测试信道。")
    if not chamber:
        reasons.append('请选择本次 OTA 使用的暗室。')
    elif lab and lab.chamber_config_id != chamber.id:
        reasons.append('所选暗室与实验室实际绑定不一致。')
    if selection.direction != 'downlink':
        reasons.append('当前仅支持下行 OTA 模拟执行；其他方向需要独立资产与验证。')
    selected = db.get(ChannelAsset, selection.asset_id) if selection.asset_id else None
    manifest_selected = selection.channel_reference and selection.channel_reference.kind in ("asc_manifest", "ota_manifest")
    if manifest_selected:
        selected = None
    elif selection.channel_reference:
        try:
            selection.channel_reference.verify(selected)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    standard = selected is not None and selected.source_type == "standard_3gpp"
    if standard and not selected.is_active:
        reasons.append("所选标准模型已停用。")
    candidates = [r for r in registrations(lab) if all(r.get(k)==ids[k] for k in ('scenario_id','chamber_id','direction'))
                  and (r.get('asset_id') == ids['asset_id'] if not standard else r.get("kind") == "ota_manifest")] if lab and lab.is_active else []
    if selected is not None and selected.source_type == "vendor_file":
        candidates = [r for r in candidates if r.get("kind") != "ota_manifest"]
    if standard and selection.road_project:
        reasons.append("RT 场景测试必须使用对应版本的 OTA 工程；标准 CDL 请从普通场景选择。")
    if manifest_selected:
        try:
            candidates = selection.channel_reference.manifest_entries(candidates, "ota_manifest")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not candidates and lab and selection.chamber_id:
            reasons.append("所选模拟清单与该实验室的文件摘要或场景登记不匹配，请更换清单或核对登记。")
    try:
        candidates = registrations_for_project(selection.road_project, "ota", candidates)
    except (OSError, KeyError, ValueError, BadZipFile) as exc:
        candidates = []
        reasons.append(f"道路工程清单无法核对：{exc}")
    matches = matching_registrations(candidates, snapshot, digest)
    if standard:
        # 只复用同一场景与暗室的模拟探头接线和校准范围；不继承其他工程的波形、摘要或时钟。
        scopes = {scenario_digest([r.get("probe_mapping"), r.get("calibration")]): r for r in matches}
        matches = list(scopes.values())
    asset, mapping, calibration = None, [], None
    playback = {}
    chamber_snapshot = None
    if chamber:
        chamber_snapshot = dict(id=str(chamber.id), name=chamber.name, quiet_zone_diameter_m=chamber.quiet_zone_diameter_m,
                                freq_min_mhz=chamber.freq_min_mhz, freq_max_mhz=chamber.freq_max_mhz)
    if not (lab and lab.is_active and chamber and lab.chamber_config_id == chamber.id and selection.asset_id):
        pending.append("探头接线登记和校准待核对：请先选择实验室、绑定的暗室和本次测试信道。")
    elif len(matches) != 1:
        if candidates and not matches:
            reasons.append('场景版本或内容已变化，请重新核对 OTA 登记。')
        else:
            reasons.append('实验室缺少唯一匹配场景、暗室、方向和 OTA 资产的登记。')
    else:
        reg = matches[0]

        if standard:
            model = (selected.payload or {}).get("cdl_model_name")
            asset = dict(id=str(selected.id), name=selected.name, model=model, kind="standard_cdl",
                         mock_only=True, links=[], sha256=None)
            try:
                asset.update(standard_cdl.model_settings(selected, scenario, selection.standard_station_id))
            except ValueError as exc:
                reasons.append(str(exc))
            if selected.center_frequency_hz is not None:
                frequency = check_asset_frequency(frequency, selected.center_frequency_hz / 1e6, reasons)
            if selected.bandwidth_mhz is not None and selected.bandwidth_mhz != network.bandwidth_mhz:
                reasons.append("本次带宽与标准 CDL 资产登记不符。")
            if not model or scenario.route.duration_s <= 0:
                reasons.append("标准模型名称和路线时长必须有效。")
        elif reg.get('kind') != 'ota_manifest':
            from app.services.channel_asset_service import _has_verified_smu_project_truth
            if (selected and selected.is_active and selected.source_type == "vendor_file"
                    and (selected.associated_file_path or "").lower().endswith(".smu")
                    and _has_verified_smu_project_truth(selected.payload, selected.associated_file_path, selected.center_frequency_hz)
                    and selected.payload["smu_project_truth"]["sha256"] == reg.get("sha256")):
                asset = dict(id=str(selected.id), name=selected.name, instrument_path=selected.associated_file_path,
                             sha256=reg["sha256"], mock_only=False, kind="vendor_file", links=[])
                frequency = check_asset_frequency(frequency, selected.center_frequency_hz / 1e6, reasons)
            else:
                reasons.append("OTA 设备工程尚未取得与登记一致的 .smu 文件摘要。")
            reasons.append('真实 OTA 执行仍待暗室场、功率和安全停机现场验收。')
        else:
            try:
                asset = manifest_asset(reg, playback_files, None if selection.road_project else playback)
                frequency = check_asset_frequency(frequency, asset.pop("carrier_mhz"), reasons)
            except (KeyError, ValueError, TypeError, OSError) as exc:
                reasons.append(f'OTA资产校验失败：{exc}')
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
                if set(position)!={'azimuth','elevation','radius'} or any(type(v) not in (float,int) or not math.isfinite(v) for v in position.values()) or not (0<=position['azimuth']<360 and -90<=position['elevation']<=90 and position['radius']>0) or position!=p.position:
                    raise ValueError('探头位置缺失、无效或与暗室登记不符。')
                if row['polarization'] not in ('H','V') or row['polarization']!=p.polarization:
                    raise ValueError('探头极化与暗室登记不一致。')
                port=row['output_port']
                if type(port) is not int or port<1 or port!=p.channel_port or port in ports or not chamber.ce_num_ota_ports or port>chamber.ce_num_ota_ports:
                    raise ValueError('探头输出端口映射不一致或端口冲突。')
                ports.add(port)
            mapping=rows
        except (KeyError,TypeError,ValueError) as exc:
            reasons.append(f'OTA探头映射校验失败：{exc}')
        calibration=reg.get('calibration') if isinstance(reg.get('calibration'),dict) else None
        try:
            c=calibration
            expiry=datetime.fromisoformat(c['valid_until'])
            # 频段名称只确定频率范围，不能证明本次中心频率。
            if type(frequency) not in (int, float) or not math.isfinite(frequency) or frequency <= 0:
                raise ValueError('场景缺少可核对的中心频率，校准适用性尚未确认。')
            numeric=[c[k] for k in ('frequency_min_mhz','frequency_max_mhz','bandwidth_mhz','quiet_zone_diameter_m')]
            if any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in numeric):
                raise ValueError('校准范围数值无效。')
            if not chamber or not (c['frequency_min_mhz']<=frequency<=c['frequency_max_mhz'] and chamber.freq_min_mhz<=frequency<=chamber.freq_max_mhz) or c['bandwidth_mhz']<network.bandwidth_mhz or c['quiet_zone_diameter_m']<chamber.quiet_zone_diameter_m or expiry.tzinfo is None or expiry<=datetime.now(timezone.utc):
                raise ValueError('校准已过期或未覆盖频率、带宽及暗室测试区域。')
            if c.get('mock_only') is not True:
                raise ValueError('真实 OTA 校准需要现场独立验收，不能使用传导校准代替。')
        except (KeyError,TypeError,ValueError,AttributeError) as exc:
            reasons.append(f'OTA校准不适用：{exc}')
    if not all(is_mock_driver(get_hal_service().drivers.get(k)) for k in ('baseStation','channelEmulator')):
        reasons.append('当前 OTA 工程和校准仅限模拟，基站和信道仿真器必须同时使用模拟驱动。')
    if standard and asset and chamber:
        chamber_snapshot.update(num_probes=chamber.num_probes, num_polarizations=chamber.num_polarizations,
                                probe_distribution=chamber.probe_distribution, chamber_radius_m=chamber.chamber_radius_m)
        ports = {r["output_port"] for r in mapping}
        if ports != set(range(1, chamber.num_probes * chamber.num_polarizations + 1)):
            reasons.append("探头映射与标准 CDL 合成使用的暗室输出端口不一致。")
        if not reasons:
            try:
                standard_cdl.verify_ports(chamber, probes)
            except ValueError as exc:
                reasons.append(str(exc))
        if generation_id and not reasons:
            try:
                links, playback, directory = standard_cdl.read_waveforms(
                    generation_id, asset["model"], frequency * 1e6, ports, asset["tx_count"])
                asset.update(links=links, generation_id=generation_id, sha256=scenario_digest(links))
                if playback_files is not None:
                    playback_files["directory"] = str(directory)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                reasons.append(f"标准 CDL 波形无法核对：{exc}")
    if selection.road_project:
        try:
            playback = project_playback(selection.road_project, "ota", asset, matches)
        except (OSError, ValueError, TypeError, KeyError, BadZipFile) as exc:
            reasons.append(f"空口道路工程无法核对：{exc}")
    if selection.test_settings and selection.test_settings.playback_seconds is not None:
        reasons.append("空口模拟按整段工程播放，不能缩短播放窗口。")
    check_downlink_band(network, frequency, reasons)
    if frequency is not None:
        ids["operating_frequency_mhz"] = frequency
    if playback:
        playback.update(start_s=0, duration_s=playback["full_duration_s"])
        ids["playback"] = playback
    if pending:
        ids["pending_checks"] = pending
    return dict(**ids,scenario_version=scenario.version,scenario_sha256=digest,scenario_snapshot=snapshot,
                lab_name=lab.name if lab else None,chamber=chamber_snapshot,asset=asset,
                binding=dict(execution_mode='simulated',mock_only=True),probe_mapping=mapping,calibration=calibration,
                ready=not reasons and not pending,reasons=reasons)


class Preparation(Selection):
    pending_checks: list[str] = Field(default_factory=list)
    operating_frequency_mhz: float | None = None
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


@router.post('/prepare',response_model=Preparation, response_model_exclude_unset=True)
def prepare(selection: Selection, db: Session=Depends(get_db)):
    return resolve(db,selection)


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
