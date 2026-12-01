"""读取逐频的正向传输。保留有符号增益和相位；无相位或零幅度不补零。"""
import csv
import io
import json
import math
import re
from decimal import Decimal, DecimalException
from pathlib import Path

from app.hal.zna_s21_capture import MAX_SWEEP_POINTS

MAX_BYTES = 2 * 1024 * 1024
HZ_EXPONENT = {"hz": 0, "khz": 3, "mhz": 6, "ghz": 9}


def _number(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("频点和幅相必须是有限数值")
    return value


FREQUENCY_PATTERN = r"^[+]?0*(?:[1-9][0-9]*(?:\.[0-9]*)?|\.0*[1-9][0-9]*)(?:[eE][+-]?[0-9]+)?$"


def parse_frequency(token: str, unit_exponent=0):
    token = token.strip()
    if not re.fullmatch(FREQUENCY_PATTERN, token):
        raise ValueError("频点应为正十进制数，可使用科学计数法")
    try:
        value = Decimal(token)
        if value <= 0:
            raise ValueError("实测频点须大于零")
        sign, digits, exponent = value.as_tuple()
        return Decimal((sign, digits, exponent + unit_exponent))
    except (DecimalException, OverflowError) as exc:
        raise ValueError("频点超出可读范围") from exc


def _archived_frequency(token, unit_exponent=0):
    # 旧版允许数字间的下划线等 float 接受的写法；只用浮点解析检查旧语法。
    _number(token)
    return parse_frequency(str(Decimal(token)), unit_exponent)


def frequency_text(frequency):
    """接口和存档都保留原始十进制精度；极端指数避免展开成长字符串。"""
    if abs(frequency.adjusted()) > 32:
        return str(frequency)
    text = format(frequency, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _touchstone(lines, frequency_reader):
    """IBIS Touchstone 2.0 第 2 章（Version 1.0 两端口顺序 S11 S21 S12 S22）。"""
    # 仅接收明确声明单位和格式的 1.x 正向传输，每个频点一行。
    options = next(lines, "").lower().split()
    if len(options) != 6 or options[0] != "#" or options[1] not in HZ_EXPONENT or options[2] != "s" or options[3] not in {"db", "ma", "ri"} or options[4] != "r":
        raise ValueError("请选择两端口 S 参数文件，首行须明确单位、DB/MA/RI 和参考阻抗")
    if _number(options[5]) <= 0:
        raise ValueError("文件参考阻抗须为正数")
    for line in lines:
        tokens = line.split()
        if len(tokens) != 9:
            raise ValueError("每个频点应有四对 S 参数；不接受噪声数据和截断行")
        values = [_number(t) for t in tokens[1:]]
        first, second = values[2:4]
        if options[3] == "db":
            gain, phase = first, second
        else:
            magnitude = math.hypot(first, second) if options[3] == "ri" else first
            if magnitude < 0:
                raise ValueError("幅度不能为负数")
            gain = 20 * math.log10(magnitude) if magnitude else None
            phase = (math.degrees(math.atan2(second, first)) if options[3] == "ri" else second) if magnitude else None
        frequency_hz = frequency_reader(tokens[0], HZ_EXPONENT[options[1]])
        yield frequency_hz, gain, phase


def _csv_sweep(text, frequency_reader):
    reader = csv.reader(io.StringIO(text), strict=True)
    header = next(reader, [])
    if header not in (["frequency_hz", "s21_db"], ["frequency_hz", "s21_db", "phase_deg"]):
        raise ValueError("CSV 表头应为 frequency_hz,s21_db，可另加 phase_deg")
    for row in reader:
        if not row:
            continue
        if len(row) != len(header):
            raise ValueError("扫频数据列数与表头不一致")
        yield frequency_reader(row[0]), _number(row[1]), _number(row[2]) if len(row) == 3 and row[2].strip() else None


def _zna_sweep(text):
    """ZNA User Manual 1178.6462.02-40，第 1095–1096、1102 页：频率扫频轴和 SDATa 实虚部。"""
    replies = json.loads(text)
    if not isinstance(replies, dict) or not all(
        isinstance(replies.get(key), str) for key in ("frequency_hz_reply", "s21_sdata_reply")
    ):
        raise ValueError("缺少网络分析仪的实际频点或复数读数")
    axis = replies["frequency_hz_reply"].split(",")
    pairs = replies["s21_sdata_reply"].split(",")
    if len(axis) > MAX_SWEEP_POINTS:
        raise ValueError("仪器原件超出支持的扫频点数")
    if len(pairs) != 2 * len(axis):
        raise ValueError("实际频点和复数读数数量不匹配，请重新采集")
    for index, frequency in enumerate(axis):
        real, imag = map(_number, pairs[2 * index:2 * index + 2])
        magnitude = math.hypot(real, imag)
        gain = 20 * math.log10(magnitude) if magnitude else None
        phase = math.degrees(math.atan2(imag, real)) if magnitude else None
        yield parse_frequency(frequency), gain, phase


def read_s21(filename: str, raw: bytes, *, legacy=False) -> list[dict]:
    # 工作台生成的原件按仪器点数核对。用户上传的 CSV、Touchstone 保留字节上限。
    direct = filename.lower().endswith(".zna.json")
    if not direct and (not raw or len(raw) > MAX_BYTES):
        raise ValueError("请提供不超过 2 MiB 的原始扫频文件")
    text = raw.decode("utf-8-sig")
    frequency_reader = _archived_frequency if legacy else parse_frequency
    suffix = Path(filename).suffix.lower()
    if suffix == ".s2p":
        lines = (line.split("!", 1)[0].strip() for line in text.splitlines())
        data = _touchstone((line for line in lines if line), frequency_reader)
    elif direct:
        data = _zna_sweep(text)
    elif suffix == ".csv":
        data = _csv_sweep(text, frequency_reader)
    else:
        raise ValueError("支持双端口 .s2p 文件和带明确频率单位的 .csv 文件")
    rows = []
    previous = 0
    try:
        for frequency, gain, phase in data:
            if frequency <= previous:
                raise ValueError("实际频点须为正数且严格递增")
            if gain is not None and not math.isfinite(gain):
                raise ValueError("幅度超出有限数值范围")
            rows.append(dict(frequency_hz=frequency, gain_db=gain, phase_deg=phase))
            previous = frequency
    except (DecimalException, OverflowError) as exc:
        raise ValueError("频点超出可读范围") from exc
    except csv.Error as exc:
        raise ValueError("CSV 文件无法逐行读取") from exc
    if not rows:
        raise ValueError("文件中没有实测频点")
    return rows


def compare_sweeps(before, after, target=None):
    old = {row["frequency_hz"]: row for row in before}
    delta = []
    for row in after:
        frequency = row["frequency_hz"]
        if (target is not None and frequency != target) or frequency not in old:
            continue
        a, b = old[frequency], row
        gain = None if a["gain_db"] is None or b["gain_db"] is None else b["gain_db"] - a["gain_db"]
        phase = None if a["phase_deg"] is None or b["phase_deg"] is None else math.remainder(b["phase_deg"] - a["phase_deg"], 360)
        delta.append(dict(frequency_hz=frequency, gain_change_db=gain, phase_change_deg=phase))
    return delta
