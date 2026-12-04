"""两发两收 LTE 真实传导诊断：仅复用功率保护，不签发校准或正式结论。"""
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StrictBool, ValidationError
from .direct_diagnostic_power import direct_power, read_evidence

from .port_calibration import (LteCalibrationScope, MeasuredPath, Number, Positive, StrictModel,
                               Text, _read_approved_file, reference_planes)


class DiagnosticRequest(StrictModel):
    four_cables_confirmed: StrictBool = False
    rf1c_confirmed: StrictBool = False
    power_file: Text | None = None
    # 输入1、输入2、输出1、输出2；仅记录，不传入设备控制或功率计算。
    estimated_cable_losses_db: list[Annotated[Number, Field(ge=0)] | None] = Field(
        default_factory=lambda: [None]*4, min_length=4, max_length=4)


class DiagnosticPath(MeasuredPath):
    emulator_output_dbm: Number
    emulator_output_setting_dbm: Number


class PowerEvidence(StrictModel):
    scope: LteCalibrationScope
    meter: Text
    source: Literal["all_paths_active_peak_at_input_planes"]
    measured_at: AwareDatetime
    valid_until: AwareDatetime
    required_margin_db: Positive
    ports: list[DiagnosticPath] = Field(min_length=4, max_length=4)


def _read_power(name):
    directory = os.environ.get("VRT_DIAGNOSTIC_POWER_DIR") or (
        Path.home() / "Library/Application Support/Meta-3D/diagnostic-power")
    return _read_approved_file(name, ".json", directory=directory)


def check_power_record(request, scope, mapping, duration_s):
    if not request.power_file:
        raise ValueError("尚未选取本次工作点的现场功率保护记录；线损估值不能替代端口读数。")
    data = _read_power(request.power_file)
    try:
        record = PowerEvidence.model_validate_json(data)
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        raise ValueError(f"现场功率记录字段缺失或格式不符：{'.'.join(map(str, first['loc'])) or 'JSON'}") from exc
    if record.scope.model_dump(mode="json") != scope:
        raise ValueError("现场功率记录与本次设备、接线、工程或功率工作点不匹配。")
    now = datetime.now(timezone.utc)
    if not record.measured_at <= now or not (record.valid_until - now).total_seconds() > duration_s >= 0:
        raise ValueError("现场功率记录未覆盖本次播放时间。")
    keys = ("tx", "rx", "input_port", "output_port")
    if (len(mapping) != 4 or {(p.tx,p.rx) for p in record.ports} != {(1,1),(1,2),(2,1),(2,2)}
            or {tuple(getattr(p,k) for k in keys) for p in record.ports} != {tuple(r[k] for k in keys) for r in mapping}):
        raise ValueError("四条发收组合与功率记录不匹配。")
    settings = {}
    for p in record.ports:
        if any(getattr(p,k) != v for k,v in reference_planes(record.scope,p).items()):
            raise ValueError("现场功率记录的测量位置与本次接线不符。")
        if settings.setdefault(p.output_port,p.emulator_output_setting_dbm) != p.emulator_output_setting_dbm:
            raise ValueError("同一输出口的功率设置回读不一致。")
        if p.emulator_output_dbm < p.dut_input.peak_dbm:
            raise ValueError("输出口与终端读数不符合无源线缆连接。")
        if any(m.max_safe_input_dbm-m.peak_dbm-m.uncertainty_db < record.required_margin_db
               for m in (p.emulator_input,p.dut_input)):
            raise ValueError("实测端口的功率安全余量不足。")
    return {**record.model_dump(mode="json"), "applicable":True, "file":request.power_file,
            "evidence_sha256":hashlib.sha256(data).hexdigest()}


def check_still_valid(record, remaining):
    data = (read_evidence(record["file"], ".csv") if record.get("method") == "direct_peak_bounds"
            else _read_power(record["file"]))
    if (hashlib.sha256(data).hexdigest() != record["evidence_sha256"]
            or (datetime.fromisoformat(record["valid_until"]) - datetime.now(timezone.utc)).total_seconds() <= remaining):
        raise RuntimeError("诊断功率保护记录已更换或到期，停止设备。")


def diagnostic_power(setup):
    if setup.get("diagnostic") is None:
        return None
    return ((setup.get("binding") or {}).get("real_preflight") or {}).get("diagnostic_power")
