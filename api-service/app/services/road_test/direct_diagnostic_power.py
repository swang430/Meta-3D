"""仅供已登记的 B41 双路直连诊断。端口推算值不作保护凭据。"""
import csv
import hashlib
import io
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

from .port_calibration import _read_approved_file


def read_evidence(name, suffix):
    directory = os.environ.get("VRT_DIAGNOSTIC_POWER_DIR") or (
        Path.home() / "Library/Application Support/Meta-3D/diagnostic-power")
    return _read_approved_file(name, suffix, directory=directory)


def direct_power(scope, mapping, duration_s):
    key = {k: int(v) if type(v) is float and v.is_integer() else v for k,v in scope.items()}
    digest = hashlib.sha256(json.dumps(key, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":")).encode()).hexdigest()
    name = f"b41-direct-{digest}.csv"
    blocked = {"method": "direct_peak_bounds", "applicable": False, "reasons": [], "estimates": []}
    expected = {(t, r, t, r) for t in (1, 2) for r in (1, 2)}
    if (scope.get("lte_rs_epre_dbm") is None or len(mapping) != 4 or
            {tuple(p.get(k) for k in ("tx","rx","input_port","output_port")) for p in mapping} != expected):
        return {**blocked, "reasons": ["现场记录仅适用于两路按编号直连的 LTE 诊断。"]}
    try:
        data = read_evidence(name, ".csv")
    except ValueError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            return {**blocked, "record_missing": True, "reasons": ["未找到与本次接线和工作点匹配的端口功率依据；不能开小区。"]}
        return {**blocked, "reasons": [f"无法核验本次工作点的端口功率依据：{exc}"]}
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), strict=True)
        rows = list(reader)
        if (len(rows) != 2 or set(r["port"] for r in rows) != {"1", "2"}
                or len(set(reader.fieldnames)) != len(reader.fieldnames)
                or any(None in r or r["scope_sha256"] != digest or not (r.get("meter") or "").strip() for r in rows)):
            raise ValueError("端口、仪器或工作点不符")
        if any(rows[0][k] != rows[1][k] for k in ("meter","measured_at","valid_until")):
            raise ValueError("两口不属同一组测量记录")
        now = datetime.now(timezone.utc)
        start, end = (datetime.fromisoformat(rows[0][k]) for k in ("measured_at","valid_until"))
        if not start <= now or not (end-now).total_seconds() > duration_s >= 0:
            raise ValueError("测量或有效时间不覆盖此次执行")
    except (KeyError, TypeError, ValueError, csv.Error) as exc:
        return {**blocked, "reasons": [f"工作点保护表无效：{exc}"]}
    reasons, estimates = blocked["reasons"], blocked["estimates"]
    ports = {}
    for r in sorted(rows, key=lambda item: item["port"]):
        p = int(r["port"])

        def number(key, label, minimum=None):
            try:
                v = float(r[key])
                if not math.isfinite(v) or (minimum is not None and v < minimum):
                    raise ValueError
                return v
            except (KeyError, ValueError, TypeError):
                reasons.append(f"第 {p} 路：缺少有效的{label}。")

        out = number("output_peak_dbm","输出实测峰值")
        loss = number("measured_loss_db","实测线损", 0)
        if out is not None and loss is not None:
            estimates.append(dict(port=p, output_peak_dbm=out, measured_loss_db=loss,
                                  estimated_rx_peak_dbm=out-loss, provenance="derived_not_measured",
                                  meter=r["meter"], measured_at=r["measured_at"]))
        margin = number("margin_db","规定安全余量",0)
        if margin == 0:
            reasons.append(f"第 {p} 路：规定安全余量必须大于零。")
        src = number("input_bound_dbm","首次开小区前可保证的 F64 输入峰值上界")
        limit = number("input_limit_dbm","F64 单口允许输入峰值")
        ui = number("input_uncertainty_db","输入端不确定度",0)
        # 同工况实测时已留存设定时，可冻结并在启用前比对；没有这份记录时，
        # 不能把今天才读到的设定倒填成测量时设定。替代证据是独立保守上界。
        prior_setting = None
        matched_measurement = bool((r.get("measured_setting_source") or "").strip() and
                                   (r.get("measured_setting_dbm") or "").strip())
        if matched_measurement:
            prior_setting = number("measured_setting_dbm","测峰值时留存的输出设定")
            rx = out  # 直连无源线缆保护不计任何单频衰减；不确定度须覆盖连接和测量。
            if (r.get("rx_bound_dbm") or "").strip():
                other = number("rx_bound_dbm","已登记的保守峰值上界")
                rx = max(other,out) if None not in (other,out) else None
        else:
            rx = number("rx_bound_dbm","保守峰值上界（或提供测量时留存的匹配输出设定）")
        dut = number("dut_limit_dbm","终端单口允许峰值")
        uo = number("output_uncertainty_db","输出端不确定度",0)
        for key, label in (("input_bound_source","输入峰值上界"),("input_limit_source","F64 单口上限"),
                           ("rx_bound_source","终端输入保守上界"),("dut_limit_source","终端单口上限")):
            if key == "rx_bound_source" and matched_measurement:
                continue
            if not (r.get(key) or "").strip():
                reasons.append(f"第 {p} 路：缺少{label}依据。")
        if None not in (src,ui,margin,limit) and src+ui+margin > limit:
            reasons.append(f"第 {p} 路：F64 输入保护余量不足。")
        if None not in (rx,out,uo,margin,dut) and max(rx,out)+uo+margin > dut:
            reasons.append(f"第 {p} 路：终端输入保护余量不足。")
        ports[p] = dict(src=src,limit=limit,ui=ui,out=out,margin=margin,prior_setting=prior_setting)
    if ports[1]["margin"] != ports[2]["margin"]:
        reasons.append("两路规定安全余量不一致。")
    if reasons:
        left, right = "第 1 路：", "第 2 路："
        paired = {r.removeprefix(left) for r in reasons if r.startswith(left)
                  and right+r.removeprefix(left) in reasons}
        blocked["reasons"] = [("两路："+r.removeprefix(left)
                               if r.startswith(left) and r.removeprefix(left) in paired else r)
                              for r in reasons if not (r.startswith(right) and r.removeprefix(right) in paired)]
        return blocked
    return {**blocked, "applicable":True, "scope":scope, "file":name,
            "evidence_sha256":hashlib.sha256(data).hexdigest(), "valid_until":end.isoformat(),
            "required_margin_db":ports[1]["margin"], "ports":[
                {**path, "emulator_input":{"max_safe_input_dbm":ports[path["input_port"]]["limit"],
                                         "uncertainty_db":ports[path["input_port"]]["ui"],
                                         "peak_bound_dbm":ports[path["input_port"]]["src"]},
                 "emulator_output_dbm":ports[path["output_port"]]["out"],
                 "verified_measurement_setting_dbm":ports[path["output_port"]]["prior_setting"]} for path in mapping]}
