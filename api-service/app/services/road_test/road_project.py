"""核对已入库的道路场景版本及本次实际解析到的播放资产。"""
from contextlib import contextmanager
from pathlib import Path
from zipfile import Path as ArchivePath
import hashlib
import json
import math
from typing import Literal
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field


@contextmanager
def waveform_files(location):
    """已保存工程从原包逐项读取，旧模拟清单仍从原登记目录读取。"""
    if isinstance(location, Path) and location.name == "dynamic" and location.parent.name == "project.zip":
        with ZipFile(location.parent) as archive:
            yield ArchivePath(archive, "dynamic/")
    elif isinstance(location, Path) and location.name == "project.zip":
        with ZipFile(location) as archive:
            yield ArchivePath(archive)
    else:
        yield Path(location)


class TestChannelReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["cdl", "smu", "asc_manifest", "ota_manifest"]
    sha256: str | None = Field(default=None, pattern="^[a-fA-F0-9]{64}$")

    def manifest_entries(self, entries, kind):
        if self.kind not in ("asc_manifest", "ota_manifest"):
            return entries
        if self.kind != kind or not self.sha256:
            raise ValueError("所选模拟清单的模式或文件摘要不适用于本次测试，请重新选择。")
        return [r for r in entries if r.get("kind")==kind and r.get("sha256")==self.sha256]

    def verify(self, asset):
        from app.services.channel_asset_service import _has_verified_smu_project_truth

        if asset is not None and asset.is_active:
            if self.kind == "cdl" and asset.source_type == "standard_3gpp" and self.sha256 is None:
                return
            if (self.kind == "smu" and asset.source_type == "vendor_file" and
                    (asset.associated_file_path or "").lower().endswith(".smu") and
                    _has_verified_smu_project_truth(asset.payload, asset.associated_file_path, asset.center_frequency_hz) and
                    asset.payload["smu_project_truth"]["sha256"] == self.sha256):
                return
        raise ValueError("所选信道的来源、启用状态或工程文件摘要已改变，请重新选择测试信道。")


class RoadProjectReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: str = Field(pattern=r"^[a-f0-9]{64}$")


def manifest_clock(manifest):
    header = manifest.get("header")
    if not isinstance(header, dict):
        raise ValueError("模拟清单缺少播放文件头")
    count, rate = header.get("cir_count"), header.get("rate_hz")
    if type(count) is not int or count <= 1 or type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0:
        raise ValueError("模拟清单缺少有效的响应数量和更新率")
    return dict(full_duration_s=(count - 1) / rate, duration_source="模拟文件首末响应间隔")


def check_project_mode(scene, mode):
    labels = {"conducted": "传导", "ota": "OTA"}
    actual = scene.get("mode") if isinstance(scene, dict) else None
    if actual != mode:
        raise ValueError(f"所选 RT 工程模式为{labels.get(actual, '未知') if isinstance(actual, str) else '未知'}，本次测试要求{labels[mode]}。")


def registrations_for_project(ref, mode, candidates):
    """按所选版本挑出可能的登记，实际文件仍在准备和启动时核对。"""
    if not ref:
        return candidates
    from app.api.mpdb_projects import _scene_library

    kind = "ota_manifest" if mode == "ota" else "asc_manifest"
    directory = _scene_library() / ref.source_sha256 / ref.version
    scene = json.loads((directory / "scene.json").read_text())
    check_project_mode(scene, mode)
    member = "dynamic/manifest.json" if mode == "ota" else "manifest.json"
    with ZipFile(directory / "project.zip") as archive:
        raw = archive.read(member)
    manifest = json.loads(raw)
    check_project_mode(manifest, mode)
    if manifest.get("direction") != "downlink":
        raise ValueError("RT 波形清单的方向与下行测试不符。")
    digest = hashlib.sha256(raw).hexdigest()
    if scene.get("source_kind") == "standard_cdl_conducted" or manifest.get("source_kind") == "standard_cdl_conducted":
        return standard_port_wiring(scene, manifest, directory, digest, candidates)
    return [entry for entry in candidates if
            (entry.get("sha256") == digest if entry.get("kind") == kind else entry.get("road_project_version") == ref.version)]


