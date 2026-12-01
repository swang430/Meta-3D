"""读取逐频的正向传输。保留有符号增益和相位；无相位或零幅度不补零。"""
import csv
import io
import math
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
UNITS = {"hz": 1, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}


def _number(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("频点和幅相必须是有限数值")
    return value


def _touchstone(lines):
    """IBIS Touchstone 2.0 第 2 章（Version 1.0 两端口顺序 S11 S21 S12 S22）。"""
    # 仅接收明确声明单位和格式的 1.x 正向传输，每个频点一行。
    options = next(lines, "").lower().split()
    if len(options) != 6 or options[0] != "#" or options[1] not in UNITS or options[2] != "s" or options[3] not in {"db", "ma", "ri"} or options[4] != "r":
        raise ValueError("请选择两端口 S 参数文件，首行须明确单位、DB/MA/RI 和参考阻抗")
    if _number(options[5]) <= 0:
        raise ValueError("文件参考阻抗须为正数")
    for line in lines:
        tokens = line.split()
        if len(tokens) != 9:
            raise ValueError("每个频点应有四对 S 参数；不接受噪声数据和截断行")
        values = [_number(t) for t in tokens]
        first, second = values[3:5]
        if options[3] == "db":
            gain, phase = first, second
        else:
            magnitude = math.hypot(first, second) if options[3] == "ri" else first
            if magnitude < 0:
                raise ValueError("幅度不能为负数")
            gain = 20 * math.log10(magnitude) if magnitude else None
            phase = (math.degrees(math.atan2(second, first)) if options[3] == "ri" else second) if magnitude else None
        yield values[0] * UNITS[options[1]], gain, phase


def _csv_sweep(text):
    reader = csv.reader(io.StringIO(text), strict=True)
    header = next(reader, [])
    if header not in (["frequency_hz", "s21_db"], ["frequency_hz", "s21_db", "phase_deg"]):
        raise ValueError("CSV 表头应为 frequency_hz,s21_db，可另加 phase_deg")
    for row in reader:
        if not row:
            continue
        if len(row) != len(header):
            raise ValueError("扫频数据列数与表头不一致")
        yield _number(row[0]), _number(row[1]), _number(row[2]) if len(row) == 3 and row[2].strip() else None


def read_s21(filename: str, raw: bytes) -> list[dict]:
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("请提供不超过 2 MiB 的原始扫频文件")
    text = raw.decode("utf-8-sig")
    suffix = Path(filename).suffix.lower()
    if suffix == ".s2p":
        lines = (line.split("!", 1)[0].strip() for line in text.splitlines())
        data = _touchstone(line for line in lines if line)
    elif suffix == ".csv":
        data = _csv_sweep(text)
    else:
        raise ValueError("支持双端口 .s2p 文件和带明确频率单位的 .csv 文件")
    rows = []
    previous = 0.0
    try:
        for frequency, gain, phase in data:
            if not math.isfinite(frequency) or frequency <= previous:
                raise ValueError("实际频点须为正数且严格递增")
            if gain is not None and not math.isfinite(gain):
                raise ValueError("幅度超出有限数值范围")
            rows.append(dict(frequency_hz=frequency, gain_db=gain, phase_deg=phase))
            previous = frequency
    except csv.Error as exc:
        raise ValueError("CSV 文件无法逐行读取") from exc
    if not rows:
        raise ValueError("文件中没有实测频点")
    return rows


def compare_sweeps(before, after):
    old = {row["frequency_hz"]: row for row in before}
    delta = []
    for row in after:
        frequency = row["frequency_hz"]
        if frequency not in old:
            continue
        a, b = old[frequency], row
        gain = None if a["gain_db"] is None or b["gain_db"] is None else b["gain_db"] - a["gain_db"]
        phase = None if a["phase_deg"] is None or b["phase_deg"] is None else math.remainder(b["phase_deg"] - a["phase_deg"], 360)
        delta.append(dict(frequency_hz=frequency, gain_change_db=gain, phase_change_deg=phase))
    return delta
