"""道路工程、厂商文件与实验室配置的目录。目录登记不授予仪器启动资格。"""
from datetime import datetime, timezone
import json
import lzma
import zlib
from zipfile import BadZipFile, ZipFile
from collections import defaultdict
from uuid import UUID

from typing import Annotated, Literal
from types import SimpleNamespace
from sqlalchemy.exc import IntegrityError
from app.models.device_project_origin import DeviceProjectOrigin
from pydantic import Field
from app.services.road_test.road_project import RoadProjectReference

from app.models.chamber import ChamberConfiguration
from app.models.topology import Topology
from app.services.road_test.scenario_reference import scenario_digest


def configuration_key(lab_id, mode, entry):
    ident = entry.get("topology_id" if mode == "conducted" else "chamber_id")
    paths = entry.get("port_mapping" if mode == "conducted" else "probe_mapping")
    if isinstance(paths, list):
        paths = sorted(paths, key=scenario_digest)
    return scenario_digest([str(lab_id), mode, ident, entry.get("topology_sha256"), paths,
                            entry.get("asset_id"), entry.get("sha256")])


def returned_devices(db,errors):
    """列出具备可追溯构建回执的设备登记，仅作为候选，启动时再次核对。"""
    from app.models.lab_profile import LabProfile
    labs = {str(lab.id): lab for lab in db.query(LabProfile).filter_by(is_active=True)}
    for row in db.query(DeviceProjectOrigin):
        record = row.record or {}
        if not isinstance(record,dict) or not isinstance(record.get("lab_id"),str):
            errors.append(f"设备配置 {row.configuration_key[:12]} 的来源记录损坏，请核对构建回执。")
            continue
        lab = labs.get(record.get("lab_id"))
        mode = record.get("mode")
        entry = record.get("entry")
        if not lab or "result" not in record:
            continue
        try:
            from app.services.road_test.propsim_return import BuildResult
            result = BuildResult.model_validate(record["result"])
            if result.asset_sha256 != record.get("asset_sha256"):
                raise ValueError("设备文件与回执不一致")
            if (not isinstance(entry,dict) or mode not in ("conducted","ota")
                    or str(UUID(entry["asset_id"])) != record.get("asset_id") or entry["sha256"] != record.get("asset_sha256")
                    or entry.get("source_sha256") != record.get("source_sha256") or entry.get("road_project_version") != record.get("version")
                    or configuration_key(lab.id,mode,entry)!=row.configuration_key):
                raise ValueError("构建配置不一致")
        except (KeyError,TypeError,ValueError,AttributeError):
            errors.append(f"设备配置 {row.configuration_key[:12]} 缺少一致的工程和接线记录，请核对构建回执。")
            continue
        yield lab, mode, entry


