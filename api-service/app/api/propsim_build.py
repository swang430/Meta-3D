"""准备 PROPSIM 构建资料并登记构建结果。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from sqlalchemy.orm import Session
from app.db.database import get_db
from app.services.road_test.device_projects import Digest
from app.services.road_test.propsim_build import BuildScope, read_plan, write_bundle
from app.services.road_test.propsim_return import BuildReturn, register_return

router = APIRouter(prefix="/road-test/propsim-build", tags=["Virtual Road Test"])


class PinnedBuildScope(BuildScope):
    handoff_sha256: Digest


@router.post("/preview")
def preview(scope: BuildScope, db: Session = Depends(get_db)):
    try:
        return read_plan(db, scope)[2]
    except (ValueError, OSError, KeyError, TypeError, BadZipFile) as exc:
        raise HTTPException(409, f"无法准备本次构建资料：{exc}") from exc


@router.post("/download", response_class=FileResponse)
def download(scope: PinnedBuildScope, db: Session = Depends(get_db)):
    directory = TemporaryDirectory(prefix="propsim-handoff-")
    try:
        archive, prefix, plan = read_plan(db, scope)
        if scope.handoff_sha256 != plan["handoff_sha256"]:
            raise ValueError("波形或实验室配置已变化，请重新核对预览。")
        path = Path(directory.name) / "PROPSIM.zip"
        write_bundle(path, archive, prefix, plan)
        return FileResponse(
            path,
            media_type="application/zip",
            filename=f"PROPSIM-{scope.version[:12]}.zip",
            background=BackgroundTask(directory.cleanup),
        )
    except (ValueError, OSError, KeyError, TypeError, BadZipFile) as exc:
        directory.cleanup()
        raise HTTPException(409, f"生成构建资料失败：{exc}") from exc
    except BaseException:
        directory.cleanup()
        raise


@router.post("/return")
def receive(result: BuildReturn, db: Session = Depends(get_db)):
    try:
        return register_return(db, result)
    except (ValueError, OSError, KeyError, TypeError, BadZipFile) as exc:
        raise HTTPException(409, f"构建结果未登记：{exc}") from exc
