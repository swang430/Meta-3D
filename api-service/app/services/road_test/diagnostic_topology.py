"""核对所选接线图的仪器与实际绑定，不把图内节点编号当成仪器连接编号。"""
import math
from uuid import UUID

from app.models.instrument import InstrumentModel
from app.schemas.road_test.topology import BaseStationDevice


def check_device(db, device, bound, label, frequency_mhz):
    reasons = []
    manifest = bound.manifest
    model = db.get(InstrumentModel, UUID(bound.instrument_model_id)) if bound.instrument_model_id else None
    # 型号字段可带厂商，但不按前缀、子串、端口数或任意设备昵称猜测。
    names = {manifest.model_name, f"{manifest.vendor} {manifest.model_name}"} if manifest else set()
    if manifest and manifest.adapter_id == "propsim_f64":
        names.update(("F64", "Keysight F64"))
    if manifest and manifest.adapter_id == "cmw500":
        names.add("R&S CMW500")
    if model:
        names.update([model.model, model.full_name, f"{model.vendor} {model.model}"])

    def normalized(name):
        return " ".join(name.casefold().split())

    if not device.model.strip() or normalized(device.model) not in {normalized(n) for n in names if n}:
        reasons.append(f"所选拓扑的{label}型号与实际绑定无法匹配。")

    transport = bound.expected_transport
    if transport is not None and not isinstance(transport, dict):
        transport = transport.model_dump()
    transport = transport or {}
    if device.ip_address and device.ip_address.strip().casefold() != str(transport.get("host") or "").strip().casefold():
        reasons.append(f"所选拓扑的{label}控制地址与实际绑定无法匹配。")
    if device.control_port is not None and device.control_port != transport.get("port"):
        reasons.append(f"所选拓扑的{label}控制端口与实际绑定无法匹配。")

    # 拓扑目前仅基站有频率范围。拓扑和当前绑定型号同时声明时两者都须成立。
    ranges = []
    if isinstance(device, BaseStationDevice) and device.frequency_range_ghz is not None:
        ranges.append(device.frequency_range_ghz)
    if model and isinstance(model.capabilities, dict) and "frequency_range_ghz" in model.capabilities:
        ranges.append(model.capabilities["frequency_range_ghz"])
    if not ranges and isinstance(device, BaseStationDevice):
        reasons.append("所选拓扑和实际绑定的基站型号均未提供频率范围，无法确认覆盖测试载频。")
    for limits in ranges:
        if (not isinstance(limits, (list, tuple)) or len(limits) != 2
                or not all(type(x) in (int, float) and math.isfinite(x) for x in limits)
                or not 0 <= limits[0] <= limits[1] or frequency_mhz is None
                or not limits[0] <= frequency_mhz / 1000 <= limits[1]):
            reasons.append(f"所选拓扑或已绑定的{label}型号的频率范围无法确认覆盖测试载频。")
            break
    return reasons