def catalog(db, registrations, channels, scenes, errors):
    files = {row["id"]: row for row in channels if row["kind"] == "smu" and row.get("sha256")}
    versions = defaultdict(list)
    for scene in scenes:
        if scene.get("source_kind") != "standard_cdl_conducted":
            versions[(scene["mode"], scene["version"])].append(scene)
    origins = {r.configuration_key:r.record for r in db.query(DeviceProjectOrigin)}
    checked_packages = {}
    configs = {}
    names = {}
    for lab, mode, entry in registrations:
        asset = files.get(entry.get("asset_id"))
        if not asset or entry.get("kind") not in (None, "smu") or asset["sha256"] != entry.get("sha256"):
            continue
        if entry.get("direction") != "downlink":
            continue
        key = configuration_key(lab.id, mode, entry)
        config_id = entry.get("topology_id" if mode == "conducted" else "chamber_id")
        if config_id is not None and not isinstance(config_id, str):
            errors.append(f"实验室 {lab.name} 的设备接线编号无效，请检查登记。")
            continue
        if (mode, config_id) not in names:
            try:
                ident = UUID(str(config_id))
            except ValueError:
                config = None
            else:
                config = db.get(Topology if mode == "conducted" else ChamberConfiguration, ident)
            names[(mode, config_id)] = config.name if config else None
        original = entry.get("road_project_version")
        saved = origins.get(key,{})
        if not isinstance(saved, dict):
            errors.append(f"实验室 {lab.name} 的设备文件 {asset['name']} 来源记录无效。")
            saved = {}
        version = original or saved.get("version")
        if version is not None and not isinstance(version, str):
            errors.append(f"实验室 {lab.name} 的波形版本无法识别，请检查登记。")
            continue
        candidates = versions.get((mode, version), [])
        source = entry.get("source_sha256") if original else saved.get("source_sha256")
        if source:
            candidates = [s for s in candidates if s["source_sha256"] == source]
        scene = candidates[0] if len(candidates) == 1 else None
        expected = dict(configuration_key=key,lab_id=str(lab.id),asset_id=asset["id"],asset_sha256=asset["sha256"],
                        mode=mode,source_sha256=scene["source_sha256"] if scene else source,version=version,
                        package_sha256=scene.get("package_sha256") if scene else None)
        conflict = bool(saved and any(saved.get(k)!=v for k,v in expected.items()))
        if conflict:
            errors.append(f"设备文件 {asset['name']} 的历史构建记录与当前来源、资产或实验室配置不一致。")
        available = bool(scene and scene.get("available") is not False and not conflict)
        if available:
            package_key = (expected["source_sha256"], version, expected["package_sha256"], mode)
            if package_key not in checked_packages:
                try:
                    verified_waveform(SimpleNamespace(**expected))
                except (ValueError,OSError) as exc:
                    errors.append(f"波形版本 {version[:12]} 当前无法核对：{exc}")
                    checked_packages[package_key] = False
                else:
                    checked_packages[package_key] = True
            available = checked_packages[package_key]
        configs[(key, version)] = dict(configuration_key=key, lab_id=str(lab.id), lab_name=lab.name,
            mode=mode, configuration_id=config_id, configuration_name=names[(mode, config_id)],
            asset_id=asset["id"], asset_name=asset["name"], asset_sha256=asset["sha256"],
            instrument_connection_id=asset.get("instrument_connection_id"),
            band=asset.get("band") if mode == "conducted" else None,
            center_mhz=((scene["carrier_hz"] / 1e6 if available else None) if saved.get("result") else asset.get("center_mhz")), bandwidth_mhz=asset.get("bandwidth_mhz"),
            source_sha256=scene["source_sha256"] if scene else source, version=version,
            project_name=scene["name"] if scene else None,
            source_available=available,
            checked_at=saved.get("checked_at"),
            evidence=saved.get("evidence") if saved.get("version") == version else None)
    return sorted(configs.values(), key=lambda r: (r["asset_name"], r["lab_name"], r["configuration_key"], r["version"] or ""))


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class DeviceBuildRecord(RoadProjectReference):
    """用于建立来源关系的既有构建记录；不改变模拟或真机启动条件。"""
    package_sha256: Digest
    asset_sha256: Digest
    asset_id: UUID
    lab_id: UUID
    configuration_key: Digest
    mode: Literal["ota", "conducted"]
    evidence: Annotated[str, Field(min_length=1, max_length=1000)]


def verified_waveform(record):
    from app.api import mpdb_projects as api

    folder = api._scene_library() / record.source_sha256 / record.version
    scene = json.loads((folder / "scene.json").read_text())
    if (not isinstance(scene, dict) or scene.get("source_sha256") != record.source_sha256
            or scene.get("version") != record.version or scene.get("mode") != record.mode
            or scene.get("direction") != "downlink" or scene.get("source_kind") == "standard_cdl_conducted"
            or scene.get("package_sha256") != record.package_sha256):
        raise ValueError("构建记录与已保存的下行工程、波形版本或模式不一致。")
    package = folder / "project.zip"
    names = ["manifest.json"] if record.mode == "conducted" else ["baseline/manifest.json","dynamic/manifest.json"]
    actual_digest = api._file_digest(package)
    if actual_digest != record.package_sha256:
        raise ValueError("保存的波形包已发生变化。")
    try:
        with ZipFile(package) as archive:
            manifests = [archive.read(name) for name in names]
        manifest = json.loads(manifests[-1])
        original = manifest["source"]["mpdb"] if record.mode == "conducted" else manifest["source_sha256"]
        if (api.waveform_version(manifests, scene, actual_digest) != record.version
                or original != record.source_sha256 or manifest["mode"] != record.mode
                or manifest["direction"] != "downlink" or manifest["header"]["carrier_hz"] != scene.get("carrier_hz")):
            raise ValueError("当前波形包、播放时刻或原始来源与构建记录不一致。")
    except (KeyError, BadZipFile, TypeError, RuntimeError, EOFError, zlib.error, lzma.LZMAError) as exc:
        raise ValueError("工程包缺少完整的下行波形清单。") from exc
    return scene, manifest


