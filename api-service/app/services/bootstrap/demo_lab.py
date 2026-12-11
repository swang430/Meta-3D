"""Optional demo / offline verification seed profile (P2-140).

⚠️ NEVER included in ``ALL_SEEDERS`` (default production bootstrap).
Only runs when explicitly opted in via:
  - CLI: ``python -m scripts.bootstrap --with-demo-lab`` (or ``--only demo_lab``)
  - Env: ``META3D_SEED_DEMO_LAB=true``

Purpose:
  Gives a fresh offline verification, demo, CI, or Docker database an
  immediately usable set of clearly-marked mock/demo resources without ever
  polluting a real-chamber commercial installation:
    1. ``Meta3D-Demo-OTA-Lab`` (7 mock instrument bindings + standard Type-C chamber)
    2. ``Meta3D-Demo-OTA-Topology (AMS8947)`` (active OTA switch topology from
       dev-fixture template ``caict_v4``, when available on disk)
    3. ``Meta3D-Demo-Conducted-Lab`` (7 mock instrument bindings, chamber_config_id=None)
    4. ``Demo-Vehicle-5G-4Rx`` (example DUTProfile)
    5. ``Demo-SIM-00101`` (example test_sim SIMProfile using 3GPP test PLMN 001/01)

Idempotent: every resource is looked up by its stable natural key and only
inserted if absent. Existing user records are never overwritten or deactivated.
"""
from __future__ import annotations

import logging
from typing import Dict, List

from sqlalchemy.orm import Session

from app.models.chamber import ChamberConfiguration, ChamberType
from app.models.dut_profile import DUTProfile
from app.models.instrument import InstrumentCategory, InstrumentConnection
from app.models.lab_profile import LabProfile
from app.models.sim_profile import SIMProfile
from app.models.switch_topology import SwitchTopology
from app.services.bootstrap import SeedResult, Seeder
from app.services.instrument_hal_service import resolve_configured_tcpip_connection
from app.services.topology_revisions import add_revision

logger = logging.getLogger(__name__)

DEMO_OTA_LAB_NAME = "Meta3D-Demo-OTA-Lab"
DEMO_CONDUCTED_LAB_NAME = "Meta3D-Demo-Conducted-Lab"
DEMO_OTA_TOPOLOGY_NAME = "Meta3D-Demo-OTA-Topology (AMS8947)"
DEMO_DUT_NAME = "Demo-Vehicle-5G-4Rx"
DEMO_SIM_NAME = "Demo-SIM-00101"

_EXPECTED_ROLES = (
    "baseStation",
    "channelEmulator",
    "positioner",
    "rfSwitch",
    "signalAnalyzer",
    "vectorSignalGenerator",
    "vna",
)

# 3GPP TS 35.208 / test-network placeholder vectors (PLMN 001/01, non-production).
_DEMO_TEST_KI = "00112233445566778899AABBCCDDEEFF"
_DEMO_TEST_OPC = "0123456789ABCDEF0123456789ABCDEF"


_DEMO_LOOPBACK_DEFAULT_PORTS = {
    "baseStation": 5025,
    "channelEmulator": 3334,
}


def _demo_loopback_endpoint(role: str, conn: InstrumentConnection | None) -> str:
    params = conn.connection_params if (conn is not None and isinstance(conn.connection_params, dict)) else {}
    port = (
        (conn.port if conn is not None else None)
        or params.get("port")
        or _DEMO_LOOPBACK_DEFAULT_PORTS[role]
    )
    return f"TCPIP0::127.0.0.1::{port}::SOCKET"


def _connection_has_configured_address(conn: InstrumentConnection | None) -> bool:
    """复用与 HAL / binding resolver 相同的权威连接解析器判断是否已配置地址。

    覆盖 endpoint、controller_ip、port、protocol 及 connection_params；若已配置
    host/resource 或存在冲突错误（表明用户填过地址），一律保守视为已配置，不覆盖。
    """
    if conn is None:
        return False
    config = {
        "endpoint": conn.endpoint,
        "ip": conn.controller_ip,
        "port": conn.port,
        "protocol": conn.protocol,
    }
    if isinstance(conn.connection_params, dict):
        config.update(conn.connection_params)
    host, _port, resource, error = resolve_configured_tcpip_connection(config)
    return bool(host or resource or error)


