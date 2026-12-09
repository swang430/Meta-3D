"""本次道路测试的设置，传导与空口使用同一口径。"""
import json
import math
from uuid import UUID
from typing import Literal
from zipfile import BadZipFile, ZipFile

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.road_test.scenario import KPIDefinition, NetworkType, TrafficConfig, TrafficType


class RoadTestSettings(BaseModel):
    """本次测试的业务和指标目标，随执行保存。设备采样与正式判定另有依据。"""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    center_frequency_mhz: float | None = Field(default=None, gt=0)
    lte_rs_epre_dbm: float | None = None
    lte_window_subframes: int | None = Field(default=None, strict=True, ge=100, le=400000)
    band: str | None = Field(default=None, min_length=1, max_length=32)
    bandwidth_mhz: float | None = Field(default=None, gt=0)
    expected_network: NetworkType | None = None
    terminal_protocol: str | None = Field(default=None, min_length=1, max_length=120)
    playback_seconds: float | None = Field(default=None, gt=0)
    traffic: TrafficConfig
    kpi_definitions: list[KPIDefinition] | None = None


    @field_validator("band", mode="before")
    @classmethod
    def trim_band(cls, value):
        return value.strip() if isinstance(value, str) else value


class ConductedTrafficConfig(TrafficConfig):
    type: TrafficType | Literal["cmw_dl_throughput"]


