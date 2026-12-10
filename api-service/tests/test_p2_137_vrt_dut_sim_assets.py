"""P2-137 虚拟路测（传导 / OTA）接入 DUT 与 SIM 卡资产选择与脱敏快照测试。"""
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.models.dut_profile import DUTProfile
from app.models.sim_profile import SIMProfile
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db

ROOT = "/api/v1/road-test"


def test_vrt_options_and_prepare_bind_dut_and_sim_with_secret_redaction():
    """传导和 OTA 选项返回活动 DUT/SIM（严禁泄露 ki/opc），准备阶段冻结快照并拦截停用档案。"""
    with TestClient(app) as client:
        with _TestingSessionLocal() as db:
            active_dut = DUTProfile(
                name="Model-Z 车载 T-Box",
                manufacturer="AutoCorp",
                model_name="TBOX-5G",
                ue_category="NR Cat 20",
                supported_bands=["N78", "B41"],
                is_active=True,
            )
            inactive_dut = DUTProfile(
                name="停用样机",
                manufacturer="OldCorp",
                model_name="OLD-1",
                is_active=False,
            )
            active_sim = SIMProfile(
                name="测试卡-46000",
                imsi="460001234567890",
                iccid="89860012345678901234",
                ki="00112233445566778899aabbccddeeff",
                opc="ffeeddccbbaa99887766554433221100",
                card_kind="test_sim",
                sim_form="usim",
                is_active=True,
            )
            inactive_sim = SIMProfile(
                name="停用测试卡",
                imsi="460009999999999",
                ki="11111111111111111111111111111111",
                is_active=False,
            )
            db.add_all([active_dut, inactive_dut, active_sim, inactive_sim])
            db.commit()
            dut_id, inactive_dut_id = str(active_dut.id), str(inactive_dut.id)
            sim_id, inactive_sim_id = str(active_sim.id), str(inactive_sim.id)

        # 1. 传导和 OTA 选项均只返回活动档案，且绝不泄露 ki / opc
        for path in ("/conducted/options", "/ota/options"):
            res = client.get(ROOT + path)
            assert res.status_code == 200, res.text
            data = res.json()
            assert [d["id"] for d in data["dut_profiles"]] == [dut_id]
            assert [s["id"] for s in data["sim_profiles"]] == [sim_id]
            sim_item = data["sim_profiles"][0]
            assert sim_item["imsi"] == "460001234567890"
            assert "ki" not in sim_item and "opc" not in sim_item

        # 2. 传导与 OTA prepare 均能冻结有效 DUT/SIM 快照，且脱敏无凭据
        scenario_id = "3gpp-uma-handover-001"
        for path in ("/conducted/prepare", "/ota/prepare"):
            prep = client.post(
                ROOT + path,
                json={
                    "scenario_id": scenario_id,
                    "dut_profile_id": dut_id,
                    "sim_profile_id": sim_id,
                },
            )
            assert prep.status_code == 200, prep.text
            body = prep.json()
            assert body["dut_profile_id"] == dut_id
            assert body["sim_profile_id"] == sim_id
            assert body["dut_profile_snapshot"]["name"] == "Model-Z 车载 T-Box"
            assert body["dut_profile_snapshot"]["model_name"] == "TBOX-5G"
            assert body["sim_profile_snapshot"]["name"] == "测试卡-46000"
            assert body["sim_profile_snapshot"]["imsi"] == "460001234567890"
            assert "ki" not in body["sim_profile_snapshot"]
            assert "opc" not in body["sim_profile_snapshot"]

            # 停用或不存在的 DUT/SIM 档案必须阻断准备
            bad = client.post(
                ROOT + path,
                json={
                    "scenario_id": scenario_id,
                    "dut_profile_id": inactive_dut_id,
                    "sim_profile_id": inactive_sim_id,
                },
            )
            assert bad.status_code == 200, bad.text
            bad_body = bad.json()
            assert bad_body["ready"] is False
            assert bad_body.get("dut_profile_snapshot") is None
            assert bad_body.get("sim_profile_snapshot") is None
            assert any("被测设备（DUT）" in r for r in bad_body["reasons"])
            assert any("SIM 卡" in r for r in bad_body["reasons"])

            missing = client.post(
                ROOT + path,
                json={"scenario_id": scenario_id, "dut_profile_id": str(uuid4())},
            )
            assert missing.status_code == 200, missing.text
            assert any("被测设备（DUT）" in r for r in missing.json()["reasons"])