def _build_demo_bindings(
    db: Session,
    categories: Dict[str, InstrumentCategory],
) -> List[dict]:
    """按当前数据库中的品类真值生成绑定列表，满足基站与信道仿真器绑定解析契约。

    安全规则：
    - 若库中已存在任意用户 LabProfile，或该品类已配置连接地址/显式 real 模式，
      则**只读镜像**当前全局配置，绝不改写已有用户的全局仪器配置。
    - 仅在全新空库（尚无任何 LabProfile）且品类尚未配置连接地址且非 real 模式时，
      初始化为 ``driver_mode="mock"`` + 回环占位端点（仅用于模拟驱动，不触发真实网络 I/O），
      确保新环境一键启用演示包后即可通过绑定预览与执行冻结检查。
    """
    is_fresh_db = db.query(LabProfile.id).first() is None
    connections_by_cat: Dict[object, InstrumentConnection] = {}
    for conn in (
        db.query(InstrumentConnection)
        .order_by(InstrumentConnection.updated_at.desc(), InstrumentConnection.created_at.desc())
        .all()
    ):
        connections_by_cat.setdefault(conn.category_id, conn)

    bindings: List[dict] = []
    for role in _EXPECTED_ROLES:
        cat = categories.get(role)
        if cat is None:
            continue
        conn = connections_by_cat.get(cat.id)
        if (
            is_fresh_db
            and role in _DEMO_LOOPBACK_DEFAULT_PORTS
            and (cat.driver_mode or "auto") != "real"
            and not _connection_has_configured_address(conn)
        ):
            cat.driver_mode = "mock"
            loopback_endpoint = _demo_loopback_endpoint(role, conn)
            if conn is None:
                conn = InstrumentConnection(
                    category_id=cat.id,
                    endpoint=loopback_endpoint,
                    connection_params={"host": "127.0.0.1", "port": _DEMO_LOOPBACK_DEFAULT_PORTS[role]},
                    created_by="bootstrap:demo_lab",
                )
                db.add(conn)
                db.flush()
                connections_by_cat[cat.id] = conn
            else:
                conn.endpoint = loopback_endpoint
                db.flush()
        bindings.append(
            {
                "category_id": str(cat.id),
                "instrument_model_id": (
                    str(cat.selected_model_id)
                    if cat.selected_model_id is not None
                    else None
                ),
                "connection_endpoint": (
                    (conn.endpoint or "") if conn is not None else None
                ),
                "driver_mode": cat.driver_mode or "auto",
                "role": role,
            }
        )
    return bindings


def _find_demo_chamber(db: Session) -> ChamberConfiguration:
    chamber = (
        db.query(ChamberConfiguration)
        .filter(ChamberConfiguration.chamber_type == ChamberType.TYPE_C.value)
        .order_by(ChamberConfiguration.created_at.asc())
        .first()
    )
    if chamber is None:
        chamber = (
            db.query(ChamberConfiguration)
            .order_by(ChamberConfiguration.created_at.asc())
            .first()
        )
    if chamber is None:
        raise RuntimeError(
            "demo_lab seeder requires chamber_presets to be seeded first "
            "(no ChamberConfiguration found)."
        )
    return chamber


def _seed_demo_ota_topology(
    db: Session,
    *,
    chamber: ChamberConfiguration,
    rf_switch_cat: InstrumentCategory | None,
) -> tuple[int, int]:
    """Insert an active demo OTA switch topology from the caict_v4 template if absent."""
    if rf_switch_cat is None:
        logger.warning(
            "[bootstrap:demo_lab] rfSwitch category missing — skipping demo OTA topology"
        )
        return 0, 1

    existing = (
        db.query(SwitchTopology)
        .filter(
            SwitchTopology.name == DEMO_OTA_TOPOLOGY_NAME,
            SwitchTopology.chamber_id == chamber.id,
        )
        .first()
    )
    if existing is not None:
        return 0, 1

    from app.api.switch_topology import (
        SwitchTopologyResponse,
        list_topology_templates,
        prepare_template_topology_data,
    )

    if "caict_v4" not in list_topology_templates():
        logger.warning(
            "[bootstrap:demo_lab] topology template 'caict_v4' not found on disk — "
            "skipping demo OTA topology"
        )
        return 0, 1

    # 非破坏性保护：如果目标暗室下已经存在用户启用的活跃拓扑，演示拓扑只能以
    # 非活跃草稿落库，绝不通过更新的 updated_at 静默劫持用户正式执行路径。
    has_existing_active = (
        db.query(SwitchTopology.id)
        .filter(
            SwitchTopology.chamber_id == chamber.id,
            SwitchTopology.is_active.is_(True),
        )
        .first()
        is not None
    )
    if has_existing_active:
        logger.warning(
            "[bootstrap:demo_lab] chamber %s already has an active SwitchTopology — "
            "inserting demo topology as is_active=False to avoid overriding user setup",
            chamber.id,
        )

    topo_data = prepare_template_topology_data("caict_v4")
    topo_data["name"] = DEMO_OTA_TOPOLOGY_NAME
    topo_data["site_name"] = "Meta-3D Offline Demo"
    topo_data["description"] = (
        "离线软件验证与演示专用射频开关拓扑（基于标准 16 双极化探头模板，非真机实测接线）。"
    )
    topo_data["created_by"] = "bootstrap:demo_lab"
    topo_data["is_active"] = not has_existing_active
    topo_data["is_default"] = False

    topology = SwitchTopology(
        revision=1,
        switch_category_id=rf_switch_cat.id,
        chamber_id=chamber.id,
        **topo_data,
    )
    topology.update_statistics()
    db.add(topology)
    db.flush()
    # 落库前执行与 API 导入相同的 Pydantic 强校验，防止不兼容模板静默写入
    SwitchTopologyResponse.model_validate(topology).model_dump(mode="json")
    add_revision(db, topology, "import")
    return 1, 0


