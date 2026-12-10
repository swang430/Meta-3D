"""P2-136: 安全清理早期未隔离测试遗留的虚拟路测同名垃圾场景。

仅针对 `test_road_test_scenarios.py` 早期未隔离时写入的精确白名单名称：
- 默认仅干跑（只读统计，不修改数据库）；
- 传 `--apply` 时仅删除**无任何历史执行引用**的匹配行；
- 若某条行存在 `TestExecution` 外键引用则跳过并汇报，绝不破坏历史追溯记录；
- 绝不触碰非 `VirtualRoadTest` 类型用例或真实自定义场景。
"""
from __future__ import annotations

import argparse
from collections import Counter
from typing import Iterable
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.calibration import RepeatabilityTest
from app.models.test_plan import TestCase, TestExecution

LEGACY_TEST_SCENARIO_NAMES: frozenset[str] = frozenset(
    {
        "Updated Test Scenario",
        "Minimal Test Scenario",
        "Test Scenario - Urban Handover",
    }
)


def find_legacy_vrt_test_scenarios(
    db: Session,
    *,
    names: Iterable[str] = LEGACY_TEST_SCENARIO_NAMES,
) -> tuple[list[TestCase], list[TestCase]]:
    """返回 (可安全清理的无引用行, 因存在历史执行引用而保留的行)。"""
    target_names = sorted(set(names))
    if not target_names:
        return [], []
    candidates = (
        db.query(TestCase)
        .filter(
            TestCase.test_type == "VirtualRoadTest",
            TestCase.name.in_(target_names),
        )
        .order_by(TestCase.created_at.asc(), TestCase.id.asc())
        .all()
    )
    if not candidates:
        return [], []
    candidate_ids = [row.id for row in candidates]
    candidate_id_set = set(candidate_ids)
    referenced_ids = {
        row[0]
        for row in db.query(TestExecution.test_case_id)
        .filter(TestExecution.test_case_id.in_(candidate_ids))
        .distinct()
        .all()
        if row[0] is not None
    }
    referenced_ids.update(
        row[0]
        for row in db.query(RepeatabilityTest.test_case_id)
        .filter(RepeatabilityTest.test_case_id.in_(candidate_ids))
        .distinct()
        .all()
        if row[0] is not None
    )
    for (raw_scenario_id,) in (
        db.query(TestExecution.scenario_id)
        .filter(TestExecution.scenario_id.isnot(None))
        .distinct()
        .all()
    ):
        try:
            parsed = UUID(str(raw_scenario_id).strip())
        except (ValueError, AttributeError, TypeError):
            continue
        if parsed in candidate_id_set:
            referenced_ids.add(parsed)
    removable = [row for row in candidates if row.id not in referenced_ids]
    skipped = [row for row in candidates if row.id in referenced_ids]
    return removable, skipped


def cleanup_legacy_vrt_test_scenarios(
    db: Session,
    *,
    apply: bool = False,
    names: Iterable[str] = LEGACY_TEST_SCENARIO_NAMES,
) -> dict:
    removable, skipped = find_legacy_vrt_test_scenarios(db, names=names)
    by_name = dict(Counter(row.name for row in removable))
    ids = [str(row.id) for row in removable]
    if apply and removable:
        for row in removable:
            db.delete(row)
        db.commit()
    return {
        "applied": bool(apply),
        "matched_count": len(removable),
        "removed_count": len(removable) if apply else 0,
        "skipped_referenced_count": len(skipped),
        "by_name": by_name,
        "ids": ids,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="安全清理早期未隔离测试遗留的虚拟路测垃圾场景（默认仅干跑）。"
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="仅做只读干跑统计，不修改数据库（默认行为）。",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="实际删除无历史执行引用的匹配行（不传则仅做只读干跑统计）。",
    )
    args = parser.parse_args()

    from app.db.database import SessionLocal

    with SessionLocal() as db:
        result = cleanup_legacy_vrt_test_scenarios(db, apply=args.apply)

    mode = "已执行清理" if result["applied"] else "仅干跑（未修改数据库）"
    print(
        f"[P2-136] {mode}：可清理 {result['matched_count']} 条，"
        f"已删除 {result['removed_count']} 条，因有历史执行跳过 {result['skipped_referenced_count']} 条"
    )
    for name, count in sorted(result["by_name"].items()):
        print(f"  - {name}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
