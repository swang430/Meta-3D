"""解析 EMQuest 输出校准 CSV 原件。

只采用输出表中的外部增益（External Gain），保留原件中的符号、单位、端口、极化提示和频点。
内部增益、总增益、相对增益、参考增益及相位仅作为原件说明解析，绝不填入逐路外部增益，
也不得据此生成相位校准。缺少必需数据段或列时明确指出文件名与缺失项。
"""
from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any


def canonical_freq_key(freq: float | int | str | Decimal) -> str:
    """不丢精度的规范十进制频点键，避免 float :g 六位有效数字截断覆盖不同频点。"""
    try:
        dec = freq if isinstance(freq, Decimal) else Decimal(str(freq).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"非法频点数值：{freq!r}") from exc
    if not dec.is_finite() or dec <= 0:
        raise ValueError(f"频点必须为正有限数值：{freq!r}")
    normalized = format(dec.normalize(), "f")
    return normalized.rstrip("0").rstrip(".") if "." in normalized else normalized

MAX_OUTPUT_CSV_BYTES = 5 * 1024 * 1024
MAX_AUXILIARY_BYTES = 20 * 1024 * 1024

_REQUIRED_SECTION = "external gain"
_AUXILIARY_SECTIONS = {
    "total gain": "total_gain",
    "internal gain": "internal_gain",
    "reference gain": "reference_gain",
    "relative gain": "relative_gain",
    "total phase": "total_phase",
    "reference phase": "reference_phase",
    "relative phase": "relative_phase",
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def _parse_finite(raw: str, *, filename: str, field_desc: str) -> float:
    token = (raw or "").strip()
    if not token:
        raise ValueError(f"文件 {filename} 缺少数值：{field_desc}")
    try:
        val = float(token)
    except ValueError as exc:
        raise ValueError(f"文件 {filename} 的 {field_desc} 不是有效数字：{token!r}") from exc
    if not math.isfinite(val):
        raise ValueError(f"文件 {filename} 的 {field_desc} 超出有限数值范围")
    return val


def _parse_port(raw: str, *, filename: str, section_name: str) -> int:
    token = (raw or "").strip()
    if not re.fullmatch(r"[0-9]+", token):
        raise ValueError(f"文件 {filename} 的 {section_name} 数据段端口列头不是正整数：{token!r}")
    port = int(token)
    if port <= 0:
        raise ValueError(f"文件 {filename} 的 {section_name} 数据段端口号必须大于零：{port}")
    return port


def _infer_polarization_hint(filename: str, header_filename: str | None) -> str | None:
    """仅从文件名提取极化提示（供界面预填，最终由工程师核对确认）。"""
    for candidate in (filename, header_filename or ""):
        base = candidate.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if re.search(r"(^|[^a-zA-Z])(\d+v|v\d*|pol[_ -]?v|vertical)([^a-zA-Z]|$)", base, re.IGNORECASE):
            return "V"
        if re.search(r"(^|[^a-zA-Z])(\d+h|h\d*|pol[_ -]?h|horizontal)([^a-zA-Z]|$)", base, re.IGNORECASE):
            return "H"
    return None


def _parse_header_block(cell: str) -> dict[str, Any]:
    info: dict[str, Any] = {
        "file_name_in_header": None,
        "test_method": None,
        "test_start_time_raw": None,
        "test_end_time_raw": None,
        "comments": None,
        "raw_lines": [],
    }
    lines = [line.rstrip("\r") for line in cell.splitlines()]
    info["raw_lines"] = [line for line in lines if line.strip()]
    key_map = {
        "file name": "file_name_in_header",
        "test method": "test_method",
        "test start time": "test_start_time_raw",
        "test end time": "test_end_time_raw",
        "comments": "comments",
    }
    for line in lines:
        if ":" not in line:
            continue
        left, right = line.split(":", 1)
        mapped = key_map.get(_norm(left))
        if mapped:
            val = right.strip()
            info[mapped] = val if val else None
    return info


def parse_emquest_timestamp(raw: str | None, *, tz_offset_minutes: int | None = None) -> tuple[datetime | None, bool]:
    """解析 EMQuest 原件中的测量时间，返回 (带时区时间, 原文是否自带时区)。"""
    if not raw or not raw.strip():
        return None, False
    text = raw.strip()
    # 先尝试 ISO 8601（带时区或不带时区）
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc), True
        if tz_offset_minutes is not None:
            from datetime import timedelta

            tz = timezone(timedelta(minutes=tz_offset_minutes))
            return dt.replace(tzinfo=tz).astimezone(timezone.utc), False
        return None, False
    except ValueError:
        pass
    # 再尝试 EMQuest 常见格式：2025/04/10 19:33:16 或 2025-04-10 19:33:16
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(text, fmt)
            if tz_offset_minutes is not None:
                from datetime import timedelta

                tz = timezone(timedelta(minutes=tz_offset_minutes))
                return dt.replace(tzinfo=tz).astimezone(timezone.utc), False
            return None, False
        except ValueError:
            continue
    return None, False