def check_build_wiring(db, lab, mode, entry, manifest):
    from app.api import road_test_conducted as conducted
    from app.hal.propsim_f64 import RealPropsimF64Driver

    if mode == "conducted":
        request = conducted.LabWiringRequest(lab_profile_id=lab.id,topology_id=entry.get("topology_id"))
        _, _, topology, current = conducted._validated_wiring(request, db)
        mapped, error = conducted._mapping(entry.get("port_mapping", []), topology)
        if error or sorted(mapped,key=lambda row:(row["tx"],row["rx"])) != current or entry.get("topology_sha256") != conducted._wiring_digest(topology):
            raise ValueError("设备工程登记中的八路端口与当前传导接线不符。")
        tx = {row["tx"] for row in manifest["links"]}
        rx = {row["rx"] for row in manifest["links"]}
        if (len(tx),len(rx),len(manifest["links"])) != (4,2,8):
            raise ValueError("波形包与所选的四发两收接线不符。")
        return
    geom = manifest["geometry"]
    if (not lab.chamber_config_id or geom.get("lab_profile_id") != str(lab.id)
            or geom.get("chamber_id") != str(lab.chamber_config_id) or geom["chamber_id"] != entry.get("chamber_id")):
        raise ValueError("波形采用的实验室或暗室与所选设备配置不一致。")
    chamber = db.get(ChamberConfiguration, lab.chamber_config_id)
    if chamber is None:
        raise ValueError("实验室绑定的暗室配置不存在。")
    from app.services.mpdb_chamber import chamber_geometry_with_probes
    field = "mpdb_ota_wiring_design" if geom.get("geometry_source")=="chamber_wiring_design" else "mpdb_ota_installation"
    installation = (lab.extra_metadata or {}).get(field)
    if not isinstance(installation,dict) or installation.get("lab_profile_id") != str(lab.id):
        raise ValueError("实验室缺少与波形对应的发射和探头安装登记。")
    current, probes = chamber_geometry_with_probes(db,manifest["header"]["carrier_hz"]/1e6,manifest["tx_ports"],installation)
    for key in ("tx_inputs","input_wiring","probe_azimuth_zenith_deg","probe_connections","fit_points_m","check_points_m"):
        if not geom.get(key) or current.get(key) != geom[key]:
            raise ValueError("当前实验室的发射接线、探头、极化或测试区与波形生成时不一致。")
    expected = {}
    for feed in geom["probe_connections"]:
        for pol in ("theta","phi"):
            f = feed["feeds"][pol]
            if not f.get("ce_port") or f["probe_uuid"] in expected:
                raise ValueError("波形中的探头编号重复或输出口缺失。")
            expected[f["probe_uuid"]] = (f["polarization"], int(RealPropsimF64Driver._ce_port_to_output_num(f["ce_port"])))

    rows = entry.get("probe_mapping") or []
    actual = {r["probe_id"]:(r["polarization"],r["output_port"],r["position"]) for r in rows}
    live = {str(p.id):(p.polarization,p.channel_port,p.position) for p in probes}
    # chamber_geometry 已按生成时的坐标规则核过波形。设备登记与实装直接比较原始坐标。
    live_feeds = {key: (pol, port) for key, (pol, port, _) in live.items()}
    if not expected or len(actual)!=len(rows) or actual != live or live_feeds != expected:
        raise ValueError("设备登记、已启用探头与波形的探头位置、极化或输出接线不一致。")


def associate(db, record):
    from app.api import road_test_conducted, road_test_ota
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    from app.services.smu_project_inventory import verify_channel_asset_smu_project_bytes

    if not record.evidence.strip():
        raise ValueError("请提供可追溯的 PROPSIM 构建记录编号。")
    scene, manifest = verified_waveform(record)
    asset = db.get(ChannelAsset, record.asset_id)
    if not asset or not asset.is_active or verify_channel_asset_smu_project_bytes(db, asset) != record.asset_sha256:
        raise ValueError("所选设备文件已停用或与构建时的文件内容不一致。")
    if asset.center_frequency_hz != scene.get("carrier_hz"):
        raise ValueError("设备工程与所选波形的中心频率不一致。")
    lab = db.query(LabProfile).filter_by(id=record.lab_id, is_active=True).with_for_update().one_or_none()
    if not lab:
        raise ValueError("所选实验室已停用或不存在。")
    entries = road_test_conducted._registrations(lab) if record.mode == "conducted" else road_test_ota.registrations(lab)
    matches = [e for e in entries if e.get("kind") in (None, "smu") and e.get("direction") == "downlink"
               and e.get("asset_id") == str(asset.id) and e.get("sha256") == record.asset_sha256
               and configuration_key(lab.id, record.mode, e) == record.configuration_key]
    if not matches or any(e.get("road_project_version") not in (None, record.version)
                          or e.get("source_sha256") not in (None,record.source_sha256) for e in matches):
        raise ValueError("当前实验室没有对应设备接线，或该配置已有不同的来源依据。")
    try:
        check_build_wiring(db, lab, record.mode, matches[0], manifest)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError("设备登记或波形缺少完整的端口、探头接线依据。") from exc
    payload = record.model_dump(mode="json")
    previous = db.get(DeviceProjectOrigin,record.configuration_key)
    if previous is None:
        snapshot = {**payload,"checked_at":datetime.now(timezone.utc).isoformat()}
        db.add(DeviceProjectOrigin(configuration_key=record.configuration_key,record=snapshot))
        try:
            db.commit()
            return payload
        except IntegrityError:
            db.rollback()
            previous = db.get(DeviceProjectOrigin,record.configuration_key)
    if previous and isinstance(previous.record,dict) and all(previous.record.get(k)==v for k,v in payload.items()):
        return payload
    raise ValueError("该设备配置已关联其他构建记录，请核对原记录。")
