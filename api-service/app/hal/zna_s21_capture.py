"""ZNA 在操作员准备好的通道 1 上测一次 S21。出处均为 ZNA 手册 1178.6462.02 第 40 版。"""
import json
import re
import time


MAX_SWEEP_POINTS = 100001  # ZNA 手册第 1727 页。


class SweepStopUnknown(RuntimeError):
    """没有取得完整的停止证据，须人工核对。"""


class SweepCancelled(InterruptedError):
    """取消来自操作员；返回作业层前必须经过停发核对。"""


def capture_s21(query, write, cancelled, *, expected_model=None):
    def check_cancel():
        if cancelled():
            raise SweepCancelled("已取消本次网络分析仪采集")

    def check_errors():
        # 第 1863 页：读出并删除最早的一条；非零或不能辨认均不可采用。
        reply = query("SYST:ERR?").strip()
        if reply.partition(",")[0].strip() not in {"0", "+0"} or "," not in reply:
            raise ValueError(f"网络分析仪错误队列返回 {reply!r}")

    # 第 1086、1864、1867 页：身份串可编辑，同时核对实际方言；不尝试自动切换。
    identity = query("*IDN?").strip()
    fields = [field.strip() for field in identity.split(",")]
    if (len(fields) < 4 or fields[0].upper() not in {"ROHDE&SCHWARZ", "ROHDE-SCHWARZ"}
            or not re.fullmatch(r"ZNA[0-9]+(?:-[A-Za-z0-9.]+)?", fields[1], re.I) or not fields[2]):
        raise SweepStopUnknown("连接设备未返回可识别的 ZNA 型号和序列号，请核对仪器资源并在目标仪器面板确认停发")
    if expected_model and fields[1].split("-")[0].upper() != expected_model.upper():
        raise SweepStopUnknown(f"仪器回读型号 {fields[1]} 与实验室登记的 {expected_model} 不一致，请在目标仪器面板确认停发")
    if query("SYST:LANG?").strip().strip("'\042").upper() != "SCPI":
        raise SweepStopUnknown("请在 ZNA 面板核对停发，并选择原生远程命令模式")
    try:
        # 面板可能已开启射频；即使采集开始前就取消，也必须走停发与回读。
        check_cancel()
        check_errors()
        # 第 1421、1731–1732 页。只接受频率轴，功率/时间扫描不能写成 Hz。
        if query("INIT1:CONT?").strip() not in {"0", "OFF"}:
            raise ValueError("请将通道 1 切到单次扫频")
        if query("SENS1:SWE:TYPE?").strip().upper() not in {"LIN", "LINEAR", "LOG", "LOGARITHMIC"}:
            raise ValueError("请在通道 1 选择线性或对数频率扫频")
        # 第 1717、1727 页；记录设置的点数，避免两条数据同时截断而假装完整。
        if int(query("SENS1:SWE:COUN?")) != 1:
            raise ValueError("请将每次触发的扫频次数设为一次")
        count = int(query("SENS1:SWE:POIN?"))
        if not 1 <= count <= MAX_SWEEP_POINTS:
            raise ValueError("仪器返回的扫频点数无效")
        # 第 1239、1251 页：用目录里明确为 S21 的实测轨迹，并显式选中。
        catalog = query("CALC1:PAR:CAT?").strip().strip("'\042").split(",")
        traces = [name for name, param in zip(catalog[::2], catalog[1::2]) if param.strip().upper() == "S21"]
        if len(catalog) % 2 or len(traces) != 1 or not re.fullmatch(r"[A-Za-z0-9_]{1,64}", traces[0]):
            raise ValueError("请在通道 1 保留一条可识别的 S21 轨迹，名称使用字母、数字或下划线")
        # 第 1480 页：输出开关作用于所有端口，本序列只在人工已准备好专用仪器后测量。
        if query("OUTP?").strip() not in {"1", "ON"}:
            raise ValueError("请核对专用仪器、源功率及接收端保护，在面板准备好射频输出")
        check_errors()
        check_cancel()
        write(f"CALC1:PAR:SEL '{traces[0]}'")
        write("FORM:DATA ASC")  # 第 1415 页，ASCII 测量数据。
        check_errors()
        check_cancel()
        # 第 1071、1822–1823 页：条件是当前状态，事件是自上次读取以来记录的变化。
        def check_hardware():
            for command in ("STAT:QUES:INT:HARD:COND?", "STAT:QUES:INT:HARD:EVEN?"):
                flags = int(query(command))
                if flags:
                    raise ValueError(f"网络分析仪报告硬件异常（{command} = {flags}），请核对参考锁、输出电平和过载保护")

        check_hardware()
        # 第 1085 页及 §8.1.1.3：先读清旧完成位；使用 *OPC 置位和独立状态查询，
        # 避免长扫频留下迟到的 *OPC? 应答，等待期间仍可取消。
        previous = int(query("*ESR?"))
        if previous & 0x3c:
            raise ValueError(f"扫频前仪器事件状态报告错误（{previous}）")
        write("INIT1:IMM;*OPC")
        deadline = time.monotonic() + 300  # 工作台一次测量最多等待五分钟。
        while True:
            check_cancel()
            event = int(query("*ESR?"))
            if not 0 <= event <= 255 or event & 0x3c:
                raise ValueError(f"扫频期间仪器事件状态报告错误（{event}）")
            if event & 1:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("五分钟内未确认本次扫频完成")
            time.sleep(0.1)
        check_errors()
        check_cancel()
        axis = query("CALC1:DATA:STIM?")  # 第 1102 页。
        pairs = query("CALC1:DATA? SDAT")  # 第 1095–1096 页，实部、虚部交替。
        check_hardware()
        if query("OUTP?").strip() not in {"1", "ON"}:
            raise ValueError("扫频结束时射频已关闭，本次读数不保存")
        check_errors()
        if len(axis.split(",")) != count or len(pairs.split(",")) != 2 * count:
            raise ValueError("仪器实测数据与设置的扫频点数不一致")
        check_cancel()
        return identity, json.dumps(dict(frequency_hz_reply=axis, s21_sdata_reply=pairs)).encode()
    finally:
        # 第 1424、1480 页：STOP 只停扫描，OUTP OFF 关闭所有端口；两者分别尽力执行。
        problems = []
        for command in ("INIT1:STOP", "OUTP OFF"):
            try:
                write(command)
            except Exception as exc:
                problems.append(f"{command}: {exc}")
        try:
            if query("*OPC?").strip() not in {"1", "+1"} or query("OUTP?").strip() not in {"0", "OFF"}:
                problems.append("缺少操作完成或射频关闭的回读")
            check_errors()
        except Exception as exc:
            problems.append(str(exc))
        if problems:
            raise SweepStopUnknown("停止状态待核对，请检查仪器面板：" + "，".join(problems))
