"""按操作员选择的设备文件与实验室接线，重新核对本次准备依据。"""

import json
from types import SimpleNamespace

from app.services.road_test.scenario_reference import (
    matching_registrations,
    scenario_digest,
)
from app.services.road_test.road_project import (
    RoadProjectReference,
    TestChannelReference,
)
from app.models.channel_asset import ChannelAsset
from app.models.device_project_origin import DeviceProjectOrigin
from app.services.road_test.device_projects import (
    configuration_key,
    verified_waveform,
    check_build_wiring,
)
from app.services.smu_project_inventory import verify_channel_asset_smu_project_bytes


def select_registered_device(db, selection, lab, mode):
    """普通入口与目录入口按相同的文件和实验室接线查已有构建证明。"""
    if not lab or not selection.asset_id:
        return selection
    ref = selection.channel_reference
    field = "topology_id" if mode == "conducted" else "chamber_id"
    config = getattr(selection, field)
    if not config or ref and ref.kind != "smu":
        return selection
    asset = db.get(ChannelAsset, selection.asset_id)
    if not asset or asset.source_type != "vendor_file":
        return selection
    from app.api import road_test_conducted, road_test_ota

    truth = (asset.payload or {}).get("smu_project_truth", {})
    digest = ref.sha256 if ref else truth.get("sha256")
    legacy = (
        road_test_conducted._registrations(lab)
        if mode == "conducted"
        else road_test_ota.registrations(lab)
    )
    entries = {}
    for item in legacy:
        if (
            item.get("kind") not in (None, "smu")
            or item.get("direction") != selection.direction
            or item.get("asset_id") != str(asset.id)
            or item.get(field) != str(config)
            or item.get("sha256") != digest
        ):
            continue
        key = configuration_key(lab.id, mode, item)
        entries.setdefault(key, set()).add(
            (item.get("source_sha256"), item.get("road_project_version"))
        )
    records = db.query(DeviceProjectOrigin).filter(
        DeviceProjectOrigin.record["lab_id"].as_string() == str(lab.id),
        DeviceProjectOrigin.record["mode"].as_string() == mode,
        DeviceProjectOrigin.record["asset_id"].as_string() == str(asset.id),
        DeviceProjectOrigin.record["asset_sha256"].as_string() == digest,
    )
    build_keys = set()
    for stored in records:
        row = stored.record
        entry = row.get("entry")
        if (
            stored.configuration_key in entries
            or isinstance(entry, dict)
            and entry.get(field) == str(config)
        ):
            if "result" in row and isinstance(entry, dict) and entry.get(field) == str(config):
                build_keys.add(stored.configuration_key)
            entries.setdefault(stored.configuration_key, set()).add(
                (row.get("source_sha256"), row.get("version"))
            )
    key = selection.device_configuration_key
    if key and build_keys and key not in build_keys:
        raise ValueError(
            "此文件在所选接线已有 PROPSIM 构建回执。请返回工程列表选择带构建回执的配置，以核对配套文件。"
        )
    if not key and len(build_keys) == 1:
        key = next(iter(build_keys))
    if not key:
        eligible = [
            k
            for k, sources in entries.items()
            if any(src or ver for src, ver in sources)
        ]
        if not eligible:
            known = db.query(DeviceProjectOrigin).filter(
                DeviceProjectOrigin.record["asset_sha256"].as_string() == digest
            )
            if any("result" in row.record for row in known):
                raise ValueError("该设备文件已有构建回执。请为当前接线选择已核实来源的登记，或在当前实验室补登记构建结果。")
            return selection
        if len(eligible) != 1:
            raise ValueError(
                "此设备文件在所选实验室有多个构建配置，请从工程列表选择对应接线。"
            )
        key = eligible[0]
    versions = {v for _, v in entries.get(key, ()) if v}
    sources = {src for src, _ in entries.get(key, ()) if src}
    if len(versions) > 1 or len(sources) > 1:
        raise ValueError("同一接线登记了冲突的来源或波形版本，请核对构建记录。")
    origin = selection.road_project
    if not origin and sources and versions:
        origin = RoadProjectReference(
            source_sha256=next(iter(sources)), version=next(iter(versions))
        )
    return selection.model_copy(
        update={
            "device_configuration_key": key,
            "channel_reference": ref or TestChannelReference(kind="smu", sha256=digest),
            "road_project": origin,
        }
    )


