"""CMW500 LTE 网络参数构造、测试用例模板读取与历史执行辅助参考。

工作流主线是直接填写本次 LTE 参数，或从测试用例带入参数（不要求曾运行成功）；
历史已跑通执行仅保留为可选的辅助参考，不作为传导诊断的前置条件。
"""
from datetime import datetime
from math import isfinite
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, PrivateAttr, ValidationError
from sqlalchemy.orm import Session

from app.hal.base_station_mac_profile import (
    CMW500_LTE_PROFILE_SOURCE,
    FrozenMacTestProfile,
    LteRmcMacTestProfileV1,
)
from app.hal.cmw500_command_profile import (
    CMW500_LTE_BANDWIDTH_TOKEN_BY_MHZ,
    CMW500_LTE_FULL_RB_RMC_BY_BANDWIDTH,
)
from app.models.test_plan import TestCase, TestExecution
from app.services.base_station_adapter_profile import (FREEZE_CONFIG_KEY, MIMO_OTA_CONFIGURATION_FREEZE_KEY,
                                                      frozen_mac_profile_from_adapter_freeze)


class CmwSourceSettings(BaseModel):
    expected_network: Literal["LTE"]
    band: str | None
    bandwidth_mhz: float | None
    center_frequency_mhz: float | None
    lte_rs_epre_dbm: float | None
    lte_window_subframes: int | None


class CmwNetworkSource(BaseModel):
    execution_id: UUID
    test_case_id: UUID
    test_case_name: str
    snapshot_id: UUID
    settings: CmwSourceSettings
    duplex_mode: str | None
    mimo_layers: int | None
    lte_dl_earfcn: int | None
    lte_transmission_mode: str | None
    uldl_configuration: int | None
    special_subframe: int | None
    rmc_version: int | None
    _mac: FrozenMacTestProfile | None = PrivateAttr(default=None)


def _number(value):
    return value if type(value) in (int, float) and isfinite(value) else None


def _observed(row):
    if (not isinstance(row, dict) or row.get("measurement_source") != "instrument"
            or row.get("measurement_verified") is not True or row.get("throughput_valid") is not True
            or row.get("throughput_scope") != "pcell"):
        return False
    for win in row.get("diagnostic_throughput_windows") or []:
        if not isinstance(win, dict) or not win.get("window_id"):
            continue
        try:
            span = datetime.fromisoformat(win["completed_at"]) - datetime.fromisoformat(win["started_at"])
        except (KeyError, TypeError, ValueError):
            continue
        rate = _number(win.get("throughput_mbps"))
        if span.total_seconds() > 0 and rate is not None and rate >= 0:
            return True
    return False


def _source(row, snap):
    # test_case_runner creates a separate TestCase per execution. Its parent is
    # editable and its name (including e.g. "FDD") is not a network definition.
    cfg = row.config or {}
    try:
        if snap.id == UUID(cfg["source_test_case_id"]) or snap.created_by != "test_case_runner" or "case_run" not in (snap.tags or ()):
            return None
        adapter_freeze = cfg[FREEZE_CONFIG_KEY]
        frozen = adapter_freeze["resolution"]
        if frozen["adapter"] != "cmw500" or frozen["execution_mode"] != "real":
            return None
        data = row.measurements
        attach = data["dut_attach"]
        if not (attach["controlled_attach"] is True and attach["simulated"] is False and attach["rrc_connected"] is True
                and any(s.get("stage") == "data_bearer_established" and s.get("evidence") == "authoritative"
                        and s.get("status") == "confirmed" and s.get("applied") is True and s.get("exchange_ids")
                        for s in attach["attach_stage_truth"])):
            return None
        phase = data["phases"]["measure"]
        if not (phase.get("measurement_source") == "instrument" and phase.get("measurement_verified") is True
                and phase.get("simulated_sources") == [] and any(_observed(a) for a in phase["azimuth_results"])):
            return None
        # 与 MIMO 执行器的配置优先级相同；无新式冻结键的旧记录才取执行专用快照。
        config = adapter_freeze.get(MIMO_OTA_CONFIGURATION_FREEZE_KEY, snap.configuration)
        carrier, = config["component_carriers"]
        if carrier["radio_technology"] != "lte":
            return None
        hz = _number(carrier.get("frequency_hz"))
        count = (phase.get("sampling") or {}).get("stat_count_subframes")
        mac = frozen_mac_profile_from_adapter_freeze(adapter_freeze)
        digest = (phase.get("sampling") or {}).get("mac_profile_digest")
        if mac and (mac.profile.kind != "lte_rmc" or digest != mac.profile_digest):
            mac = None
        profile = mac.profile if mac else None
        source = CmwNetworkSource(execution_id=row.id, test_case_id=cfg["source_test_case_id"],
            test_case_name=(cfg.get("report_parameter_sources") or {}).get("case_name") or snap.name,
            snapshot_id=snap.id, duplex_mode=carrier.get("duplex"), mimo_layers=config.get("mimo_layers"),
            lte_dl_earfcn=carrier.get("lte_dl_earfcn"), lte_transmission_mode=carrier.get("lte_transmission_mode"),
            uldl_configuration=getattr(profile,"uldl_configuration",None), special_subframe=getattr(profile,"special_subframe",None),
            rmc_version=getattr(profile,"rmc_version",None), settings=CmwSourceSettings(expected_network="LTE",
                band=carrier.get("band"), bandwidth_mhz=_number(carrier.get("bandwidth_mhz")),
                center_frequency_mhz=hz / 1e6 if hz is not None else None,
                lte_rs_epre_dbm=_number(config.get("target_tx_power_dbm")),
                lte_window_subframes=count if type(count) is int and count > 0 else None))
        source._mac = mac
        return source
    except (ValueError, TypeError, KeyError, AttributeError):
        return None  # 缺失、历史字段形态不符时不能当成成功证据。


