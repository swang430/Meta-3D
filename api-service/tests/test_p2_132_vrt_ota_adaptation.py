"""P2-132：虚拟路测 OTA 暗室适配与复验（防传导/跨实验室混用、通带覆核、探头原页修正与模拟归档）。"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db
from tests.test_vrt_ota import ROOT, setup_ota


def test_ota_rejects_conducted_manifest_and_cross_lab_calibration(tmp_path):
    """不得拿传导工程或其他实验室的校准放行 OTA 暗室测试。"""
    from app.models.chamber import ChamberConfiguration
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    from app.models.probe import Probe

    with TestClient(app) as client:
        sel, _, _ = setup_ota(client, tmp_path)

        # 1. 传导模拟清单（asc_manifest）用于 OTA 必须 409 拒绝
        conducted_ref = {
            **sel,
            "channel_reference": {"kind": "asc_manifest", "sha256": "a" * 64},
        }
        res_cond = client.post(ROOT + "/ota/prepare", json=conducted_ref)
        assert res_cond.status_code == 409
        assert "传导工程不能用于 OTA" in res_cond.json()["detail"]

        # 2. 其他实验室的模拟校准不能跨实验室放行
        with _TestingSessionLocal() as db:
            ch_a = ChamberConfiguration(
                name="暗室 A", chamber_type="type_c", chamber_radius_m=4,
                num_probes=8, num_polarizations=1, quiet_zone_diameter_m=2, ce_num_ota_ports=8,
                freq_min_mhz=600, freq_max_mhz=6000,
            )
            ch_b = ChamberConfiguration(
                name="暗室 B", chamber_type="type_c", chamber_radius_m=4,
                num_probes=8, num_polarizations=1, quiet_zone_diameter_m=2, ce_num_ota_ports=8,
                freq_min_mhz=600, freq_max_mhz=6000,
            )
            db.add_all([ch_a, ch_b])
            db.flush()
            for ch in (ch_a, ch_b):
                for idx in range(8):
                    db.add(Probe(
                        chamber_config_id=ch.id,
                        probe_number=idx + 1,
                        ring=3,
                        polarization="V",
                        position={"azimuth": idx * 45.0, "elevation": 0.0, "radius": 4.0},
                        channel_port=idx + 1,
                        is_active=True,
                    ))
            lab_a = LabProfile(name="实验室 A", chamber_config_id=ch_a.id, extra_metadata={})
            lab_b = LabProfile(name="实验室 B", chamber_config_id=ch_b.id, extra_metadata={})
            model = ChannelAsset(
                name="CDL-C 标准模型", source_type="standard_3gpp", is_active=True,
                allowed_targets=["gcm_native"],
                payload={"cdl_model_name": "CDL-C"},
            )
            db.add_all([lab_a, lab_b, model])
            db.commit()
            lab_a_id, ch_a_id = str(lab_a.id), str(ch_a.id)
            lab_b_id, ch_b_id = str(lab_b.id), str(ch_b.id)
            model_id = str(model.id)

        # 为实验室 A 登记模拟校准
        prep_a = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": sel["scenario_id"],
                "lab_profile_id": lab_a_id,
                "chamber_id": ch_a_id,
                "asset_id": model_id,
            },
        ).json()
        reg_cal = client.post(
            ROOT + "/ota/cdl-calibrations",
            json={
                "lab_profile_id": lab_a_id,
                "chamber_id": ch_a_id,
                "wiring_sha256": prep_a["wiring_sha256"],
                "name": "实验室 A 模拟校准",
                "frequency_min_mhz": 3400,
                "frequency_max_mhz": 3600,
                "bandwidth_mhz": 100,
                "quiet_zone_diameter_m": 2,
                "valid_until": (datetime.now(timezone.utc) + timedelta(days=5)).isoformat(),
            },
        )
        assert reg_cal.status_code == 201, reg_cal.text
        cal_id_from_a = reg_cal.json()["id"]

        # 尝试把实验室 A 的校准 ID 传给实验室 B
        prep_b = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": sel["scenario_id"],
                "lab_profile_id": lab_b_id,
                "chamber_id": ch_b_id,
                "asset_id": model_id,
                "calibration_id": cal_id_from_a,
            },
        ).json()
        assert not prep_b["ready"]
        assert any("其他实验室" in r for r in prep_b["reasons"])

        # 未选择实验室但传入其他实验室校准 ID 时不应崩溃
        prep_no_lab = client.post(
            ROOT + "/ota/prepare",
            json={
                "scenario_id": sel["scenario_id"],
                "lab_profile_id": None,
                "chamber_id": ch_b_id,
                "asset_id": model_id,
                "calibration_id": cal_id_from_a,
            },
        )
        assert prep_no_lab.status_code == 200, prep_no_lab.text
        assert not prep_no_lab.json()["ready"]


def test_ota_in_page_probe_and_passband_correction_then_mock_archive(tmp_path):
    """原页核对通带、探头极化失配后修正复验，并完成模拟执行与归档。"""
    from app.models.lab_profile import LabProfile
    from app.models.probe import Probe

    with TestClient(app) as client:
        sel, reg, lab_id = setup_ota(client, tmp_path, frequency_mhz=3500)

        # 1. 校准频段仅到 3520 MHz，但场景默认 100 MHz 带宽需要覆盖 3450–3550 MHz → 应被拦截
        with _TestingSessionLocal() as db:
            lab = db.get(LabProfile, lab_id)
            narrow_reg = {**reg, "calibration": {**reg["calibration"], "frequency_min_mhz": 3400, "frequency_max_mhz": 3520}}
            lab.extra_metadata = {"vrt_ota": [narrow_reg]}
            db.commit()
        narrow_res = client.post(ROOT + "/ota/prepare", json=sel).json()
        assert not narrow_res["ready"]
        assert any("未完整覆盖本次工作带宽" in r for r in narrow_res["reasons"])

        # 恢复完整校准频段
        with _TestingSessionLocal() as db:
            lab = db.get(LabProfile, lab_id)
            lab.extra_metadata = {"vrt_ota": [reg]}
            db.commit()

        # 2. 模拟探头极化在暗室中被改错（H -> V），prepare 精准定位 probe_mapping 阻塞
        from uuid import UUID
        probe_id = reg["probe_mapping"][0]["probe_id"]
        with _TestingSessionLocal() as db:
            probe = db.get(Probe, UUID(probe_id))
            probe.polarization = "V"
            db.commit()
        mismatch = client.post(ROOT + "/ota/prepare", json=sel).json()
        assert not mismatch["ready"]
        probe_check = next(c for c in mismatch["adaptation_checks"] if c["key"] == "probe_mapping")
        assert probe_check["status"] == "blocked"
        assert "极化" in probe_check["detail"]

        # 3. 在原页修正探头极化回 H 后复验，四项适配检查全部通过
        fixed_probe = client.put(
            f"/api/v1/probes/{probe_id}",
            json={
                "polarization": "H",
                "ring": 3,
                "channel_port": 1,
                "position": {"azimuth": 0, "elevation": 0, "radius": 4},
                "is_active": True,
            },
        )
        assert fixed_probe.status_code == 200, fixed_probe.text
        ready_preview = client.post(ROOT + "/ota/prepare", json=sel).json()
        assert ready_preview["ready"], ready_preview["reasons"]
        assert all(c["status"] == "passed" for c in ready_preview["adaptation_checks"])

        # 4. 保存、启动、停止并归档模拟 OTA 报告，确认不入正式 KPI 判定
        created = client.post(ROOT + "/ota/executions", json=sel)
        assert created.status_code == 201, created.text
        eid = created.json()["execution_id"]
        assert client.post(f"{ROOT}/executions/{eid}/control", json={"action": "start"}).is_success
        assert client.post(f"{ROOT}/executions/{eid}/control", json={"action": "stop"}).is_success
        report = client.get(f"{ROOT}/executions/{eid}/report").json()
        assert report["kpi_summary"] == [] and report["pass_rate"] is None
        archived = client.post(f"{ROOT}/executions/{eid}/archive-report")
        assert archived.status_code in (200, 201), archived.text
