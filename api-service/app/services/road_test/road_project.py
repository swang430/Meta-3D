"""核对已入库的道路场景版本及本次实际解析到的播放资产。"""
import hashlib
import json
import math
from typing import Literal
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field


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
    return [entry for entry in candidates if
            (entry.get("sha256") == digest if entry.get("kind") == kind else entry.get("road_project_version") == ref.version)]


def project_playback(ref, mode, asset, registrations):
    from app.api.mpdb_projects import _file_digest, _scene_library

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
        if hashlib.sha256(raw).hexdigest() != asset["sha256"]:
            raise ValueError("实际采用的播放清单与所选工程不符")
        evidence.update(manifest_clock(json.loads(raw)))
    elif registrations[0].get("road_project_version") != ref.version:
        raise ValueError("设备工程登记未对应所选道路版本")
    return evidence