class CmwTestCaseTemplate(BaseModel):
    """测试用例中登记的 LTE 网络参数，不要求该用例有过成功执行记录。"""
    test_case_id: UUID
    test_case_name: str
    settings: CmwSourceSettings
    duplex_mode: str | None
    mimo_layers: int | None
    lte_dl_earfcn: int | None
    lte_transmission_mode: str | None
    uldl_configuration: int | None
    special_subframe: int | None
    rmc_version: int | None


def _strict_int(value):
    return value if type(value) is int else None


def _template_from_test_case(row: TestCase) -> CmwTestCaseTemplate | None:
    if row.created_by == "test_case_runner" or "case_run" in (row.tags or ()):
        return None
    config = row.configuration
    if not isinstance(config, dict):
        return None
    carriers = config.get("component_carriers")
    if not isinstance(carriers, list) or not carriers or not isinstance(carriers[0], dict):
        return None
    carrier = carriers[0]
    if str(carrier.get("radio_technology") or "").lower() != "lte":
        return None
    hz = _number(carrier.get("frequency_hz"))
    mac = config.get("mac_test_profile") if isinstance(config.get("mac_test_profile"), dict) else {}
    tdd = config.get("lte_tdd_frame_structure") if isinstance(config.get("lte_tdd_frame_structure"), dict) else {}
    raw_window = config.get("stat_count_subframes")
    if _strict_int(raw_window) is None:
        raw_window = (mac.get("statistical_window") or {}).get("count") if isinstance(mac.get("statistical_window"), dict) else None
    window_subframes = _strict_int(raw_window)
    if window_subframes is not None and window_subframes <= 0:
        window_subframes = None
    uldl = _strict_int(tdd.get("uldl_configuration"))
    if uldl is None:
        uldl = _strict_int(mac.get("uldl_configuration"))
    special = _strict_int(tdd.get("special_subframe"))
    if special is None:
        special = _strict_int(mac.get("special_subframe"))
    rmc = _strict_int(tdd.get("rmc_version"))
    if rmc is None:
        rmc = _strict_int(mac.get("rmc_version"))
    transmission_mode = carrier.get("lte_transmission_mode")
    if not isinstance(transmission_mode, str) or not transmission_mode.strip():
        transmission_mode = mac.get("transmission_mode") if isinstance(mac.get("transmission_mode"), str) else None
    else:
        transmission_mode = transmission_mode.strip().upper()
    return CmwTestCaseTemplate(
        test_case_id=row.id,
        test_case_name=row.name,
        duplex_mode=carrier.get("duplex") if isinstance(carrier.get("duplex"), str) else None,
        mimo_layers=_strict_int(config.get("mimo_layers")),
        lte_dl_earfcn=_strict_int(carrier.get("lte_dl_earfcn")),
        lte_transmission_mode=transmission_mode,
        uldl_configuration=uldl,
        special_subframe=special,
        rmc_version=rmc,
        settings=CmwSourceSettings(
            expected_network="LTE",
            band=carrier.get("band") if isinstance(carrier.get("band"), str) else None,
            bandwidth_mhz=_number(carrier.get("bandwidth_mhz")),
            center_frequency_mhz=hz / 1e6 if hz is not None else None,
            lte_rs_epre_dbm=_number(config.get("target_tx_power_dbm")),
            lte_window_subframes=window_subframes,
        ),
    )