class ConductedTestSettings(RoadTestSettings):
    source_execution_id: UUID | None = None
    source_test_case_id: UUID | None = None
    lte_transmission_mode: Literal["TM3"] | None = None
    lte_uldl_configuration: Literal[0, 1, 2, 3, 4, 5, 6] | None = None
    lte_special_subframe: Literal[0, 1, 2, 3, 4, 5, 6, 7] | None = None
    lte_rmc_version: Literal[0, 1] | None = None
    traffic: ConductedTrafficConfig

    @field_validator("lte_transmission_mode", mode="before")
    @classmethod
    def normalize_lte_transmission_mode(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("lte_uldl_configuration", "lte_special_subframe", "lte_rmc_version", mode="before")
    @classmethod
    def require_strict_lte_tdd_integers(cls, value):
        if value is not None and type(value) is not int:
            raise ValueError("LTE TDD 帧结构参数必须为整数。")
        return value


def instrument_downlink_only(traffic):
    """独立仪表窗口不使用文件传输目标或分组业务参数。"""
    return (traffic.get("type") == "cmw_dl_throughput" and traffic.get("direction") == "DL"
            and all(traffic.get(key) is None for key in ("data_rate_mbps", "packet_size_bytes", "inter_arrival_ms")))


# 3GPP TS 38.104 V15.21.0 表 5.2-1，下行列。收录本系统登记的 FR1 频段。
# 频段名称已知也不能用上行范围或单个仪器基线频点代替下行范围。
NR_DOWNLINK = {
    "N1": (2110, 2170, "FDD"), "N3": (1805, 1880, "FDD"),
    "N5": (869, 894, "FDD"), "N7": (2620, 2690, "FDD"),
    "N8": (925, 960, "FDD"), "N28": (758, 803, "FDD"),
    "N41": (2496, 2690, "TDD"), "N77": (3300, 4200, "TDD"),
    "N78": (3300, 3800, "TDD"), "N79": (4400, 5000, "TDD"),
}


def band_duplex(protocol, band):
    if protocol == "5G_NR":
        entry = NR_DOWNLINK.get(band.strip().upper())
        return entry[2] if entry else "未核验"
    if protocol == "LTE":
        from app.hal.lte_earfcn import lte_downlink_band
        try:
            return lte_downlink_band(band).duplex.upper()
        except ValueError:
            pass
    return "未核验"


def network_overrides(settings, preset):
    """一次测试的网络参数可覆盖场景预设；不存在的值沿用原预设。"""
    overrides = {key: settings[field] for key, field in (
        ("type", "expected_network"), ("band", "band"), ("bandwidth_mhz", "bandwidth_mhz"),
    ) if settings.get(field) is not None}
    protocol = overrides.get("type", preset.get("type"))
    band = overrides.get("band", preset.get("band") or "")
    if protocol != preset.get("type") or band.upper() != (preset.get("band") or "").upper():
        overrides["duplex_mode"] = band_duplex(protocol, band)
        overrides["scs_khz"] = None  # 快速切换制式或频段时没有选择新的子载波间隔。
    return overrides


def effective_network(scenario, settings):
    network = scenario.network
    if settings:
        network = network.model_copy(update=network_overrides(settings.model_dump(), network.model_dump()))
    return network


def resolve_network(selection, scenario, reasons):
    settings = selection.test_settings
    network = effective_network(scenario, settings)
    requested = settings.center_frequency_mhz if settings else None
    legacy = scenario.step_configuration.network_config if scenario.step_configuration else None
    if requested is None:
        requested = getattr(legacy, "frequency_mhz", None)
    if selection.road_project:
        from app.api.mpdb_projects import _scene_library
        ref = selection.road_project
        directory = _scene_library() / ref.source_sha256 / ref.version
        try:
            scene = json.loads((directory / "scene.json").read_text())
            member = "manifest.json" if scene["mode"] == "conducted" else "dynamic/manifest.json"
            with ZipFile(directory / "project.zip") as archive:
                manifest = json.loads(archive.read(member))
            carrier = manifest_frequency(manifest)
            if carrier is None or not same_frequency(carrier, manifest_frequency({"header": scene}) or 0):
                raise ValueError
        except (KeyError, OSError, TypeError, ValueError, BadZipFile):
            reasons.append("道路工程登记载频与播放清单无法核对。")
            return network, requested
        if requested is not None and not same_frequency(requested, carrier):
            reasons.append("本次中心频率与道路工程载频不一致。")
        return network, carrier
    return network, requested


def manifest_frequency(manifest):
    header = manifest.get("header") or {}
    if "carrier_hz" not in header:
        return None  # 旧模拟清单可以没有载频，不能据此证明资产的射频工作点。
    hz = header["carrier_hz"]
    if type(hz) not in (float, int) or not math.isfinite(hz) or hz <= 0:
        raise ValueError("播放清单载频无效。")
    return hz / 1e6


def same_frequency(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=1e-9)


def check_asset_frequency(frequency, asset_mhz, reasons):
    if asset_mhz is None:
        return frequency
    if frequency is not None and not same_frequency(frequency, asset_mhz):
        reasons.append("本次中心频率与所选播放资产的载频不一致。")
    return asset_mhz


def check_downlink_band(network, frequency, reasons):
    declared = getattr(network, "duplex_mode", None)
    expected = band_duplex(network.type, network.band)
    if declared and expected != "未核验" and declared != expected:
        reasons.append(f"频段 {network.band} 使用 {expected}，本次设置为 {declared}。请修改双工方式或频段。")
    if network.type == NetworkType.NR_5G:
        entry = NR_DOWNLINK.get(network.band.strip().upper())
        if entry is None:
            reasons.append(f"本次 NR 频段 {network.band} 的下行范围尚未核对。")
        elif frequency is not None and not entry[0] <= frequency <= entry[1]:
            reasons.append(f"中心频率 {frequency:g} MHz 不在本次频段 {network.band} 的范围内。")
    elif network.type == NetworkType.LTE:
        from app.hal.lte_earfcn import frequency_mhz_to_lte_dl_earfcn, lte_downlink_band
        try:
            if frequency is None:
                lte_downlink_band(network.band)
            else:
                frequency_mhz_to_lte_dl_earfcn(network.band, frequency)
        except ValueError:
            reasons.append(f"本次频段 {network.band} 与 LTE 下行工作点无法核对。")


def freeze_settings(ids, settings):
    if settings is None:
        ids.pop("test_settings", None)
        return
    # 旧执行只因新增可选配置为空，不能在启动复核时判成设置发生变化。
    for field in (
        "source_execution_id",
        "source_test_case_id",
        "lte_transmission_mode",
        "lte_uldl_configuration",
        "lte_special_subframe",
        "lte_rmc_version",
        "center_frequency_mhz",
        "band",
        "bandwidth_mhz",
        "lte_rs_epre_dbm",
        "lte_window_subframes",
    ):
        if ids["test_settings"].get(field) is None:
            ids["test_settings"].pop(field, None)