def standard_port_wiring(scene, manifest, directory, digest, candidates):
    """只复用已登记的模拟接线；未写实验室，也不转移另一工程的电平、校准或设备路径。"""
    from app.api.standard_cdl_projects import source_digest

    if (scene.get("source_kind") != "standard_cdl_conducted" or manifest.get("source_kind") != scene["source_kind"]
            or manifest.get("mode") != "conducted" or manifest.get("direction") != "downlink"
            or scene["version"] != directory.name or scene["package_sha256"] != directory.name
            or scene["source_sha256"] != directory.parent.name or source_digest(manifest["model_settings"]) != directory.parent.name
            or scene["model_settings"] != manifest["model_settings"]):
        raise ValueError("标准传导工程的来源、模型设定或版本与清单不一致。")
    if not isinstance(manifest["model_settings"].get("ray_angles"), dict):
        raise ValueError("历史工程未记录生成时采用的标准子径偏移表；仍可下载原包或查看原报告，请重新生成工程后再测试。")
    keep = ("scenario_id", "scenario_sha256", "scenario_version", "reference_scenario",
            "direction", "topology_id", "topology_sha256", "port_mapping")
    matches = []
    for entry in candidates:
        if entry.get("kind") != "asc_manifest" or entry.get("direction") != "downlink":
            continue
        resolved = {k:entry[k] for k in keep if k in entry}
        resolved.update(kind="asc_manifest", asset_id=scene["project_id"], name=scene["name"],
                        manifest_dir=str(directory/"waveforms"), sha256=digest)
        if resolved not in matches:
            matches.append(resolved)
    return matches


def project_playback(ref, mode, asset, registrations):
    from app.api.mpdb_projects import _file_digest, _scene_library, waveform_version

    directory = _scene_library() / ref.source_sha256 / ref.version
    scene = json.loads((directory / "scene.json").read_text())
    check_project_mode(scene, mode)
    package = directory / "project.zip"
    if (scene["version"] != ref.version or scene["source_sha256"] != ref.source_sha256
            or scene["mode"] != mode or scene["direction"] != "downlink"
            or _file_digest(package) != scene["package_sha256"]):
        raise ValueError("道路工程的内容、方向或版本已变化")
    if not asset or len(registrations) != 1:
        raise ValueError("缺少唯一匹配的播放资产")
    times = scene.get("source_times_s")
    span = None if not times else times[-1] - times[0]
    if span is not None and (not math.isfinite(span) or span < 0):
        raise ValueError("源轨迹时间无效")
    evidence = dict(project_name=scene["name"], package_sha256=scene["package_sha256"],
                    source_duration_s=span, time_source=scene.get("time_source"))
    if type(scene.get("source_frames")) is int and scene["source_frames"] > 0:
        evidence["source_frames"] = scene["source_frames"]
    if asset.get("mock_only") is True:
        member = "dynamic/manifest.json" if mode == "ota" else "manifest.json"
        with ZipFile(package) as archive:
            raw = archive.read(member)
            # 入库时已用原始时间或各段距离复核动态清单。用同一版本摘要绑定
            # 时间轴和原包，不另存可独立修改的速度副本，也适用于已有工程。
            if mode == "ota" and scene.get("time_source"):
                manifests = [archive.read("baseline/manifest.json"), raw]
                if waveform_version(manifests, scene, scene["package_sha256"]) != ref.version:
                    raise ValueError("道路工程的时间依据与所选版本不符")
        if hashlib.sha256(raw).hexdigest() != asset["sha256"]:
            raise ValueError("实际采用的播放清单与所选工程不符")
        manifest = json.loads(raw)
        if mode == "ota" and scene.get("time_source") == "operator_constant_speed":
            speed = manifest.get("speed_m_s")
            if (manifest.get("time_source") != scene["time_source"] or manifest.get("source_times_s") != times
                    or type(speed) not in (int, float) or not math.isfinite(speed) or speed <= 0):
                raise ValueError("动态清单缺少与本次工程匹配的恒速推算依据")
            evidence["speed_m_s"] = speed
        if scene.get("source_kind") == "standard_cdl_conducted" or manifest.get("source_kind") == "standard_cdl_conducted":
            standard_port_wiring(scene, manifest, directory, asset["sha256"], [])
            evidence.update(source_kind=manifest["source_kind"], model_settings=manifest["model_settings"],
                            response_count=manifest["header"]["cir_count"], rate_hz=manifest["header"]["rate_hz"])
        evidence.update(manifest_clock(manifest))
    elif scene.get("source_kind") == "standard_cdl_conducted":
        raise ValueError("标准传导波形仅可用于模拟测试，不是已加载的设备工程。")
    elif registrations[0].get("road_project_version") != ref.version:
        raise ValueError("设备工程登记未对应所选道路版本")
    return evidence