def _seed_demo_lab(db: Session) -> SeedResult:
    categories = {
        c.category_key: c
        for c in db.query(InstrumentCategory).all()
    }
    if "baseStation" not in categories or "channelEmulator" not in categories:
        raise RuntimeError(
            "demo_lab seeder requires instruments seeder to run first "
            "(missing baseStation/channelEmulator InstrumentCategory)."
        )

    chamber = _find_demo_chamber(db)
    bindings = _build_demo_bindings(db, categories)

    inserted = 0
    skipped = 0

    # 1. Demo OTA LabProfile
    ota_lab = db.query(LabProfile).filter(LabProfile.name == DEMO_OTA_LAB_NAME).first()
    if ota_lab is None:
        ota_lab = LabProfile(
            name=DEMO_OTA_LAB_NAME,
            description=(
                "Meta-3D 离线验证与演示用 OTA 暗室实验室（受运行期模拟驱动硬门禁保护，仅允许在模拟驱动下运行，不可用于真机正式认证）。"
            ),
            chamber_config_id=chamber.id,
            instrument_bindings=bindings,
            is_active=True,
            created_by="bootstrap:demo_lab",
        )
        db.add(ota_lab)
        db.flush()
        inserted += 1
    else:
        skipped += 1

    # 2. Demo OTA SwitchTopology bound to the OTA lab's chamber
    ota_chamber = (
        db.get(ChamberConfiguration, ota_lab.chamber_config_id)
        if ota_lab.chamber_config_id is not None
        else chamber
    ) or chamber
    from app.config import settings
    if not settings.training_workspace:
        topo_ins, topo_skip = _seed_demo_ota_topology(
            db, chamber=ota_chamber, rf_switch_cat=categories.get("rfSwitch"),
        )
        inserted += topo_ins
        skipped += topo_skip

    # 3. Demo Conducted LabProfile (no chamber -> conducted calibration & VRT conducted)
    cond_lab = (
        db.query(LabProfile)
        .filter(LabProfile.name == DEMO_CONDUCTED_LAB_NAME)
        .first()
    )
    if cond_lab is None:
        cond_lab = LabProfile(
            name=DEMO_CONDUCTED_LAB_NAME,
            description=(
                "Meta-3D 离线验证与演示用传导直连实验室（无暗室，受运行期模拟驱动硬门禁保护，仅允许在模拟驱动下运行，不可用于真机正式认证）。"
            ),
            chamber_config_id=None,
            instrument_bindings=bindings,
            is_active=True,
            created_by="bootstrap:demo_lab",
        )
        db.add(cond_lab)
        db.flush()
        inserted += 1
    else:
        skipped += 1

    # 4. Demo DUTProfile
    dut = db.query(DUTProfile).filter(DUTProfile.name == DEMO_DUT_NAME).first()
    if dut is None:
        db.add(
            DUTProfile(
                name=DEMO_DUT_NAME,
                description="离线验证与演示专用示例车载被测设备（模拟能力声明）。",
                manufacturer="Meta-3D Demo",
                model_name="T-Box-5G-Demo",
                max_dl_layers=4,
                max_ul_layers=2,
                max_modulation_dl="256QAM",
                max_modulation_ul="64QAM",
                ue_category="NR 5G Demo",
                duplex_mode="both",
                supported_bands=["N78", "N41", "N1", "N3"],
                is_active=True,
                created_by="bootstrap:demo_lab",
            )
        )
        inserted += 1
    else:
        skipped += 1

    # 5. Demo SIMProfile (3GPP test PLMN 001/01)
    sim = db.query(SIMProfile).filter(SIMProfile.name == DEMO_SIM_NAME).first()
    if sim is None:
        db.add(
            SIMProfile(
                name=DEMO_SIM_NAME,
                description="3GPP 测试网段（001/01）演示用白卡档案，仅用于离线软件验证与演示。",
                imsi="001010123456789",
                iccid="8900101000000000001",
                mcc="001",
                mnc="01",
                ki=_DEMO_TEST_KI,
                opc=_DEMO_TEST_OPC,
                auth_algorithm="MILENAGE",
                card_kind="test_sim",
                sim_form="usim",
                is_active=True,
                created_by="bootstrap:demo_lab",
            )
        )
        inserted += 1
    else:
        skipped += 1

    return SeedResult(inserted=inserted, skipped=skipped)


demo_lab_seeder = Seeder(
    name="demo_lab",
    version=1,
    description=(
        "Optional offline verification demo pack: OTA & Conducted mock labs, "
        "active OTA switch topology, example DUT & SIM profiles"
    ),
    run=_seed_demo_lab,
)