def device_for_test(db, selection, lab, mode, scenario):
    from app.api import road_test_conducted, road_test_ota
    from app.services.road_test.propsim_return import BuildResult, verify_dependencies
    from app.api.mpdb_projects import _scene_library

    reference = selection.channel_reference
    if (
        not lab
        or not lab.is_active
        or not reference
        or reference.kind != "smu"
        or selection.direction != "downlink"
    ):
        raise ValueError("请重新选择设备文件和启用的实验室配置。")
    asset = db.get(ChannelAsset, selection.asset_id)
    if (
        not asset
        or not asset.is_active
        or verify_channel_asset_smu_project_bytes(db, asset) != reference.sha256
    ):
        raise ValueError("当前设备文件与选定的扫描结果不同，请重新扫描并选择。")
    key = selection.device_configuration_key
    origin = db.get(DeviceProjectOrigin, key)
    saved = origin.record if origin else {}
    if not isinstance(saved, dict):
        raise ValueError("设备配置的构建记录损坏，请重新核对来源。")
    legacy = (
        road_test_conducted._registrations(lab)
        if mode == "conducted"
        else road_test_ota.registrations(lab)
    )
    config_field = "topology_id" if mode == "conducted" else "chamber_id"
    entries = [
        e
        for e in legacy
        if e.get("kind") in (None, "smu")
        and e.get("direction") == selection.direction
        and e.get("asset_id") == str(asset.id)
        and e.get("sha256") == reference.sha256
        and e.get(config_field) == str(getattr(selection, config_field))
        and configuration_key(lab.id, mode, e) == key
    ]
    digest = scenario_digest(scenario)
    registered = entries
    entries = matching_registrations(entries, scenario, digest)
    if not entries and mode == "conducted" and not saved and not selection.road_project:
        # 独立设备工程的端口证明可跨场景；场景专属测量与功率证据不随之复制。
        for r in registered:
            if r.get("device_ports_registered") is True and not r.get("road_project_version"):
                fields = ("topology_id", "asset_id", "direction", "sha256", "port_mapping", "topology_sha256")
                entry = {field:r[field] for field in fields}
                entries = [dict(**entry, scenario_sha256=digest, scenario_version=scenario["version"])]
                break
    if "result" in saved:
        result = BuildResult.model_validate(saved["result"])
        if not isinstance(saved.get("entry"), dict):
            raise ValueError("设备工程缺少构建时采用的接线。")
        # 新回执记录工程和接线的适用范围。旧登记中的场景专用校准或功率证据仅在原适用范围内使用。
        if not any(configuration_key(lab.id, mode, entry) == key for entry in entries):
            entries.append(
                {
                    **saved["entry"],
                    "scenario_sha256": digest,
                    "scenario_version": scenario["version"],
                }
            )
    config_field = "topology_id" if mode == "conducted" else "chamber_id"
    matching = [
        e
        for e in entries
        if e.get("direction") == "downlink"
        and e.get("asset_id") == str(asset.id)
        and e.get("sha256") == reference.sha256
        and e.get(config_field) == str(getattr(selection, config_field))
        and configuration_key(lab.id, mode, e) == key
    ]
    if not matching:
        raise ValueError("设备工程与所选实验室接线或暗室已不匹配，请返回选择当前配置。")
    if len(matching) != 1:
        raise ValueError("当前场景有多条适用范围相同的接线记录，请核对实验室登记。")
    ref = selection.road_project
    if not ref:
        source = saved.get("source_sha256") or matching[0].get("source_sha256")
        version = saved.get("version") or matching[0].get("road_project_version")
        if source:
            ref = RoadProjectReference(source_sha256=source, version=version)
        elif version:
            raise ValueError(
                "旧登记已有波形版本，但尚无唯一 MPDB 来源，请从对应工程选择或补登记。"
            )
    if saved:
        expected = dict(
            configuration_key=key,
            mode=mode,
            lab_id=str(lab.id),
            asset_id=str(asset.id),
            asset_sha256=reference.sha256,
        )
        if any(saved.get(k) != v for k, v in expected.items()):
            raise ValueError("设备文件与存档的构建结果冲突，请重新核对。")
    if ref:
        scene = json.loads(
            (
                _scene_library() / ref.source_sha256 / ref.version / "scene.json"
            ).read_text()
        )
        digest = saved.get("package_sha256") or scene["package_sha256"]
        _, manifest = verified_waveform(
            SimpleNamespace(
                source_sha256=ref.source_sha256,
                version=ref.version,
                mode=mode,
                package_sha256=digest,
            )
        )
        if saved and (
            saved.get("source_sha256") != ref.source_sha256
            or saved.get("version") != ref.version
        ):
            raise ValueError("构建结果来自其他 MPDB 或波形版本，请返回选择。")
        if any(
            (e.get("road_project_version") or saved.get("version")) != ref.version
            or e.get("source_sha256") not in (None, ref.source_sha256)
            for e in matching
        ):
            raise ValueError("原始登记与选择的波形版本不一致。")
        check_build_wiring(db, lab, mode, matching[0], manifest)
    verified_carrier = None
    if "result" not in saved:
        # 文件内容和配套文件可以复核，另一条接线的校准、功率和适用范围不能沿用。
        related = db.query(DeviceProjectOrigin).filter(
            DeviceProjectOrigin.record["asset_sha256"].as_string() == reference.sha256
        )
        receipts = [r.record for r in related if "result" in r.record]
        if receipts:
            if not ref:
                raise ValueError("该设备文件已有构建回执，请先核对本次测试采用的 MPDB 和波形版本。")
            applicable = [r for r in receipts if r.get("source_sha256") == ref.source_sha256
                          and r.get("version") == ref.version and r.get("mode") == mode]
            if not applicable:
                raise ValueError("此文件的构建回执对应其他波形或模式，请在当前配置补登记。")
            from app.services.road_test.propsim_build import BuildScope, read_plan
            plan = read_plan(db, BuildScope(**ref.model_dump(), lab_id=lab.id,
                topology_id=selection.topology_id if mode == "conducted" else None,
                bandwidth_mhz=asset.bandwidth_mhz))[2]
            manifests = set()
            for row in applicable:
                result = BuildResult.model_validate(row["result"])
                if result.asset_sha256 != reference.sha256:
                    raise ValueError("设备文件与历史构建回执不一致，请在当前配置补登记。")
                manifests.add(tuple(sorted((dep.file, dep.sha256) for dep in result.dependencies)))
            if len(manifests) != 1:
                raise ValueError("该文件的回执记录了不同的配套文件，请为当前接线补登记构建结果。")
            verify_dependencies(db, asset, result.dependencies, plan)
            verified_carrier = plan["carrier_hz"]
    if "result" in saved:
        from app.services.road_test.propsim_build import BuildScope, read_plan

        plan = read_plan(db, BuildScope.model_validate(saved["scope"]))[2]
        if (
            result.handoff_sha256 != plan["handoff_sha256"]
            or result.asset_sha256 != reference.sha256
        ):
            raise ValueError("实验室配置或文件与 PROPSIM 构建回执不一致。")
        verify_dependencies(db, asset, result.dependencies, plan)
        verified_carrier = plan["carrier_hz"]
    return (
        {
            **matching[0],
            **({"road_project_version": ref.version} if ref else {}),
        },
        ref,
        verified_carrier,
    )
