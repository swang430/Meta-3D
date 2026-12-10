"""P2-135 虚拟路测 OTA 复用系统校准已采用通路数据的端到端回归测试。"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db

ROOT = "/api/v1/road-test"


def _seed_chamber_and_lab(db, name_prefix: str, freq_min=3400.0, freq_max=3600.0):
    from app.models.chamber import ChamberConfiguration
    from app.models.lab_profile import LabProfile
    from app.models.probe import Probe

    chamber = ChamberConfiguration(
        name=f"{name_prefix}-暗室",
        chamber_type="type_c",
        num_probes=8,
        num_polarizations=1,
        probe_distribution="ring",
        chamber_radius_m=2.0,
        quiet_zone_diameter_m=1.5,
        freq_min_mhz=freq_min,
        freq_max_mhz=freq_max,
        ce_num_ota_ports=16,
        is_active=True,
    )
    db.add(chamber)
    db.flush()
    probes = []
    for idx in range(1, 9):
        probe = Probe(
            chamber_config_id=chamber.id,
            probe_number=idx,
            name=f"Probe-{idx}",
            polarization="V",
            ring=1,
            channel_port=idx,
            position={"azimuth": float((idx - 1) * 45), "elevation": 0.0, "radius": 2.0},
            is_active=True,
        )
        db.add(probe)
        probes.append(probe)
    lab = LabProfile(name=f"{name_prefix}-实验室", chamber_config_id=chamber.id, is_active=True)
    db.add(lab)
    db.commit()
    return str(lab.id), str(chamber.id), [str(p.id) for p in probes]


def _seed_active_topology_and_legacy_cert(
    db,
    lab_id: str,
    chamber_id: str,
    frequency_mhz: float,
    *,
    num_routes: int = 8,
    cover_all: bool = True,
    mismatch_polarization: bool = False,
):
    from uuid import UUID
    from app.models.instrument import InstrumentCategory
    from app.models.probe_calibration import CalibrationStatus, ProbePathLossCalibration
    from app.models.switch_topology import SwitchTopology

    sw_cat = db.query(InstrumentCategory).filter_by(category_key="rfSwitch").first()
    if sw_cat is None:
        sw_cat = InstrumentCategory(category_key="rfSwitch", category_name="射频开关矩阵")
        db.add(sw_cat)
        db.flush()

    nodes = []
    connections = []
    active_conns = []
    for idx in range(1, num_routes + 1):
        pol = "H" if (mismatch_polarization and idx == 2) else "V"
        nodes.append({"id": f"ce-{idx}", "type": "ce_port", "label": f"F64 Out {idx}", "params": {"ce_port": f"B{idx}"}})
        nodes.append({"id": f"p{idx}", "type": "probe", "label": f"Probe {idx} {pol}", "params": {"probe_id": idx, "polarization": pol}})
        cid = f"c{idx}"
        connections.append({"id": cid, "source": f"ce-{idx}", "source_pin": "OUT", "target": f"p{idx}", "target_pin": "IN"})
        active_conns.append(cid)
    operating_modes = [
        {"id": "mimo_ota", "name": "MIMO OTA", "active_connections": active_conns},
    ]
    topo = SwitchTopology(
        switch_category_id=sw_cat.id,
        chamber_id=UUID(chamber_id),
        name="P2-135 启用拓扑",
        is_active=True,
        is_default=True,
        nodes=nodes,
        connections=connections,
        operating_modes=operating_modes,
    )
    db.add(topo)
    db.flush()

    from app.services.calibration.rf_chain_resolver import resolve_rf_chains
    res = resolve_rf_chains(db, UUID(lab_id), "mimo_ota")
    assert res.chains, f"测试拓扑应能解析出通路链，实际: {res}"
    by_chain = {}
    for idx, ch in enumerate(res.chains):
        if not cover_all and idx > 0:
            continue
        by_chain[ch.chain_id] = {
            "probe_id": ch.probe_id,
            "polarization": ch.polarization,
            "ce_port": ch.ce_port,
            "total_insertion_loss_db": 25.5 + idx,
        }
    now = datetime.utcnow()
    cert = ProbePathLossCalibration(
        chamber_id=UUID(chamber_id),
        lab_profile_id=UUID(lab_id),
        topology_id=topo.id,
        operating_mode="mimo_ota",
        frequency_mhz=frequency_mhz,
        probe_path_losses={"1": {"path_loss_db": 25.5}},
        sgh_model="test-sgh",
        sgh_gain_dbi=8.0,
        avg_path_loss_db=25.5,
        status=CalibrationStatus.VALID.value,
        calibrated_at=now - timedelta(hours=1),
        valid_until=now + timedelta(days=30),
        use_mock=False,
        path_loss_db_by_rf_chain=by_chain,
    )
    db.add(cert)
    db.commit()
    return str(topo.id)


def test_vrt_ota_reuses_system_route_calibration_and_blocks_gaps_or_cross_chamber():
    """标准 CDL 模式下可复用本暗室系统校准，存在缺口或跨暗室时拒绝放行。"""
    with TestClient(app) as client:
        with _TestingSessionLocal() as db:
            from app.models.channel_asset import ChannelAsset
            lab_id, chamber_id, _ = _seed_chamber_and_lab(db, "P2-135主室")
            _, other_chamber_id, _ = _seed_chamber_and_lab(db, "P2-135异室")
            _seed_active_topology_and_legacy_cert(db, lab_id, chamber_id, 3500.0, cover_all=True)
            model = ChannelAsset(
                name="CDL-C 标准模型", source_type="standard_3gpp", is_active=True,
                allowed_targets=["gcm_native"], payload={"cdl_model_name": "CDL-C"},
            )
            db.add(model)
            db.commit()
            cdl_asset_id = str(model.id)

        # 建一个 3500 MHz 的标准场景
        scenarios = client.get(ROOT + "/scenarios").json()
        base = client.get(ROOT + "/scenarios/" + scenarios[0]["id"]).json()
        base["network"]["band"] = "n78"
        base["network"]["frequency_mhz"] = 3500.0
        base["network"]["bandwidth_mhz"] = 100.0
        created = client.post(ROOT + "/scenarios", json=base)
        assert created.status_code == 201, created.text
        scenario_id = created.json()["id"]
        station_id = base["base_stations"][0].get("station_id") or base["base_stations"][0].get("bs_id") or base["base_stations"][0].get("name")

        settings = {"center_frequency_mhz": 3500.0, "traffic": {"type": "ftp", "direction": "DL"}}

        # 1. 仅有 3500 MHz 单频系统校准时，3500 MHz / 100 MHz 宽带 CDL-C 必须如实分开展示：
        #    中心频点 8/8 路已覆盖，但 3450–3550 MHz 带宽覆盖与测试区直径尚待核对，不得判 ready=True
        prep = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": scenario_id,
                "lab_profile_id": lab_id,
                "chamber_id": chamber_id,
                "asset_id": cdl_asset_id,
                "standard_station_id": station_id,
                "test_settings": settings,
            },
        )
        assert prep.status_code == 200, prep.text
        body = prep.json()
        src_cal = body.get("system_route_calibration")
        assert src_cal is not None, (body.get("operating_frequency_mhz"), body.get("pending_checks"), body.get("reasons"))
        assert src_cal["center_frequency_covered"] is True
        assert src_cal["bandwidth_verified"] is False
        assert src_cal["quiet_zone_verified"] is False
        assert src_cal["available"] is False
        assert src_cal["covered_routes"] == 8
        assert src_cal["total_routes"] == 8
        assert src_cal["band_min_mhz"] == 3450.0
        assert src_cal["band_max_mhz"] == 3550.0
        assert any("3450–3550" in item for item in src_cal["pending_verifications"])
        assert any("测试区直径" in item for item in src_cal["pending_verifications"])
        assert body["ready"] is False
        cal_check = next(c for c in body["adaptation_checks"] if c["key"] == "calibration")
        assert cal_check["status"] != "passed"

        # 旧执行记录不含 system_route_calibration 只读预览字段时，_preparation_matches 仍须兼容
        from app.services.road_test.conducted_runner import _preparation_matches
        legacy_saved = {k: v for k, v in body.items() if k != "system_route_calibration"}
        assert _preparation_matches(body, legacy_saved) is True

        # 显式传入 calibration_id="system_route_calibration" 时同样必须阻断宽带未核对项
        prep_explicit = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": scenario_id,
                "lab_profile_id": lab_id,
                "chamber_id": chamber_id,
                "asset_id": cdl_asset_id,
                "standard_station_id": station_id,
                "calibration_id": "system_route_calibration",
                "test_settings": settings,
            },
        )
        assert prep_explicit.status_code == 200, prep_explicit.text
        exp_body = prep_explicit.json()
        assert exp_body["ready"] is False
        assert any("3450–3550" in r for r in exp_body["reasons"])

        # 2. 跨暗室（所选 chamber_id 与实验室绑定暗室不一致）时不得复用系统校准
        prep_cross = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": scenario_id,
                "lab_profile_id": lab_id,
                "chamber_id": other_chamber_id,
                "asset_id": cdl_asset_id,
                "standard_station_id": station_id,
                "calibration_id": "system_route_calibration",
                "test_settings": settings,
            },
        )
        assert prep_cross.status_code == 200, prep_cross.text
        cross_body = prep_cross.json()
        assert cross_body.get("system_route_calibration") is None
        assert cross_body["ready"] is False

        # 3. 系统校准存在通路缺口、拓扑仅声明局部探头或极化不匹配时均不得放行
        with _TestingSessionLocal() as db:
            lab_gap_id, chamber_gap_id, _ = _seed_chamber_and_lab(db, "P2-135缺口室")
            _seed_active_topology_and_legacy_cert(db, lab_gap_id, chamber_gap_id, 3500.0, num_routes=8, cover_all=False)
            lab_partial_id, chamber_partial_id, _ = _seed_chamber_and_lab(db, "P2-135局部室")
            _seed_active_topology_and_legacy_cert(
                db, lab_partial_id, chamber_partial_id, 3500.0, num_routes=2, cover_all=True, mismatch_polarization=True
            )
        prep_gap = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": scenario_id,
                "lab_profile_id": lab_gap_id,
                "chamber_id": chamber_gap_id,
                "asset_id": cdl_asset_id,
                "standard_station_id": station_id,
                "calibration_id": "system_route_calibration",
                "test_settings": settings,
            },
        )
        assert prep_gap.status_code == 200, prep_gap.text
        gap_body = prep_gap.json()
        assert gap_body["system_route_calibration"]["available"] is False
        assert gap_body["system_route_calibration"]["missing_routes"] == 7
        assert gap_body["ready"] is False

        prep_partial = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": scenario_id,
                "lab_profile_id": lab_partial_id,
                "chamber_id": chamber_partial_id,
                "asset_id": cdl_asset_id,
                "standard_station_id": station_id,
                "calibration_id": "system_route_calibration",
                "test_settings": settings,
            },
        )
        assert prep_partial.status_code == 200, prep_partial.text
        partial_body = prep_partial.json()
        assert partial_body["system_route_calibration"]["available"] is False
        assert partial_body["system_route_calibration"]["total_routes"] == 8
        assert partial_body["system_route_calibration"]["covered_routes"] == 1
        assert partial_body["system_route_calibration"]["missing_routes"] == 7
        assert partial_body["ready"] is False

        # 4. 已停用实验室不得在 /ota/prepare 崩溃为 500
        with _TestingSessionLocal() as db:
            from uuid import UUID
            from app.models.lab_profile import LabProfile
            row = db.get(LabProfile, UUID(lab_id))
            row.is_active = False
            db.commit()
        prep_inactive = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": scenario_id,
                "lab_profile_id": lab_id,
                "chamber_id": chamber_id,
                "asset_id": cdl_asset_id,
                "standard_station_id": station_id,
                "test_settings": settings,
            },
        )
        assert prep_inactive.status_code == 200, prep_inactive.text
        assert prep_inactive.json().get("system_route_calibration") is None
        assert prep_inactive.json()["ready"] is False
