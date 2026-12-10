"""P2-136 / P2-143 虚拟路测历史测试垃圾场景清理工具单元测试。"""
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.calibration import RepeatabilityTest
from app.models.test_plan import TestCase, TestExecution
from scripts.cleanup_legacy_vrt_test_scenarios import (
    LEGACY_TEST_SCENARIO_NAMES,
    cleanup_legacy_vrt_test_scenarios,
    main as cleanup_cli_main,
)
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db


def test_cleanup_legacy_vrt_test_scenarios_requires_explicit_verified_ids_and_preserves_unverified():
    """干跑列出候选详情不改库；--apply 必须显式提供已核实 ID 白名单，未核实同名记录与有引用记录绝不误删。"""
    with TestClient(app) as client:
        base = client.get("/api/v1/road-test/scenarios/3gpp-uma-handover-001").json()

        created_junk_ids = {}
        for junk_name in sorted(LEGACY_TEST_SCENARIO_NAMES):
            res = client.post("/api/v1/road-test/scenarios", json={**base, "name": junk_name})
            assert res.status_code == 201, res.text
            created_junk_ids[junk_name] = res.json()["id"]

        # 再造一条工程师自建的同名场景（无执行引用，且不应被误删）
        engineer_same_name_res = client.post(
            "/api/v1/road-test/scenarios", json={**base, "name": "Updated Test Scenario"}
        )
        assert engineer_same_name_res.status_code == 201, engineer_same_name_res.text
        engineer_same_name_id = UUID(engineer_same_name_res.json()["id"])

        real_res = client.post("/api/v1/road-test/scenarios", json={**base, "name": "CBD 实测道路"})
        assert real_res.status_code == 201, real_res.text

        verified_junk_id = UUID(created_junk_ids["Updated Test Scenario"])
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

        # 干跑：识别 2 条无引用同名候选、2 条有引用跳过，列出预览明细，不改库
        with _TestingSessionLocal() as db:
            dry = cleanup_legacy_vrt_test_scenarios(db, apply=False)
            assert dry["applied"] is False
            assert dry["matched_count"] == 2
            assert dry["removed_count"] == 0
            assert dry["skipped_referenced_count"] == 2
            assert dry["skipped_unverified_count"] == 2
            assert len(dry["preview_rows"]) == 2
            assert {r["id"] for r in dry["preview_rows"]} == {
                str(verified_junk_id),
                str(engineer_same_name_id),
            }

            # 安全门：apply=True 但未提供 verified_ids 必须直接拒绝
            with pytest.raises(ValueError, match="显式提供已核实来源的记录 ID 白名单"):
                cleanup_legacy_vrt_test_scenarios(db, apply=True)

            # 即使将有引用记录的 ID 误写入白名单，也必须被引用保护跳过；
            # 未写入白名单的工程师同名场景必须完整保留！
            applied = cleanup_legacy_vrt_test_scenarios(
                db,
                apply=True,
                verified_ids=[verified_junk_id, ref_scenario_id],
            )
            assert applied["applied"] is True
            assert applied["matched_count"] == 2
            assert applied["selected_count"] == 1
            assert applied["removed_count"] == 1
            assert applied["skipped_referenced_count"] == 2
            assert applied["skipped_unverified_count"] == 1
            assert applied["unverified_preview_ids"] == [str(engineer_same_name_id)]
            assert db.get(TestCase, verified_junk_id) is None
            assert db.get(TestCase, engineer_same_name_id) is not None
            assert db.get(TestCase, ref_scenario_id) is not None
            assert db.get(TestCase, ref_repeat_id) is not None
            assert db.get(TestCase, other_case_id) is not None

            # 幂等重跑（对同一已核实 ID 不再产生删除）
            again = cleanup_legacy_vrt_test_scenarios(
                db, apply=True, verified_ids=[verified_junk_id]
            )
            assert again["selected_count"] == 0
            assert again["removed_count"] == 0
            assert again["skipped_unverified_count"] == 1

        # CLI 直接传 --apply 且无 --ids/--ids-file 必须拒绝并返回非零退出码
        assert cleanup_cli_main(["--apply"]) == 2

        # 场景列表保留 5 个标准场景 + 1 条真实自定义场景 + 2 条有引用历史场景 + 1 条未核实工程师同名场景
        listed = client.get("/api/v1/road-test/scenarios").json()
        listed_ids = {item["id"] for item in listed}
        assert str(verified_junk_id) not in listed_ids
        assert str(engineer_same_name_id) in listed_ids
        assert len(listed) == 9


def test_parse_verified_ids_and_load_ids_from_file(tmp_path):
    from scripts.cleanup_legacy_vrt_test_scenarios import (
        load_ids_from_file,
        parse_verified_ids,
    )

    sample_id = UUID("11111111-2222-3333-4444-555555555555")
    id_file = tmp_path / "verified_ids.txt"
    id_file.write_text(
        f"\ufeff# 已核实的历史测试垃圾\n\n{sample_id.hex.upper()}  # 行尾注释\n",
        encoding="utf-8",
    )
    raw = load_ids_from_file(id_file)
    assert parse_verified_ids(raw) == {sample_id}

    with pytest.raises(ValueError, match="无效的记录编号 UUID"):
        parse_verified_ids(["not-a-valid-uuid"])

    assert cleanup_cli_main(["--apply", "--ids-file", str(tmp_path / "missing.txt")]) == 2
