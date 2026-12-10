"""离线演示实验室安全门禁（P2-142）。

演示实验室（由可选 bootstrap ``demo_lab`` 创建）绝不允许在真实仪器驱动或显式 ``real``
驱动模式下通过准备或执行校验，防止非空库镜像现场地址后误操作真实射频仪器。
"""
from __future__ import annotations

DEMO_LAB_CREATOR = "bootstrap:demo_lab"
DEMO_LAB_NAMES = frozenset(
    {
        "Meta3D-Demo-OTA-Lab",
        "Meta3D-Demo-Conducted-Lab",
    }
)


def is_demo_lab_profile(lab) -> bool:
    if lab is None:
        return False
    return (
        getattr(lab, "created_by", None) == DEMO_LAB_CREATOR
        or getattr(lab, "name", None) in DEMO_LAB_NAMES
    )


def assert_demo_lab_simulated(
    lab,
    *,
    driver_simulated: bool,
    category_driver_mode: str | None = None,
    binding_driver_mode: str | None = None,
) -> None:
    """若目标实验室为演示实验室，强制要求绑定与实际加载驱动均为模拟模式。"""
    if not is_demo_lab_profile(lab):
        return
    if not driver_simulated or category_driver_mode == "real" or binding_driver_mode == "real":
        raise ValueError(
            "离线演示实验室仅允许在模拟驱动下运行，当前检测到真实仪器驱动或 real 驱动模式，已停止准备以防误操作真实仪器。"
        )