def _row_is_blank(row: list[str]) -> bool:
    return all(not (cell or "").strip() for cell in row)


def _trim_trailing_blanks(row: list[str]) -> list[str]:
    end = len(row)
    while end > 0 and not (row[end - 1] or "").strip():
        end -= 1
    return row[:end]


def _parse_port_matrix_section(
    section_title: str,
    rows: list[list[str]],
    *,
    filename: str,
    expected_value_unit: str | None,
) -> dict[str, Any]:
    if len(rows) < 3:
        raise ValueError(
            f"文件 {filename} 的 {section_title} 数据段缺少列头或实测数据行（至少需要端口行、单位行和数据行）"
        )
    port_row = _trim_trailing_blanks(rows[0])
    unit_row = _trim_trailing_blanks(rows[1])
    if len(port_row) < 3 or _norm(port_row[1]) != "output port":
        raise ValueError(
            f"文件 {filename} 的 {section_title} 数据段缺少必需列头 'Output Port'"
        )
    ports: list[int] = []
    seen_ports: set[int] = set()
    for cell in port_row[2:]:
        port = _parse_port(cell, filename=filename, section_name=section_title)
        if port in seen_ports:
            raise ValueError(f"文件 {filename} 的 {section_title} 数据段存在重复输出端口 {port}")
        seen_ports.add(port)
        ports.append(port)

    if len(unit_row) < 2 + len(ports):
        raise ValueError(
            f"文件 {filename} 的 {section_title} 数据段缺少必需的频率或数值单位列头"
        )
    freq_header = _norm(unit_row[1])
    if freq_header != "frequency (mhz)":
        raise ValueError(
            f"文件 {filename} 的 {section_title} 数据段缺少必需列头 'Frequency (MHz)'，实际为 {unit_row[1]!r}"
        )
    if expected_value_unit is not None:
        for idx, port in enumerate(ports):
            col_unit = _norm(unit_row[2 + idx])
            if col_unit != expected_value_unit:
                raise ValueError(
                    f"文件 {filename} 的 {section_title} 数据段端口 {port} 缺少必需列头 'Gain (dB)'，实际为 {unit_row[2 + idx]!r}"
                )

    frequencies: list[float] = []
    seen_freqs: set[float] = set()
    values_by_port: dict[str, dict[str, float]] = {str(p): {} for p in ports}
    for row_idx, raw_row in enumerate(rows[2:], start=1):
        trimmed = _trim_trailing_blanks(raw_row)
        if not trimmed:
            continue
        if len(trimmed) < 2 + len(ports):
            raise ValueError(
                f"文件 {filename} 的 {section_title} 数据段第 {row_idx} 行缺少部分端口数值（期望 {len(ports)} 个端口）"
            )
        freq = _parse_finite(trimmed[1], filename=filename, field_desc=f"{section_title} 第 {row_idx} 行频率")
        if freq <= 0:
            raise ValueError(f"文件 {filename} 的 {section_title} 数据段第 {row_idx} 行频率必须大于零")
        if freq in seen_freqs:
            raise ValueError(f"文件 {filename} 的 {section_title} 数据段存在重复频点 {freq} MHz")
        seen_freqs.add(freq)
        frequencies.append(freq)
        freq_key = canonical_freq_key(trimmed[1])
        for idx, port in enumerate(ports):
            val = _parse_finite(
                trimmed[2 + idx],
                filename=filename,
                field_desc=f"{section_title} 频点 {freq_key} MHz 端口 {port}",
            )
            values_by_port[str(port)][freq_key] = val

    if not frequencies:
        raise ValueError(f"文件 {filename} 的 {section_title} 数据段没有实测频点数据")

    return {
        "section": section_title,
        "ports": ports,
        "frequencies_mhz": frequencies,
        "unit": "dB" if expected_value_unit == "gain (db)" else unit_row[2].strip(),
        "values": values_by_port,
    }