def test_case_templates(db: Session, test_case_id: UUID | None = None) -> list[CmwTestCaseTemplate]:
    """读取已保存的 LTE MIMO_OTA 测试用例参数，不检查是否曾运行或成功。"""
    query = db.query(TestCase).filter(TestCase.test_type == "MIMO_OTA")
    if test_case_id is not None:
        query = query.filter(TestCase.id == test_case_id)
    return [
        item
        for row in query.order_by(TestCase.updated_at.desc(), TestCase.created_at.desc()).yield_per(20)
        if (item := _template_from_test_case(row)) is not None
    ]


def build_diagnostic_lte_mac_profile(
    *,
    bandwidth_mhz: float | None,
    duplex_mode: str | None,
    transmission_mode: str | None,
    uldl_configuration: int | None,
    special_subframe: int | None,
    rmc_version: int | None,
    window_subframes: int | None,
) -> tuple[FrozenMacTestProfile | None, list[str], list[str]]:
    """按本次显式参数构筑并冻结 CMW500 LTE TDD 2×2 诊断调度配置。

    返回 ``(frozen_profile, missing_blockers, invalid_reasons)``：
    - ``missing_blockers``：缺少必需配置项，阻断启动但允许单独配置停发小区工作点；
    - ``invalid_reasons``：已填参数与仪器能力或当前带宽/双工冲突。
    """
    missing: list[str] = []
    invalid: list[str] = []
    if str(duplex_mode or "").strip().upper() != "TDD":
        invalid.append("LTE B41 传导诊断要求时分双工（TDD）模式，请核对频段与双工方式。")
        return None, missing, invalid
    bandwidth_token = CMW500_LTE_BANDWIDTH_TOKEN_BY_MHZ.get(bandwidth_mhz)
    rmc_plan = CMW500_LTE_FULL_RB_RMC_BY_BANDWIDTH.get(bandwidth_token or "")
    if rmc_plan is None:
        invalid.append("当前 LTE 带宽没有已核对的 CMW500 满资源块参考测量信道（RMC）方案，请修改带宽。")
        return None, missing, invalid
    if transmission_mode is None:
        missing.append("请填写本次 LTE 传输模式（当前支持 TM3），或从测试用例带入。")
    if uldl_configuration is None:
        missing.append("请填写本次 LTE TDD 上下行子帧配置（0–6），或从测试用例带入。")
    if special_subframe is None:
        missing.append("请填写本次 LTE TDD 特殊子帧配置（0–7），或从测试用例带入。")
    if rmc_plan.tdd_dl_version_required and rmc_version is None:
        missing.append("当前 LTE 带宽需要填写参考测量信道版本（RMC 版本，0 或 1），或从测试用例带入。")
    elif not rmc_plan.tdd_dl_version_required and rmc_version is not None:
        invalid.append("当前 LTE 带宽不使用参考测量信道版本（RMC 版本），请清空该项。")
    if window_subframes is None:
        missing.append("请填写每个独立吞吐测量窗口的 LTE 子帧数（100–400000）。")
    if missing or invalid:
        return None, missing, invalid
    try:
        profile = LteRmcMacTestProfileV1.model_validate(
            {
                "schema_version": 1,
                "kind": "lte_rmc",
                "profile_version": 1,
                "rat": "lte",
                "test_intent": "downlink_throughput",
                "mimo_layers": 2,
                "statistical_window": {"unit": "subframes", "count": window_subframes},
                "metric_requirements": [
                    {"key": "dl_throughput_mbps", "scope": "pcell"},
                    {"key": "dl_bler_percent", "scope": "pcell"},
                ],
                "scheduling_mode": "rmc",
                "resource_allocation": "full",
                "enable_amc": False,
                "duplex": "tdd",
                "transmission_mode": transmission_mode,
                "uldl_configuration": uldl_configuration,
                "special_subframe": special_subframe,
                "rmc_version": rmc_version,
                "source_reference": CMW500_LTE_PROFILE_SOURCE,
            }
        )
        return FrozenMacTestProfile.freeze(profile), missing, invalid
    except ValidationError as exc:
        invalid.append(f"本次 LTE 调度或帧结构参数未通过校验：{exc}")
        return None, missing, invalid


def sources(db: Session, execution_id: UUID | None = None):
    query = db.query(TestExecution, TestCase).join(TestCase, TestCase.id == TestExecution.test_case_id).filter(
        TestExecution.status == "completed", TestExecution.executed_by == "test_case_runner", TestCase.test_type == "MIMO_OTA")
    if execution_id is not None:
        query = query.filter(TestExecution.id == execution_id)
    return [source for row, snap in query.order_by(TestExecution.executed_at.desc()).yield_per(20)
            if (source := _source(row, snap)) is not None]
