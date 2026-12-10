"""P2-136 虚拟路测历史测试垃圾场景清理工具单元测试。"""
from uuid import UUID

from fastapi.testclient import TestClient

from app.main import app
from app.models.calibration import RepeatabilityTest
from app.models.test_plan import TestCase, TestExecution
from scripts.cleanup_legacy_vrt_test_scenarios import (
    LEGACY_TEST_SCENARIO_NAMES,
    cleanup_legacy_vrt_test_scenarios,
)
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db


def test_cleanup_legacy_vrt_test_scenarios_dry_run_apply_and_fk_guard():
    """干跑不改库；执行后仅删除无引用的白名单垃圾，保护 scenario_id、test_case_id 与 RepeatabilityTest 引用。"""
    with TestClient(app) as client:
        base = client.get("/api/v1/road-test/scenarios/3gpp-uma-handover-001").json()

        created_junk_ids = {}
        for junk_name in sorted(LEGACY_TEST_SCENARIO_NAMES):
            res = client.post("/api/v1/road-test/scenarios", json={**base, "name": junk_name})
            assert res.status_code == 201, res.text
            created_junk_ids[junk_name] = res.json()["id"]

        # 再多造一条无引用的同名垃圾用于验证真实删除
        extra_res = client.post("/api/v1/road-test/scenarios", json={**base, "name": "Updated Test Scenario"})
        assert extra_res.status_code == 201, extra_res.text

        real_res = client.post("/api/v1/road-test/scenarios", json={**base, "name": "CBD 实测道路"})
        assert real_res.status_code == 201, real_res.text

        ref_scenario_id = UUID(created_junk_ids["Minimal Test Scenario"])
        ref_repeat_id = UUID(created_junk_ids["Test Scenario - Urban Handover"])
        with _TestingSessionLocal() as db:
            # 1) VRT 实际生效路径：TestExecution.scenario_id 引用（大写无连字符 UUID，test_case_id 为 NULL）
            db.add(TestExecution(scenario_id=ref_scenario_id.hex.upper(), test_case_id=None, status="completed"))
            # 2) 外键表 RepeatabilityTest.test_case_id 引用
            db.add(RepeatabilityTest(test_type="TRP", test_case_id=ref_repeat_id, num_runs=3, measurements=[], execution_ids=[]))
            # 3) 非 VRT 类型同名常规用例，不得误删
            other_case = TestCase(
                name="Updated Test Scenario",
                test_type="MIMO_OTA",
                configuration={},
                created_by="test",
            )
            db.add(other_case)
            db.commit()
            other_case_id = other_case.id

        # 干跑：识别 2 条无引用垃圾可清理、2 条有引用跳过，不改库
        with _TestingSessionLocal() as db:
            dry = cleanup_legacy_vrt_test_scenarios(db, apply=False)
            assert dry["applied"] is False
            assert dry["matched_count"] == 2
            assert dry["removed_count"] == 0
            assert dry["skipped_referenced_count"] == 2

        # 执行清理：仅删除 2 条无引用垃圾
        with _TestingSessionLocal() as db:
            applied = cleanup_legacy_vrt_test_scenarios(db, apply=True)
            assert applied["applied"] is True
            assert applied["matched_count"] == 2
            assert applied["removed_count"] == 2
            assert applied["skipped_referenced_count"] == 2
            assert db.get(TestCase, ref_scenario_id) is not None
            assert db.get(TestCase, ref_repeat_id) is not None
            assert db.get(TestCase, other_case_id) is not None

            # 幂等重跑
            again = cleanup_legacy_vrt_test_scenarios(db, apply=True)
            assert again["matched_count"] == 0
            assert again["removed_count"] == 0
            assert again["skipped_referenced_count"] == 2

        # 场景列表保留 5 个标准场景 + 1 条真实自定义场景 + 2 条有引用的历史场景
        listed = client.get("/api/v1/road-test/scenarios").json()
        names = [item["name"] for item in listed]
        assert "CBD 实测道路" in names
        assert "Minimal Test Scenario" in names
        assert "Test Scenario - Urban Handover" in names
        assert "Updated Test Scenario" not in names
        assert len(listed) == 8
