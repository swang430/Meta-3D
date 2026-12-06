"""核对传导校准签发原文及本次工作点，无设备访问。"""
import base64
import csv
import hashlib
import io
import math
import os
import stat
from pathlib import Path
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models.vrt_port_calibration import VrtPortCalibration
from app.services.road_test.scenario_reference import same_operating_conditions, scenario_digest

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Positive = Annotated[Number, Field(gt=0)]
Port = Annotated[int, Field(strict=True, gt=0)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportRecord(StrictModel):
    report_file: Text


class _CommonScope(StrictModel):
    lab_profile_id: UUID
    topology_id: UUID
    topology_sha256: Digest
    scenario_sha256: Digest
    asset_sha256: Digest
    base_station_binding_digest: Digest
    channel_emulator_binding_digest: Digest
    direction: Literal["downlink"]
    center_frequency_hz: Positive
    bandwidth_mhz: Positive
    base_station_id: Text
    channel_emulator_id: Text
    dut_id: Text


class CalibrationScope(_CommonScope):
    tx_power_dbm: Number


class LteCalibrationScope(_CommonScope):
    # 仅为基站 LTE 参考信号的设置，不是整带宽功率，更不能取代下面各参考面的峰值实测。
    lte_rs_epre_dbm: Number
    f64_bandwidth_mhz: Positive


class Measurement(StrictModel):
    """参考面最大实测输入，加上不确定度后与允许上限比较。"""
    peak_dbm: Number
    uncertainty_db: Annotated[Number, Field(ge=0)]
    max_safe_input_dbm: Number
    limit_source: Text
    # 原始仪器读数与单位，dBm 原文必须能还原到该参考面的实测峰值。
    instrument_reply_dbm: Text

    @model_validator(mode="after")
    def check_readback(self):
        if not math.isfinite(self.max_safe_input_dbm - self.peak_dbm - self.uncertainty_db):
            raise ValueError("输入功率安全余量超出可计算范围")
        if float(self.instrument_reply_dbm) != self.peak_dbm:
            raise ValueError("原始功率读数与登记的实测峰值不一致")
        return self


class MeasuredPath(StrictModel):
    tx: Port
    rx: Port
    input_port: Port
    output_port: Port
    tx_reference_plane: Text
    emulator_input_reference_plane: Text
    emulator_output_reference_plane: Text
    dut_reference_plane: Text
    emulator_input: Measurement
    dut_input: Measurement


class CalibrationEvidence(StrictModel):
    schema_version: Literal["vrt_conducted_port_calibration_v1", "vrt_conducted_port_calibration_v2", "vrt_lte_2x2_port_calibration_v1"]
    reference_scenario: dict | None = None
    base_report_sha256: Digest | None = None
    issuer: Text
    readings_file: Text
    readings_sha256: Digest
    source: Literal["physical_instrument_measurement"]
    # 要求信道工程按本次工作点全路同时播放；DUT端读数包含同时到达的所有通路。
    method: Literal["all_paths_active_peak_at_input_planes"]
    report_number: Text
    meter_serial: Text
    meter_certificate: Text
    meter_certificate_expires_at: AwareDatetime
    measured_at: AwareDatetime
    valid_until: AwareDatetime
    required_margin_db: Positive
    scope: CalibrationScope | LteCalibrationScope
    ports: list[MeasuredPath] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def complete(self):
        if self.schema_version == "vrt_conducted_port_calibration_v2":
            if not self.reference_scenario or not self.reference_scenario.get("id") or scenario_digest(self.reference_scenario) != self.scope.scenario_sha256:
                raise ValueError("校准所附的登记场景原文与原件中的场景摘要不符。")
        elif "reference_scenario" in self.model_fields_set:
            raise ValueError("旧版校准原件不能附加场景复用依据。")
        if not self.measured_at < self.valid_until <= self.meter_certificate_expires_at:
            raise ValueError("校准有效期必须晚于采集时间，且不能超过测量仪器证书有效期")
        lte = self.schema_version == "vrt_lte_2x2_port_calibration_v1"
        if lte != isinstance(self.scope, LteCalibrationScope):
            raise ValueError("校准记录的基站功率参考必须与设备和制式一致")
        tx_count = 2 if lte else 4
        pairs = {(p.tx, p.rx) for p in self.ports}
        expected = {(t, r) for t in range(1, tx_count + 1) for r in (1, 2)}
        if len(pairs) != len(self.ports) or not pairs <= expected:
            raise ValueError("校准中的发收组合重复或超出设备范围")
        if pairs != expected and not self.base_report_sha256:
            raise ValueError("局部复校须引用原先已登记的完整校准依据")
        for p in self.ports:
            expected = reference_planes(self.scope, p)
            if any(getattr(p, key) != value for key, value in expected.items()):
                raise ValueError("校准记录的参考面与设备和物理端口不符")
        return self


def reference_planes(scope, port):
    return {"tx_reference_plane": f"{scope.base_station_id}/out/{port.tx}",
            "emulator_input_reference_plane": f"{scope.channel_emulator_id}/in/{port.input_port}",
            "emulator_output_reference_plane": f"{scope.channel_emulator_id}/out/{port.output_port}",
            "dut_reference_plane": f"{scope.dut_id}/in/{port.rx}"}


def _read_approved_file(name, suffix, *, directory=None):
    # 文件目录由实验室管理员在服务端配置。HTTP 接口只有读权限，不接受路径或上传。
    root = directory if directory is not None else os.environ.get("VRT_CALIBRATION_APPROVED_DIR")
    if not root or not Path(root).is_absolute():
        raise ValueError("服务端尚未配置实验室已审核校准原件目录。")
    if Path(name).name != name or "/" in name or chr(92) in name or not name.endswith(suffix):
        raise ValueError("仅可选择已审核目录内的文件名。")
    path = Path(root) / name
    try:
        if path.is_symlink():
            raise ValueError("审核目录内的符号链接不能作校准原件。")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("已审核目录缺少可读取的普通文件。") from exc
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("校准原件必须是普通文件。")
        data = stream.read(2_000_001)
    if not data or len(data) > 2_000_000:
        raise ValueError("现场校准原件为空或超过大小限制。")
    return data


def read_report(filename):
    data = _read_approved_file(filename, ".json")
    evidence = CalibrationEvidence.model_validate_json(data)
    readings = _read_approved_file(evidence.readings_file, ".csv")
    if hashlib.sha256(readings).hexdigest() != evidence.readings_sha256:
        raise ValueError("仪器原始读数文件的摘要与已审核报告不一致。")
    raw = {}
    settings_by_port = {}
    reader = csv.DictReader(io.StringIO(readings.decode("utf-8-sig")))
    fields = reader.fieldnames or []
    if len(set(fields)) != len(fields):
        raise ValueError("仪器原始读数文件含有重复列名。")
    for row in reader:
        key = tuple(int(row[field]) for field in ("tx", "rx", "input_port", "output_port"))
        if key in raw or row["source"] != "physical_instrument_measurement" or row["meter_serial"] != evidence.meter_serial:
            raise ValueError("原始仪器读数存在重复通路、模拟来源或仪器身份不符。")
        values = {k: float(row[k]) for k in ("base_station_output_dbm", "emulator_input_dbm",
                                              "emulator_output_dbm", "dut_input_dbm")}
        port = key[3]
        try:
            setting = float(row["emulator_output_setting_dbm"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"输出口 {port} 缺少校准时设备回读的平均功率设置，不能启动实机。") from exc
        if not math.isfinite(setting):
            raise ValueError(f"输出口 {port} 的平均功率设置回读无效，不能启动实机。")
        if port in settings_by_port and settings_by_port[port] != setting:
            raise ValueError(f"输出口 {port} 的平均功率设置回读在不同通路上不一致。")
        settings_by_port[port] = setting
        values["emulator_output_setting_dbm"] = setting
        if not all(math.isfinite(v) for v in values.values()):
            raise ValueError("原始仪器读数必须为有限值。")
        raw[key] = values
    if set(raw) != {(p.tx, p.rx, p.input_port, p.output_port) for p in evidence.ports}:
        raise ValueError("原始仪器读数未覆盖报告的全部物理接线。")
    for p in evidence.ports:
        values = raw[p.tx, p.rx, p.input_port, p.output_port]
        if values["emulator_input_dbm"] != p.emulator_input.peak_dbm or values["dut_input_dbm"] != p.dut_input.peak_dbm:
            raise ValueError("原始输入端峰值与报告不符。")
        values["tx_cable_loss_db"] = values["base_station_output_dbm"] - values["emulator_input_dbm"]
        values["rx_cable_loss_db"] = values["emulator_output_dbm"] - values["dut_input_dbm"]
        if not all(math.isfinite(v) for v in values.values()) or min(values["tx_cable_loss_db"], values["rx_cable_loss_db"]) < 0:
            raise ValueError("被动电缆两端读数显示增益，请核对参考面与测量原文。")
    return evidence, data, readings, raw


def applicability(db, calibration_id, scope, mapping, *, duration_s=0, scenario_snapshot=None, _retained=None, _ancestors=()):
    result = {"id": str(calibration_id) if calibration_id else None, "scope": scope,
              "applicable": False, "reasons": [], "ports": []}
    reasons = result["reasons"]
    row = db.get(VrtPortCalibration, calibration_id, populate_existing=True) if calibration_id else None
    if row is None:
        reasons.append("请选择已有现场测量原文的逐端口传导校准记录。")
        return result
    try:
        evidence, data, readings, raw = read_report(row.report_file)
        digest = hashlib.sha256(data).hexdigest()
        if data != base64.b64decode(row.evidence_b64) or readings != base64.b64decode(row.readings_b64):
            raise ValueError("已审核原文与登记时不一致。")
    except (OSError, KeyError, TypeError, ValueError, csv.Error) as exc:
        reasons.append(f"传导校准来源核验失败：{exc}")
        return result
    result.update(evidence_sha256=digest, issuer=row.issuer, report_number=evidence.report_number,
                  valid_until=evidence.valid_until.isoformat(), readings_sha256=evidence.readings_sha256,
                  meter_serial=evidence.meter_serial, meter_certificate=evidence.meter_certificate,
                  measured_at=evidence.measured_at.isoformat(), source=evidence.source, required_margin_db=evidence.required_margin_db)
    if row.revoked_at is not None:
        reasons.append(f"传导校准已撤销：{row.revocation_reason}")
    if row.evidence_sha256 != digest:
        reasons.append("传导校准原文与存档摘要不符。")
    now = datetime.now(timezone.utc)
    if not evidence.measured_at <= now < evidence.valid_until:
        reasons.append("当前时间不在传导校准有效期内。")
    elif not math.isfinite(duration_s) or duration_s < 0 or (evidence.valid_until - now).total_seconds() <= duration_s:
        reasons.append("传导校准有效期未覆盖整段播放。")
    expected = evidence.scope.model_dump(mode="json")
    actual = dict(scope)
    from app.models.lab_profile import LabProfile
    from .conducted_maintenance import recalibration_reasons, retained_wiring_matches
    lab_id = scope.get("lab_profile_id")
    lab = db.get(LabProfile, evidence.scope.lab_profile_id) if lab_id == str(evidence.scope.lab_profile_id) else None
    if (_retained and lab and actual.get("topology_id") != expected["topology_id"]
            and retained_wiring_matches(db, lab, expected, actual, mapping, _retained)):
        actual.update(topology_id=expected["topology_id"], topology_sha256=expected["topology_sha256"])
    if evidence.reference_scenario is not None and same_operating_conditions(
            evidence.reference_scenario, expected["scenario_sha256"], scenario_snapshot):
        if scenario_digest(scenario_snapshot) == actual.get("scenario_sha256"):
            actual["scenario_sha256"] = expected["scenario_sha256"]
    labels = {"topology_sha256":"实际接线", "asset_sha256":"工程文件摘要", "tx_power_dbm":"基站功率工作点",
              "center_frequency_hz":"中心频率", "bandwidth_mhz":"带宽", "lab_profile_id":"实验室",
              "topology_id":"接线方案", "base_station_binding_digest":"基站绑定",
              "channel_emulator_binding_digest":"信道仿真器绑定", "direction":"链路方向",
              "base_station_id":"基站", "channel_emulator_id":"信道仿真器", "dut_id":"被测设备"}
    for key in sorted(actual.keys() | expected.keys()):
        if key in actual and key in expected and actual[key] == expected[key]:
            continue
        if actual.get(key) is None:
            reasons.append(f"本次执行缺少{labels.get(key, '场景工作条件')}，尚无法核对校准。")
        elif key == "scenario_sha256" and evidence.reference_scenario is None:
            reasons.append("旧校准原件与当前场景摘要不符，需重新登记经审核的校准依据。")
        else:
            reasons.append(f"校准原件与本次执行的{labels.get(key, '场景工作条件')}不一致。")
    all_pairs = {(p["tx"], p["rx"]) for p in mapping}
    required = all_pairs if _retained is None else _retained
    measured = {(p.tx, p.rx, p.input_port, p.output_port) for p in evidence.ports}
    expected_ports = {tuple(p[k] for k in ("tx", "rx", "input_port", "output_port")) for p in mapping}
    if _retained is not None:
        measured = {p for p in measured if p[:2] in required}
        expected_ports = {p for p in expected_ports if p[:2] in required}
    if not mapping or not measured <= expected_ports or (not evidence.base_report_sha256 and measured != expected_ports):
        reasons.append("传导校准的物理端口映射与本次接线不一致。")
    own = {(p.tx, p.rx) for p in evidence.ports} & required
    remaining = required - own
    if remaining and evidence.base_report_sha256:
        previous = db.query(VrtPortCalibration).filter_by(evidence_sha256=evidence.base_report_sha256).first()
        if previous is None or previous.id in (*_ancestors, row.id) or len(_ancestors) >= 32:
            reasons.append("局部复校缺少可追溯的原校准报告。")
        else:
            prior = applicability(db, previous.id, scope, mapping, duration_s=duration_s,
                                  scenario_snapshot=scenario_snapshot, _retained=remaining,
                                  _ancestors=(*_ancestors, row.id))
            if not prior["applicable"]:
                reasons.extend(prior["reasons"])
            elif prior["required_margin_db"] != evidence.required_margin_db or datetime.fromisoformat(prior["measured_at"]) > evidence.measured_at:
                reasons.append("复校与原报告的安全余量或测量先后不符。")
            else:
                result["ports"].extend(prior["ports"])
                result["valid_until"] = min(evidence.valid_until, datetime.fromisoformat(prior["valid_until"])).isoformat()
                result["source_report_ids"] = [str(previous.id), *prior.get("source_report_ids", [])]
    if lab and all(scope.get(k) for k in ("base_station_id", "channel_emulator_id", "dut_id")):
        used_mapping = [p for p in mapping if (p["tx"], p["rx"]) in own]
        reasons.extend(recalibration_reasons(lab, scope, used_mapping, evidence.measured_at))
    for p in evidence.ports:
        if (p.tx, p.rx) not in own:
            continue
        item = {**p.model_dump(), **raw[p.tx, p.rx, p.input_port, p.output_port]}
        for key in ("emulator_input", "dut_input"):
            reading = getattr(p, key)
            margin = reading.max_safe_input_dbm - reading.peak_dbm - reading.uncertainty_db
            item[key + "_margin_db"] = margin
            if margin < evidence.required_margin_db:
                reasons.append(f"发射端口 {p.tx} 至接收端口 {p.rx} 的{ '仿真器' if key == 'emulator_input' else '被测设备'}输入功率安全余量不足。")
        if evidence.base_report_sha256 or _retained is not None:
            item.update(report_sha256=digest, report_number=evidence.report_number, issuer=evidence.issuer,
                        measured_at=evidence.measured_at.isoformat())
        result["ports"].append(item)
    if evidence.base_report_sha256:
        result["ports"].sort(key=lambda p: (p["tx"], p["rx"]))
        if {(p["tx"], p["rx"]) for p in result["ports"]} != required:
            reasons.append("复校原件未能覆盖本次须核对的全部发收路径。")
        for output in {p["output_port"] for p in result["ports"]}:
            if len({p["emulator_output_setting_dbm"] for p in result["ports"] if p["output_port"] == output}) != 1:
                reasons.append(f"输出口 {output} 的工作点在复校与原报告中不一致。")
    result["applicable"] = not reasons
    return result


def select_applicable(db, calibration_id, scope, mapping, **kwargs):
    """自动带入唯一适用的报告，明确选择的报告始终单独核对。"""
    if calibration_id:
        return applicability(db, calibration_id, scope, mapping, **kwargs)
    candidates = []
    for row in db.query(VrtPortCalibration).filter(VrtPortCalibration.revoked_at.is_(None)):
        try:
            archived = CalibrationEvidence.model_validate_json(base64.b64decode(row.evidence_b64))
        except (TypeError, ValueError):
            continue
        if str(archived.scope.lab_profile_id) == scope.get("lab_profile_id") and str(archived.scope.topology_id) == scope.get("topology_id"):
            candidates.append(applicability(db, row.id, scope, mapping, **kwargs))
    suitable = [candidate for candidate in candidates if candidate["applicable"]]
    if len(suitable) == 1:
        return suitable[0]
    result = applicability(db, None, scope, mapping, **kwargs)
    if suitable:
        result["reasons"] = ["有多份适用的现场校准报告，请选择本次采用的报告。"]
    elif candidates:
        result["reasons"] = list(dict.fromkeys(r for candidate in candidates for r in candidate["reasons"]))
    return result
