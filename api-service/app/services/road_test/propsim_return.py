"""将实际厂商构建结果与输入资料及只读设备文件逐项核对。"""

from datetime import datetime, timezone
import hashlib
import os
import re
from pathlib import Path, PureWindowsPath
import stat
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field

from app.models.channel_asset import ChannelAsset
from app.models.instrument import InstrumentConnection
from app.models.device_project_origin import DeviceProjectOrigin
from sqlalchemy.exc import IntegrityError
from app.services.road_test.device_projects import Digest, configuration_key
from app.services.smu_project_inventory import verify_channel_asset_smu_project_bytes
from app.services.road_test.propsim_build import BuildScope, read_plan


class Dependency(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str = Field(min_length=1, max_length=1024)
    sha256: Digest


class BuildResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["built"]
    handoff_sha256: Digest
    asset_sha256: Digest
    evidence: str = Field(min_length=1, max_length=1024)
    dependencies_complete: Literal[True]
    dependencies: list[Dependency] = Field(max_length=1024)


class BuildReturn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: BuildScope
    handoff_sha256: Digest
    asset_id: UUID
    result: BuildResult


def check_downlink_channels(project, routes, carrier_hz):
    """核对文件中明确声明的下行输入输出组合。设备通道索引不当作面板插口编号。"""

    def label(value):
        return " ".join(str(value).upper().split())

    expected = {(label(row["input"]), label(row["output"])) for row in routes}
    connected = set()
    included = set()
    devices = set()
    by_logical = set()
    declared_geometry = None
    numbered_sections = (
        "Channel Group",
        "Channel",
        "Link",
        "Device",
        "Input",
        "Output",
    )
    for section in project.sections():
        normalized = " ".join(section.split()).casefold()
        for kind in numbered_sections:
            if normalized.startswith(kind.casefold() + " "):
                suffix = section.removeprefix(kind + " ")
                if not re.fullmatch(r"0|[1-9][0-9]*", suffix):
                    raise ValueError("设备文件中的数字分组或端口编号不唯一，无法核对。")
                break
    if project.defaults():
        raise ValueError("设备文件使用不明确的默认字段，不能代替逐通道声明。")
    try:
        # 依据仓库厂商样本 New GCM Model 5.smu 的 Device、Link、ChannelGroup 和 Input/Output 引用。
        # 该样本的组 Direction 与设备方向相反，链路发端和收端才明确指向基站、移动台。
        for name in project.sections():
            if not name.startswith("Link ") or not name[5:].isdigit():
                continue
            link = project[name]
            tx = project["Device " + link["txdevice"]]
            rx = project["Device " + link["rxdevice"]]
            if (tx["type"].casefold(), rx["type"].casefold()) != (
                "base station",
                "mobile station",
            ):
                if link.get("type", "").casefold() == "downlink":
                    raise ValueError
                continue
            if link["type"].casefold() != "downlink":
                raise ValueError
            group = project["Channel Group " + link["channelgroup"]]
            from app.hal.smu_project import parse_smu_project_center_freqs_hz

            group_id = int(link["channelgroup"])
            if len(group["centerfrequency"].splitlines()) != 1:
                raise ValueError("下行组频率有多个值")
            group_text = f"[Channel Group {group_id}]\nCenterFrequency = {group['centerfrequency']}"
            if (
                parse_smu_project_center_freqs_hz(group_text).get(group_id)
                != carrier_hz
            ):
                raise ValueError("下行组频率与本次载频不一致")
            for tag in group["channels"].split(","):
                channel_id = int(tag.strip())
                channel = project[f"Channel {channel_id}"]
                indexes = (channel.getint("input"), channel.getint("output"))
                if (
                    None in indexes
                    or min(indexes) < 0
                    or not channel.get("cirsourcefile", "").strip()
                ):
                    raise ValueError
                ports = [
                    project[f"{kind} {n}"]
                    for kind, n in zip(("Input", "Output"), indexes)
                ]
                if any(
                    port.get("emulator", "0") != "0" or port.get("unit", "0") != "0"
                    for port in ports
                ):
                    raise ValueError
                pair = tuple(label(port["connector"]) for port in ports)
                if (
                    not all(pair)
                    or channel_id in included
                    or pair in connected
                    or indexes in by_logical
                ):
                    raise ValueError
                included.add(channel_id)
                by_logical.add(indexes)
                connected.add(pair)
            devices.add((link["txdevice"], link["rxdevice"]))
            if len(devices) != 1:
                raise ValueError("本次仅支持单一基站至终端")
            declared_geometry = (tx.getint("txantennas"), rx.getint("rxantennas"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"设备文件的下行分组、频率、端口或波形引用待核对。{exc}"
        ) from exc

    def dimensions(pairs):
        return len({a for a, _ in pairs}), len({b for _, b in pairs}), len(pairs)

    actual = dimensions(connected)
    desired = dimensions(expected)
    if not connected or actual != desired:
        raise ValueError(
            "设备文件下行明确包含 %d 个输入、%d 个输出、%d 条信道，本次构建需要 %d 个输入、%d 个输出、%d 条。"
            % (*actual, *desired)
            if connected
            else "设备文件没有可核对的下行通道分组，端口规模待核对。"
        )
    if declared_geometry != desired[:2] or dimensions(by_logical) != desired:
        raise ValueError("设备声明的天线规模、下行逻辑端口与物理插口不一一对应。")
    if connected != expected:
        raise ValueError(
            "设备文件下行物理插口与构建接线不一致，或两者使用了尚未核对的插口名称。请核对面板插口对照。"
        )


def verify_dependencies(db, asset, records, plan=None):
    connection = db.get(InstrumentConnection, asset.instrument_connection_id)
    scan = (
        (connection.connection_params or {}).get("smu_project_scan")
        if connection
        else None
    )
    if not isinstance(scan, dict):
        raise ValueError("目标仪器的只读工程目录尚未配置。")
    mount = Path(scan["local_mount_root"]).resolve(strict=True)
    relative_asset = PureWindowsPath(asset.associated_file_path).relative_to(
        PureWindowsPath(scan["instrument_root"])
    )
    if ".." in relative_asset.parts:
        raise ValueError("设备文件超出登记的只读工程目录。")
    directory = mount.joinpath(*relative_asset.parts[:-1])
    from app.services.smu_project_inventory import (
        _read_regular_file_bounded,
        _decode_project,
        DEFAULT_MAX_FILE_BYTES,
    )
    from configparser import ConfigParser, Error as ParseError

    raw = _read_regular_file_bounded(
        directory / relative_asset.name, max_file_bytes=DEFAULT_MAX_FILE_BYTES
    )
    if hashlib.sha256(raw).hexdigest() != asset.payload["smu_project_truth"]["sha256"]:
        raise ValueError("登记期间设备文件内容已改变，请重新扫描。")
    text = _decode_project(raw)
    project = ConfigParser(interpolation=None, strict=True)
    try:
        project.read_string(text)
    except ParseError as exc:
        raise ValueError("设备文件格式无法核对，配套文件待核对。") from exc
    sections = [
        name
        for name in project.sections()
        if name.startswith("Channel ") and name[8:].isdigit()
    ]
    if not sections:
        raise ValueError("设备文件缺少逐通道构建依据，配套文件待核对。")
    if plan is not None:
        check_downlink_channels(project, plan["routes"], plan["carrier_hz"])
    declared = {PureWindowsPath(row.file) for row in records}
    references = set()
    for section in project.sections():
        for field, value in project.items(section):
            if field.endswith("file") and value.strip():
                references.add(PureWindowsPath(value.strip().strip('"')))
    if not references:
        raise ValueError("设备文件没有可核对的逐通道波形引用，配套文件待核对。")
    missing = references - declared
    if missing:
        raise ValueError(
            "回执漏列设备文件实际引用的配套文件："
            + "、".join(sorted(map(str, missing)))
        )
    seen = set()
    for row in records:
        relative = PureWindowsPath(row.file)
        if (
            not relative.parts
            or relative.anchor
            or ".." in relative.parts
            or any(":" in p for p in relative.parts)
            or relative in seen
            or relative == PureWindowsPath(relative_asset.name)
        ):
            raise ValueError("配套文件路径无效、重复或指向设备工程本身。")
        seen.add(relative)
        file = directory.joinpath(*relative.parts)
        try:
            resolved = file.resolve(strict=True)
        except FileNotFoundError as exc:
            raise ValueError(
                f"缺少配套文件 {row.file}，请将原文件放入设备工程目录后重试。"
            ) from exc
        if not resolved.is_relative_to(mount) or resolved != file:
            raise ValueError(f"配套文件 {row.file} 不在已审核的工程目录内。")
        with os.fdopen(
            os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as source:
            if (
                not stat.S_ISREG(os.fstat(source.fileno()).st_mode)
                or hashlib.file_digest(source, "sha256").hexdigest() != row.sha256
            ):
                raise ValueError(f"配套文件 {row.file} 已改变。")


def register_return(db, request):
    _, _, plan = read_plan(db, request.scope)
    if (
        request.result.handoff_sha256 != request.handoff_sha256
        or plan["handoff_sha256"] != request.handoff_sha256
    ):
        raise ValueError(
            "当前波形或实验室接线与 PROPSIM 采用的构建资料不一致，请恢复原配置或重新构建。"
        )
    if not request.result.evidence.strip():
        raise ValueError("请填写可追溯的厂商构建结果记录。")
    asset = db.get(ChannelAsset, request.asset_id)
    try:
        digest = (
            verify_channel_asset_smu_project_bytes(db, asset)
            if asset and asset.is_active
            else None
        )
    except ValueError as exc:
        raise ValueError(
            "现有设备文件与扫描记录不一致，请重新扫描并核对构建结果。"
        ) from exc
    if digest != request.result.asset_sha256:
        raise ValueError("构建结果与已扫描的设备文件内容不一致。")
    if asset.bandwidth_mhz != plan["bandwidth_mhz"]:
        raise ValueError("所选设备文件的带宽与构建资料不一致。")
    target = plan["target"]
    if target.get("connection_id") != str(
        asset.instrument_connection_id
    ) or not target.get("binding_sha256"):
        raise ValueError(
            "设备文件与实验室目标 F64 的绑定待核对："
            + target.get("pending", "扫描连接不一致")
        )
    if (
        plan["mode"] == "conducted"
        and str((asset.payload or {}).get("scd_config", {}).get("mimo", "")).lower()
        != "4x2"
    ):
        raise ValueError("当前传导工程需要四发两收设备配置，请核对文件端口规模。")
    if asset.instrument_model_id and str(asset.instrument_model_id) != target.get(
        "model_id"
    ):
        raise ValueError("设备文件的仪器型号与实验室绑定的型号不一致。")
    verify_dependencies(db, asset, request.result.dependencies, plan)
    from app.api import road_test_conducted

    entry = dict(
        kind="smu",
        direction="downlink",
        asset_id=str(asset.id),
        sha256=request.result.asset_sha256,
        road_project_version=request.scope.version,
        source_sha256=request.scope.source_sha256,
    )
    config = plan["configuration"]
    if plan["mode"] == "conducted":
        entry.update(
            topology_id=config["id"],
            topology_sha256=config["wiring_sha256"],
            port_mapping=plan["port_mapping"],
        )
    else:
        entry.update(chamber_id=config["id"], probe_mapping=plan["probe_mapping"])
    key = configuration_key(request.scope.lab_id, plan["mode"], entry)
    from app.api import road_test_ota
    from app.models.lab_profile import LabProfile
    from app.services.road_test.device_projects import (
        check_build_wiring,
        verified_waveform,
    )
    from types import SimpleNamespace

    db.expire_all()
    lab = (
        db.query(LabProfile)
        .filter_by(id=request.scope.lab_id, is_active=True)
        .with_for_update()
        .one_or_none()
    )
    if lab is None:
        raise ValueError("所选实验室已改变。")
    _, manifest = verified_waveform(
        SimpleNamespace(
            source_sha256=request.scope.source_sha256,
            version=request.scope.version,
            package_sha256=plan["package_sha256"],
            mode=plan["mode"],
        )
    )
    check_build_wiring(db, lab, plan["mode"], entry, manifest)
    if read_plan(db, request.scope)[2]["handoff_sha256"] != request.handoff_sha256:
        raise ValueError("登记期间波形或实验室配置发生变化，请重新核对。")
    legacy = (
        road_test_conducted._registrations(lab)
        if plan["mode"] == "conducted"
        else road_test_ota.registrations(lab)
    )
    if any(
        configuration_key(lab.id, plan["mode"], old) == key
        and (
            old.get("road_project_version") not in (None, request.scope.version)
            or old.get("source_sha256") not in (None, request.scope.source_sha256)
        )
        for old in legacy
    ):
        raise ValueError("同一设备配置已有其他波形来源，请核对已有构建记录。")
    record = dict(
        configuration_key=key,
        lab_id=str(request.scope.lab_id),
        asset_id=str(asset.id),
        asset_sha256=request.result.asset_sha256,
        mode=plan["mode"],
        source_sha256=request.scope.source_sha256,
        version=request.scope.version,
        package_sha256=plan["package_sha256"],
        evidence=request.result.evidence,
        scope=request.scope.model_dump(mode="json"),
        entry=entry,
        result=request.result.model_dump(mode="json"),
    )
    previous = db.get(DeviceProjectOrigin, key)
    if previous is None:
        db.add(
            DeviceProjectOrigin(
                configuration_key=key,
                record={**record, "checked_at": datetime.now(timezone.utc).isoformat()},
            )
        )
        try:
            db.commit()
            return record
        except IntegrityError:
            db.rollback()
            previous = db.get(DeviceProjectOrigin, key)
    if (
        previous
        and isinstance(previous.record, dict)
        and "result" not in previous.record
    ):
        old = previous.record
        if all(record.get(k) == v for k, v in old.items() if k != "checked_at"):
            updated = (
                db.query(DeviceProjectOrigin)
                .filter_by(configuration_key=key)
                .filter(DeviceProjectOrigin.record["result"].as_string().is_(None))
                .update(
                    {
                        DeviceProjectOrigin.record: {
                            **record,
                            "checked_at": old["checked_at"],
                        }
                    },
                    synchronize_session=False,
                )
            )
            if updated:
                db.commit()
                return record
            db.rollback()
            previous = db.get(DeviceProjectOrigin, key)
    if (
        previous
        and isinstance(previous.record, dict)
        and all(previous.record.get(k) == v for k, v in record.items())
    ):
        return record
    raise ValueError("同一设备配置已登记其他构建依据，请核对原始回执和设备文件。")
