"""将旧工作台中仍可核对的完整工程登记到持久场景目录。可重复运行，保留源文件。"""
import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException

from app.api import mpdb_projects


def recover(directory):
    failed = 0
    for folder in sorted(directory.iterdir()):
        try:
            source_id = UUID(folder.name)
        except ValueError:
            continue
        if folder.is_symlink() or not folder.is_dir():
            continue
        for package in sorted(folder.glob("*.zip")):
            try:
                project_id = UUID(package.stem)
            except ValueError:
                continue
            try:
                if any(p.is_symlink() for p in (package, folder / "source.zip", folder / "timing.json")):
                    raise ValueError("不能从符号链接恢复工程")
                record = mpdb_projects.archive_scene(folder, source_id, project_id,
                    f"原工作台工程 {project_id}", keep_existing_name=True)
                print(json.dumps({"工程":str(project_id), "模式":record["mode"], "版本":record["version"]}, ensure_ascii=False))
            except (HTTPException, OSError, ValueError) as exc:
                print(f"{project_id} 未恢复：{getattr(exc, 'detail', str(exc))}", file=sys.stderr)
                failed += 1
    return failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="旧服务使用的 meta3d-mpdb-projects 目录")
    args = parser.parse_args()
    sys.exit(1 if recover(args.directory) else 0)
