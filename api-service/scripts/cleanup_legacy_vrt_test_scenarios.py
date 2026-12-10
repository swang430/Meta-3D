"""P2-136 / P2-143: 安全清理早期未隔离测试遗留的虚拟路测同名垃圾场景。

安全边界：
- 默认仅干跑（只读统计并列出每条候选记录的 ID、名称、创建人与创建时间，不修改数据库）；
- 传 `--apply` 时**必须**显式提供已核实来源的记录 ID 白名单（`--ids` 或 `--ids-file`），
  不能仅凭名称批量删除；仅名称匹配但未在白名单中的记录留在预览中不删；
- 即使在白名单中，若存在 `TestExecution.test_case_id`、`TestExecution.scenario_id` 或
  `RepeatabilityTest.test_case_id` 引用仍强制跳过，绝不破坏历史追溯记录；
- 绝不触碰非 `VirtualRoadTest` 类型用例或真实自定义场景。
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys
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


def parse_verified_ids(raw_ids: Iterable[UUID | str]) -> set[UUID]:
    """严格解析并规范化已核实的 UUID 白名单，遇非法值立即报错。"""
    parsed: set[UUID] = set()
    for item in raw_ids:
        if isinstance(item, UUID):
            parsed.add(item)
            continue
        text = str(item).strip()
        if not text:
            continue
        try:
            parsed.add(UUID(text))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError(f"无效的记录编号 UUID：{item!r}") from exc
    return parsed


def load_ids_from_file(path: Path) -> list[str]:
    """从文本文件读取已核实的记录 ID（每行一个，忽略空行与 # 注释，兼容 UTF-8 BOM）。"""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    ids: list[str] = []
    for line in lines:
        stripped = line.split("#", 1)[0].strip()
        if stripped:
            ids.append(stripped)
    return ids


def find_legacy_vrt_test_scenarios(
    db: Session,
    *,
    names: Iterable[str] = LEGACY_TEST_SCENARIO_NAMES,
) -> tuple[list[TestCase], list[TestCase]]:
    """返回 (无引用候选行, 因存在历史执行引用而保留的行)。"""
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
    verified_ids: Iterable[UUID | str] | None = None,
) -> dict:
    """预览或按显式核实 ID 白名单清理无引用历史虚拟路测垃圾场景。"""
    allowlist: set[UUID] | None = (
        parse_verified_ids(verified_ids) if verified_ids is not None else None
    )
    if apply and not allowlist:
        raise ValueError(
            "执行正式清理（--apply）必须显式提供已核实来源的记录 ID 白名单（--ids 或 --ids-file），不能仅凭名称批量删除。"
        )

    candidates, skipped_referenced = find_legacy_vrt_test_scenarios(db, names=names)
    if allowlist is not None:
        to_remove = [row for row in candidates if row.id in allowlist]
        unverified_kept = [row for row in candidates if row.id not in allowlist]
    else:
        to_remove = []
        unverified_kept = list(candidates)

    preview_rows = [
        {
            "id": str(row.id),
            "name": row.name,
            "created_by": row.created_by,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in candidates
    ]

    if apply and to_remove:
        for row in to_remove:
            db.delete(row)
        db.commit()

    selected_rows = to_remove if allowlist is not None else candidates
    return {
        "applied": bool(apply),
        "matched_count": len(candidates),
        "selected_count": len(to_remove),
        "removed_count": len(to_remove) if apply else 0,
        "skipped_referenced_count": len(skipped_referenced),
        "skipped_unverified_count": len(unverified_kept),
        "by_name": dict(Counter(row.name for row in selected_rows)),
        "ids": [str(row.id) for row in selected_rows],
        "unverified_preview_ids": [str(row.id) for row in unverified_kept],
        "preview_rows": preview_rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="安全清理早期未隔离测试遗留的虚拟路测垃圾场景（默认仅干跑，--apply 须显式指定已核实 ID 白名单）。"
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="仅做只读干跑统计并列出候选记录详情，不修改数据库（默认行为）。",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="实际删除已核实 ID 白名单中且无历史执行引用的匹配行（必须配合 --ids 或 --ids-file）。",
    )
    parser.add_argument(
        "--ids",
        nargs="+",
        default=[],
        help="已核实来源的待删除记录 UUID 列表。",
    )
    parser.add_argument(
        "--ids-file",
        type=Path,
        default=None,
        help="包含已核实待删除记录 UUID 的文件路径（每行一个，支持 # 注释）。",
    )
    args = parser.parse_args(argv)

    raw_ids = list(args.ids or [])
    if args.ids_file is not None:
        try:
            raw_ids.extend(load_ids_from_file(args.ids_file))
        except OSError as exc:
            print(f"错误：无法读取白名单文件 {args.ids_file}：{exc}", file=sys.stderr)
            return 2

    if args.apply and not raw_ids:
        print(
            "错误：--apply 必须显式提供 --ids 或 --ids-file（已核实来源的记录 ID 白名单），不能仅凭名称批量删除。",
            file=sys.stderr,
        )
        return 2

    from app.db.database import SessionLocal

    with SessionLocal() as db:
        try:
            result = cleanup_legacy_vrt_test_scenarios(
                db,
                apply=args.apply,
                verified_ids=raw_ids if raw_ids else None,
            )
        except ValueError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

    mode = "已执行清理" if result["applied"] else "仅干跑（未修改数据库）"
    print(f"[{mode}] 候选无引用条数={result['matched_count']}，本次核实命中={result['selected_count']}，"
          f"实际删除={result['removed_count']}，未核实保留={result['skipped_unverified_count']}，"
          f"有历史引用跳过={result['skipped_referenced_count']}")
    for row in result["preview_rows"]:
        print(f"  - id={row['id']} name={row['name']!r} created_by={row['created_by']!r} created_at={row['created_at']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
