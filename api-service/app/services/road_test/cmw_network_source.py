"""仅从已完成执行及其运行快照提取配置。来源可供编辑，不是本次设备生效证明。"""
from datetime import datetime
from math import isfinite
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, PrivateAttr
from sqlalchemy.orm import Session

from app.models.test_plan import TestCase, TestExecution
from app.hal.base_station_mac_profile import FrozenMacTestProfile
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


def sources(db: Session, execution_id: UUID | None = None):
    query = db.query(TestExecution, TestCase).join(TestCase, TestCase.id == TestExecution.test_case_id).filter(
        TestExecution.status == "completed", TestExecution.executed_by == "test_case_runner", TestCase.test_type == "MIMO_OTA")
    if execution_id is not None:
        query = query.filter(TestExecution.id == execution_id)
    return [source for row, snap in query.order_by(TestExecution.executed_at.desc()).yield_per(20)
            if (source := _source(row, snap)) is not None]