def _parse_scalar_section(section_title: str, rows: list[list[str]], *, filename: str) -> dict[str, Any]:
    """解析 Reference Gain / Reference Phase 等合成参考段（仅供解释原件，绝不作逐路增益）。"""
    out: dict[str, float] = {}
    for raw_row in rows[1:]:
        trimmed = _trim_trailing_blanks(raw_row)
        if len(trimmed) >= 3:
            try:
                freq = float(trimmed[1].strip())
                val = float(trimmed[2].strip())
                if math.isfinite(freq) and math.isfinite(val):
                    out[f"{freq:g}"] = val
            except ValueError:
                continue
    return {"section": section_title, "values_by_freq_mhz": out}


def parse_emquest_output_csv(
    filename: str,
    raw: bytes,
    *,
    tz_offset_minutes: int | None = None,
) -> dict[str, Any]:
    """解析 EMQuest 输出校准 CSV，仅提取 External Gain 供采用核对，其余段仅作原件说明。"""
    if not raw or len(raw) > MAX_OUTPUT_CSV_BYTES:
        raise ValueError(f"文件 {filename} 为空或超过 5 MiB 限制")

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise ValueError(f"文件 {filename} 无法按文本 CSV 解码，请确认导入的是 EMQuest 导出的 CSV 文件") from exc

    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise ValueError(f"文件 {filename} CSV 格式损坏：{exc}") from exc

    if not rows:
        raise ValueError(f"文件 {filename} 没有任何数据行")

    header_info: dict[str, Any] = {
        "file_name_in_header": None,
        "test_method": None,
        "test_start_time_raw": None,
        "test_end_time_raw": None,
        "comments": None,
        "raw_lines": [],
    }
    start_idx = 0
    if rows[0] and "Test Method:" in rows[0][0]:
        header_info = _parse_header_block(rows[0][0])
        start_idx = 1

    test_method = header_info.get("test_method") or ""
    if test_method and "input calibration" in test_method.lower():
        raise ValueError(
            f"文件 {filename} 的测试方法为 '{test_method}'（输入校准），不能当作输出校准外部增益表导入；请作为关联的输入校准资料上传"
        )
    if test_method and "vector response" in test_method.lower():
        raise ValueError(
            f"文件 {filename} 的测试方法为 '{test_method}'（矢量响应/环回线），不能当作输出校准外部增益表导入；请作为关联的环回线或参考件资料上传"
        )

    # 跳过 DataType 行与空行，按段分组
    sections: list[tuple[str, list[list[str]]]] = []
    current_name: str | None = None
    current_rows: list[list[str]] = []

    for row in rows[start_idx:]:
        if _row_is_blank(row):
            if current_name is not None:
                sections.append((current_name, current_rows))
                current_name = None
                current_rows = []
            continue
        first = (row[0] or "").strip()
        if current_name is None:
            if _norm(first) in ("datatype", "data type"):
                continue
            if not first:
                continue
            current_name = first
            current_rows = [row]
        else:
            current_rows.append(row)

    if current_name is not None:
        sections.append((current_name, current_rows))

    external_gain: dict[str, Any] | None = None
    auxiliary: dict[str, Any] = {}
    found_section_names: list[str] = []

    for title, sec_rows in sections:
        found_section_names.append(title)
        norm_title = _norm(title)
        if norm_title == _REQUIRED_SECTION:
            if external_gain is not None:
                raise ValueError(f"文件 {filename} 包含重复的 'External Gain' 数据段")
            external_gain = _parse_port_matrix_section(
                title,
                sec_rows,
                filename=filename,
                expected_value_unit="gain (db)",
            )
        elif norm_title in _AUXILIARY_SECTIONS:
            key = _AUXILIARY_SECTIONS[norm_title]
            if norm_title in ("reference gain", "reference phase"):
                auxiliary[key] = _parse_scalar_section(title, sec_rows, filename=filename)
            else:
                try:
                    auxiliary[key] = _parse_port_matrix_section(
                        title,
                        sec_rows,
                        filename=filename,
                        expected_value_unit=None,
                    )
                except ValueError:
                    # 辅助段仅作原件解释，格式略有差异时记录摘要而不阻断，但绝不用于外部增益
                    auxiliary[key] = {"section": title, "unparsed_row_count": len(sec_rows)}

    if external_gain is None:
        available = "、".join(found_section_names) if found_section_names else "无"
        raise ValueError(
            f"文件 {filename} 缺少必需的 'External Gain'（外部增益）数据段（当前仅检测到：{available}）；"
            "不得使用总增益、内部增益、参考增益或相对增益代替外部增益"
        )

    # 仅做原件内部一致性核对提示（Internal Gain + External Gain ?= Total Gain），不影响原值
    consistency_notes: list[str] = []
    tot = auxiliary.get("total_gain")
    intr = auxiliary.get("internal_gain")
    if isinstance(tot, dict) and isinstance(intr, dict) and "values" in tot and "values" in intr:
        max_diff = 0.0
        checked = 0
        for port_str, freq_map in external_gain["values"].items():
            for freq_key, ext_val in freq_map.items():
                t_val = tot["values"].get(port_str, {}).get(freq_key)
                i_val = intr["values"].get(port_str, {}).get(freq_key)
                if t_val is not None and i_val is not None:
                    diff = abs((i_val + ext_val) - t_val)
                    max_diff = max(max_diff, diff)
                    checked += 1
        if checked > 0:
            consistency_notes.append(
                f"原件三段复算核对（Internal Gain + External Gain = Total Gain）：共核对 {checked} 点，最大差值 {max_diff:.6f} dB"
            )

    end_dt, end_has_tz = parse_emquest_timestamp(
        header_info.get("test_end_time_raw"),
        tz_offset_minutes=tz_offset_minutes,
    )
    start_dt, start_has_tz = parse_emquest_timestamp(
        header_info.get("test_start_time_raw"),
        tz_offset_minutes=tz_offset_minutes,
    )
    measured_at = end_dt or start_dt
    header_time_has_tz = end_has_tz if end_dt is not None else start_has_tz

    pol_hint = _infer_polarization_hint(filename, header_info.get("file_name_in_header"))
    external_gain["polarization_hint"] = pol_hint

    return {
        "header": header_info,
        "polarization_hint": pol_hint,
        "measured_at": measured_at,
        "header_time_has_tz": header_time_has_tz,
        "external_gain": external_gain,
        "auxiliary_sections": auxiliary,
        "consistency_notes": consistency_notes,
        "found_sections": found_section_names,
    }
