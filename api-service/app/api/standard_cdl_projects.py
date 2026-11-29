"""从标准模型生成独立传导工程，原子发布到已有不可变工程版本库。"""
import hashlib
import json
import math
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from uuid import UUID, uuid5, NAMESPACE_URL
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.api import mpdb_projects as projects

router = APIRouter(prefix="/channel-assets/standard-cdl-projects", tags=["Channel Asset"])
_worker = threading.BoundedSemaphore()


class StandardConductedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=160)
    delay_spread_ns: float = Field(gt=0, le=10000, allow_inf_nan=False)
    speed_kmh: float = Field(ge=0, le=350, allow_inf_nan=False)
    duration_s: float = Field(ge=0.001, le=120, allow_inf_nan=False)
    seed: int = Field(ge=0, le=4294967295, strict=True)

    @property
    def clock_intervals(self):
        # 4 × 最大多普勒 × 时长 = 车速(km/h) × 时长(s) × 350/27。
        # 对界面实际提交的十进制值做一次精确向上取整，端点总数再加一。
        return max(1, math.ceil(Fraction(str(self.speed_kmh))*Fraction(str(self.duration_s))*350/27))

    @model_validator(mode="after")
    def bounded(self):
        if self.clock_intervals > 140_000:
            raise ValueError("每条通路最多 140001 个响应，请缩短时长或降低车速。")
        return self


class StandardConductedScene(BaseModel):
    name: str
    source_kind: str
    source_sha256: str
    version: str
    package_sha256: str
    source_id: UUID
    project_id: UUID
    mode: str
    direction: str
    tx_ports: list[int]
    rx_ports: list[int]
    carrier_hz: float
    response_count: int
    time_source: str
    model_settings: dict
    generated_at: AwareDatetime | None = None


def source_digest(settings):
    return hashlib.sha256(json.dumps(settings, sort_keys=True, allow_nan=False).encode()).hexdigest()


def publish(stage, waveforms, request, library):
    from app.api.road_test_conducted import mock_asset
    from app.utils.asc_file import inspect as inspect_asc

    manifest = json.loads((waveforms / "manifest.json").read_text())
    model = manifest["model_settings"]
    if (manifest.get("source_kind") != "standard_cdl_conducted"
            or any(model.get(k) != v for k,v in request.model_dump(exclude={"name"}).items())):
        raise ValueError("生成的标准模型设定与本次请求不一致。")
    asset = mock_asset(waveforms, request.name)
    header = manifest["header"]
    if (header["carrier_hz"] != 3.5e9 or header["taps"] != 24 or header["cir_count"] != request.clock_intervals+1
            or not math.isclose((header["cir_count"]-1)/header["rate_hz"], request.duration_s)
            or manifest["tx_ports"] != list(range(4)) or manifest["rx_ports"] != [0,1]):
        raise ValueError("生成的时钟、载频、抽头数或端口与标准工程请求不一致。")
    package = stage / "project.zip"
    with ZipFile(package, "w") as archive:
        for filename in ["manifest.json", *(r["file"] for r in asset["links"])]:
            if filename.endswith(".asc") and inspect_asc(waveforms/filename) != header:
                raise ValueError(f"{filename} 实际响应数据与工程清单不一致。")
            # 固定 ZIP 时间，重算相同输入不因系统时钟产生另一个版本。
            member = ZipInfo(filename)
            member.compress_type = ZIP_DEFLATED
            with archive.open(member, "w") as dest, (waveforms / filename).open("rb") as stream:
                shutil.copyfileobj(stream, dest, length=1024**2)
    source, version = source_digest(model), projects._file_digest(package)
    record = dict(name=request.name, source_kind="standard_cdl_conducted", source_sha256=source,
                  version=version, package_sha256=version, mode="conducted", direction="downlink",
                  source_id=str(uuid5(NAMESPACE_URL, "cdl-source:"+source)), project_id=str(uuid5(NAMESPACE_URL, "cdl-project:"+version)),
                  tx_ports=manifest["tx_ports"], rx_ports=manifest["rx_ports"], carrier_hz=manifest["header"]["carrier_hz"],
                  response_count=manifest["header"]["cir_count"], time_source=model["clock_source"], model_settings=model)
    # 首次发布的旁证不进入包或版本摘要；相同内容再次生成时以首份登记为准。
    saved = {**record, "generated_at": datetime.now(timezone.utc).isoformat()}
    (stage / "scene.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    target = library / source / version
    target.parent.mkdir(exist_ok=True)
    try:
        stage.rename(target)
    except OSError:
        if not target.is_dir():
            raise
        saved = json.loads((target / "scene.json").read_text())
        if (record != {k: v for k, v in saved.items() if k != "generated_at"}
                or version != projects._file_digest(target / "project.zip")
                or asset != mock_asset(target / "waveforms", request.name)):
            raise HTTPException(409, "相同版本已登记，名称或原文件不一致；请核对已有工程。")
    return saved


@router.post("", status_code=201, response_model=StandardConductedScene)
def generate_standard_conducted(request: StandardConductedRequest):
    env = projects.worker_environment(projects.ROOT)
    if not _worker.acquire(blocking=False):
        raise HTTPException(409, "另一个标准传导工程正在生成，请稍后重试。")
    try:
        library = projects._scene_library()
        library.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=library) as tmp:
            stage = Path(tmp) / "version"
            waves = stage / "waveforms"
            waves.mkdir(parents=True)
            python = projects.ROOT / "channel-engine-service/.venv/bin/python"
            code, error = projects.run_worker([
                str(python) if python.is_file() else sys.executable, str(projects.ROOT/"scripts/standard_cdl_conducted.py"),
                str(waves), json.dumps({**request.model_dump(exclude={"name"}), "clock_intervals": request.clock_intervals})], env)
            if code:
                detail = error.strip().splitlines()
                raise HTTPException(422, "端口波形生成失败：" + (detail[-1][:500] if detail else "未得到工程文件。"))
            return publish(stage, waves, request, library)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(503, "计算超时，未发布工程。") from exc
    except (KeyError, ValueError, OSError) as exc:
        raise HTTPException(500, f"生成文件或持久目录核对失败，未确认发布：{exc}") from exc
    finally:
        _worker.release()


@router.get("/{source}/{version}/package", response_class=FileResponse,
            responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
def download_standard_conducted(source: str, version: str):
    from app.services.road_test.road_project import RoadProjectReference
    from pydantic import ValidationError
    try:
        ref = RoadProjectReference(source_sha256=source, version=version)
    except ValidationError as exc:
        raise HTTPException(404, "找不到标准工程版本。") from exc
    path = projects._scene_library() / ref.source_sha256 / ref.version / "project.zip"
    if not path.is_file():
        raise HTTPException(404, "标准工程包缺失。")
    if projects._file_digest(path) != version:
        raise HTTPException(409, "工程包与版本摘要不一致。")
    return FileResponse(path, filename=f"CDL-C-{version[:12]}.zip", media_type="application/zip")
