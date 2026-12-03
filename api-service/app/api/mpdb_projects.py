"""一次保存原始传播数据，分别生成可下载的离线工程输入包。"""

import io
import hashlib
import json
import logging
import lzma
import os
from datetime import datetime, timezone
from pathlib import Path
import signal
import stat
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Literal
from uuid import UUID, uuid4
import zipfile
import zlib
import numpy as np

from dotenv import dotenv_values
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

# 保持公开的 multipart 文件契约：客户端应发送原始字节，而不是 JSON 字符串。
# 显式声明仅影响接口说明，不替换 FastAPI 对上传文件的读取、校验和大小限制。
class MultipartFile(UploadFile):
    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        return {"type": "string", "format": "binary"}

router = APIRouter(prefix="/channel-assets/mpdb-projects", tags=["Channel Asset"])
ROOT = Path(__file__).resolve().parents[3]
LIMIT = 256 * 1024**2
logger = logging.getLogger(__name__)


def offline_modules():
    # 只有离线工作台依赖仓库顶层的脚本；独立 API 镜像仍能启动和使用其他功能。
    scripts = ROOT / "scripts"
    if not (scripts / "mpdb_workbench.py").is_file():
        raise HTTPException(503, "当前服务未安装 MPDB 离线计算脚本，请使用配有离线工作台的部署。")
    if str(scripts) not in sys.path:
        sys.path.append(str(scripts))
    try:
        import mpdb_playback
        import mpdb_conducted_project
    except ImportError as exc:
        logger.warning("无法加载 MPDB 离线脚本：%s", exc)
        raise HTTPException(503, "当前服务的 MPDB 离线计算组件不完整，请检查部署。") from exc
    return mpdb_playback, mpdb_conducted_project


class SourceTiming(BaseModel):
    tx_ports: list[int]
    rx_ports: list[int]
    max_abs_doppler_hz: float | None = None
    plan_sha256: str | None = None
    frame_ids: list[int]
    distances_m: list[float | None]
    source_times_s: list[float] | None
    time_source: str | None


class ImportedSource(BaseModel):
    source_id: UUID
    source_sha256: str
    timing: SourceTiming
    clustering: Literal["matched", "missing", "supplied"]


class BuiltProject(BaseModel):
    download_url: str
    asc_count: int
    manifests: dict[str, dict]
    results: dict | None = None
    evidence: dict | None = None


class BuildParameters(BaseModel):
    model_config = {"extra": "forbid"}
    chamber_sha256: str | None = None
    installation: dict | None = None
    mode: Literal["conducted", "ota"]
    clustering_method: Literal["delay_bins"] | None = None
    speed_m_s: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    rate_quality: Literal["standard", "dense"] = "standard"
    segment_durations_s: list[float] | None = None


def storage():
    directory = Path(tempfile.gettempdir()) / "meta3d-mpdb-projects"
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def channel_data_root():
    from app.config import settings
    return settings.meta3d_channel_data_dir


def project_storage():
    directory = channel_data_root() / "mpdb-projects"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


@router.post("/import", response_model=ImportedSource)
def import_source(file: UploadFile = File(...), members: UploadFile | None = File(None),
                  plan_manifest: UploadFile | None = File(None)):
    playback, conducted = offline_modules()
    base = project_storage()
    ident = uuid4()
    folder = base / str(ident)
    folder.mkdir()
    try:
        archive = folder / "source.zip"
        with archive.open("wb") as output:
            while chunk := file.file.read(1024**2):
                if output.tell() + len(chunk) > LIMIT:
                    raise ValueError("原始压缩包超过 256 MiB")
                output.write(chunk)
        with zipfile.ZipFile(archive) as outer:
            matches = [i for i in outer.infolist() if i.filename == "R0B0S0D.mpdb"]
            if len(matches) != 1 or matches[0].file_size > LIMIT:
                raise ValueError(
                    "压缩包须包含一份下行 R0B0S0D.mpdb，大小不超过 256 MiB"
                )
            raw = outer.read(matches[0])
            digest = hashlib.sha256(raw).hexdigest()
            with zipfile.ZipFile(io.BytesIO(raw)) as db:
                if len(db.namelist()) != len(set(db.namelist())):
                    raise ValueError("传播数据库中存在同名文件，无法确认分片来源")
                if sum(i.file_size for i in db.infolist()) > 512 * 1024**2:
                    raise ValueError("解压后的下行数据超过 512 MiB")
                desc = json.loads(db.read("mpdb.json"))
                meta = desc["meta"]
                platform = meta["lauraycsPlatform"]
                if platform["direction"] != "downlink":
                    raise ValueError("工程需要下行传播数据")
                if (
                    platform.get("angleCoordinateSystem") != "GCS"
                    or meta.get("mode") != "CIR"
                    or meta.get("numFrequency") != 1
                ):
                    raise ValueError(
                        "当前支持采用全局角度坐标、单一载频的信道冲激响应数据"
                    )
                plan_raw = None
                if plan_manifest is not None:
                    plan_raw = plan_manifest.file.read(8 * 1024**2 + 1)
                    if len(plan_raw) > 8 * 1024**2:
                        raise ValueError("链路计算清单超过 8 MiB")
                timing = playback.inspect_timing(db, desc, plan_raw)
                if members is not None:
                    link_ids = conducted.column(db, desc, "LINK", "LINK_ID").ravel()
        if plan_raw is not None:
            (folder / "compute-link-plan.manifest.json").write_bytes(plan_raw)
        (folder / "timing.json").write_text(json.dumps(timing, allow_nan=False))
        known = ROOT / "docs/evidence/imt-three/members.npz"
        clustering = "missing"
        if known.is_file():
            with np.load(known, allow_pickle=False) as data:
                if str(data["source_sha256"]) == digest:
                    clustering = "matched"
        if members is not None:
            with (folder / "members.npz").open("xb") as dest:
                while chunk := members.file.read(1024**2):
                    if dest.tell() + len(chunk) > 32 * 1024**2:
                        raise ValueError("成员表超过 32 MiB")
                    dest.write(chunk)
            conducted.validate_members_container(dest.name, link_ids)
            with np.load(dest.name, allow_pickle=False) as data:
                if str(data["source_sha256"]) != digest:
                    raise ValueError("上传的聚簇结果不属于这份下行数据")
            clustering = "supplied"
        return {"source_id": str(ident), "source_sha256": digest, "timing":timing, "clustering":clustering}
    except (
        OSError,
        EOFError,
        AttributeError,
        RuntimeError,
        KeyError,
        TypeError,
        ValueError,
        zipfile.BadZipFile,
    ) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(422, f"无法导入下行 MPDB：{exc}") from exc


def worker_environment(root: Path):
    env = os.environ.copy()
    config = root / "channel-engine-service/.env"
    local = dotenv_values(config, interpolate=False) if config.is_file() else {}
    env.pop("HYPERRT_PATH", None)
    if "CHANNEL_ENGINE_PATH" not in env and local.get("CHANNEL_ENGINE_PATH"):
        env["CHANNEL_ENGINE_PATH"] = local["CHANNEL_ENGINE_PATH"]
    engine = Path(env.get("CHANNEL_ENGINE_PATH", ""))
    if not engine.is_absolute() or not (engine / "mimo_ota_simulator").is_dir():
        raise HTTPException(503, "找不到信道引擎。请在 channel-engine-service/.env 中设置 CHANNEL_ENGINE_PATH 为引擎的绝对路径；启动环境中的同名设置优先。")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(engine), env.get("PYTHONPATH"))))
    return env


def run_worker(command, env):
    with subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=(os.name == "posix"),
    ) as worker:
        try:
            _, message = worker.communicate(timeout=1800)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(worker.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(worker.pid)],
                        capture_output=True, timeout=15, check=True,
                    )
                except (OSError, subprocess.SubprocessError):
                    worker.kill()
                    raise HTTPException(
                        503, "离线计算已超时，子进程退出未经确认，请检查计算主机"
                    )
            worker.kill()
            worker.wait(timeout=15)
            raise
        return worker.returncode, message


def checked_manifest(directory: Path, role: str, expected: int):
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        links = manifest["links"]
        if not isinstance(links, list):
            raise ValueError
        declared = {link["file"] for link in links}
        if not all(isinstance(name, str) for name in declared):
            raise ValueError
    except (FileNotFoundError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(500, f"{role} 工程清单缺失或文件名列表无效") from exc

    actual = {path.name for path in directory.iterdir()
              if path.is_file() and path.suffix.lower() == ".asc"}
    problems = []
    if len(links) != expected or len(declared) != expected or len(actual) != expected:
        problems.append(f"预期 {expected} 条通路，清单有 {len(links)} 条记录、"
                        f"{len(declared)} 个不同文件名，目录有 {len(actual)} 个 ASC 文件")
    if missing := declared - actual:
        problems.append("缺少文件：" + "、".join(sorted(missing)))
    if extra := actual - declared:
        problems.append("额外文件：" + "、".join(sorted(extra)))
    if problems:
        raise HTTPException(500, f"{role} 工程未发布。" + "。".join(problems))
    return manifest


def source_chamber_geometry(folder, installation=None):
    from app.db.database import SessionLocal
    from app.services.mpdb_chamber import chamber_geometry

    if not (folder / "source.zip").is_file():
        raise HTTPException(404, "未找到原始 MPDB 导入记录，请核对服务数据目录或重新导入")
    _, conducted = offline_modules()
    try:
        with zipfile.ZipFile(folder / "source.zip") as outer:
            with zipfile.ZipFile(io.BytesIO(outer.read("R0B0S0D.mpdb"))) as db:
                frequencies = np.unique(conducted.column(db, json.loads(db.read("mpdb.json")), "LINK", "FREQUENCY"))
                if len(frequencies) != 1 or not np.isfinite(frequencies[0]) or frequencies[0] <= 0:
                    raise ValueError("无法确定唯一的有效载频")
        with SessionLocal() as session:
            timing = json.loads((folder / "timing.json").read_text())
            return chamber_geometry(session, float(frequencies[0]) / 1e6, timing["tx_ports"], installation)
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(422, f"当前暗室无法生成空口工程：{exc}") from exc


@router.get("/{source_id}/ota-chamber")
def preview_ota_chamber(source_id: UUID):
    return source_chamber_geometry(project_storage() / str(source_id))


@router.post("/{source_id}/ota-chamber")
def preview_installed_chamber(source_id: UUID, installation: dict):
    return source_chamber_geometry(project_storage() / str(source_id), installation)


@router.post(
    "/{source_id}/build", response_model=BuiltProject, response_model_exclude_none=True
)
def build_project(source_id: UUID, params: BuildParameters):
    folder = project_storage() / str(source_id)
    archive = folder / "source.zip"
    if not archive.is_file():
        raise HTTPException(404, "未找到原始 MPDB 导入记录，请核对服务数据目录或重新导入")
    clocks, _ = offline_modules()
    os.utime(folder, None)
    ident = uuid4()
    engine_python = ROOT / "channel-engine-service/.venv/bin/python"
    python = str(engine_python) if engine_python.is_file() else sys.executable
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        output = stage / "project"
        arguments = ["-", "-", params.clustering_method or "auto"]
        if params.mode == "ota":
            timing_path = folder / "timing.json"
            if not timing_path.is_file():
                raise HTTPException(409, "此导入记录没有时间检查结果，请重新导入")
            try:
                playback = clocks.resolve_playback(json.loads(timing_path.read_text()), params.speed_m_s,
                                            params.segment_durations_s, params.rate_quality)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            playback_path = stage / "playback.json"
            playback_path.write_text(json.dumps(playback, allow_nan=False))
            arguments = [str(playback_path)]
        elif (folder / "members.npz").is_file():
            arguments.append(str(folder / "members.npz"))
        env = worker_environment(ROOT)
        if params.mode == "ota":
            layout = source_chamber_geometry(folder, params.installation)
            if params.chamber_sha256 != layout["configuration_sha256"]:
                raise HTTPException(409, "当前暗室配置或校准已改变，请重新核对后再生成")
            geometry = stage / "probe_geometry.json"
            geometry.write_text(json.dumps(layout, ensure_ascii=False, allow_nan=False))
            probes = layout["probe_azimuth_zenith_deg"]
            arguments.append(str(geometry))

        try:
            code, message = run_worker(
                [
                    python,
                    str(ROOT / "scripts/mpdb_workbench.py"),
                    str(archive),
                    str(output),
                    params.mode,
                    *arguments,
                ],
                env=env,
            )
            if code == 3 and params.mode == "conducted":
                raise HTTPException(409, "未找到同源成员表，请选择聚簇方式。")
            if code:
                logger.warning("信道工程生成失败：%s", message[-2000:])
                message = message.strip().splitlines()
                raise HTTPException(
                    422, message[-1][:500] if message else "计算程序未生成工程"
                )
            layout = json.loads((folder / "timing.json").read_text())
            if not layout.get("tx_ports") or not layout.get("rx_ports"):
                raise HTTPException(409, "此导入记录缺少端口配置，请重新导入")
            transmit = layout["tx_ports"]
            if params.mode == "conducted":
                paths = {(t, r) for t in transmit for r in layout["rx_ports"]}
                keys = ("tx", "rx")
                directories = {"conducted": output}
            else:
                paths = {(t, p, pol) for t in transmit for p in range(len(probes))
                         for pol in ("theta", "phi")}
                keys = ("tx", "probe", "polarization")
                directories = {role: output / role for role in ("baseline", "dynamic")}
            manifests = {}
            for role, directory in directories.items():
                manifest = checked_manifest(directory, role, len(paths))
                if role != "conducted" and manifest.get("geometry") != json.loads(geometry.read_text()):
                    raise HTTPException(500, "工程使用的探头布局与本次暗室配置不符")
                if {tuple(link.get(k) for k in keys) for link in manifest["links"]} != paths:
                    raise HTTPException(500, f"{role} 工程清单中的端口与预期通路不符")
                for link in manifest["links"]:
                    name = (f"R0B0S0D_TX{link['tx']}_RX{link['rx']}_H.asc" if role == "conducted"
                            else f"TX{link['tx']}_PROBE{link['probe']:02d}_{link['polarization']}.asc")
                    if link["file"] != name:
                        raise HTTPException(500, f"{role} 工程端口与文件名不符，预期 {name}")
                manifests[role] = manifest
            primary = "conducted" if params.mode == "conducted" else "dynamic"
            result = {
                "download_url": f"/api/v1/channel-assets/mpdb-projects/{source_id}/{ident}.zip",
                "asc_count": len(manifests[primary]["links"]),
                "manifests": manifests,
            }
            if params.mode == "conducted":
                for key in ("results", "evidence"):
                    try:
                        document = json.loads((output / f"{key}.json").read_text(encoding="utf-8"))
                    except (FileNotFoundError, ValueError):
                        continue
                    if isinstance(document, dict):
                        result[key] = document
            package = shutil.make_archive(str(stage / "package"), "zip", output)
            # 生成记录在包外，不改变任何工程内容或版本摘要。先发布记录，再使包可见。
            stamp = stage / "generated-at"
            stamp.write_text(datetime.now(timezone.utc).isoformat(), encoding="ascii")
            stamp.replace(folder / f"{ident}.generated-at")
            Path(package).replace(folder / f"{ident}.zip")
            return result
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(503, "离线计算超时，请检查数据量和计算环境") from exc


@router.get(
    "/{source_id}/{project_id}.zip",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
def download_project(source_id: UUID, project_id: UUID):
    path = project_storage() / str(source_id) / f"{project_id}.zip"
    saved = [row for row in list_project_scenes()
             if scene_has_project(row, source_id, project_id)]
    if saved:
        digests = {row.get("package_sha256") for row in saved}
        if len(digests) != 1:
            raise HTTPException(409, "同一工程编号对应多个文件摘要，请核对归档")
        digest = digests.pop()
        candidates = [path] + [_scene_library() / row["source_sha256"] / row["version"] / "project.zip"
                               for row in saved if row["available"]]
        path = next((p for p in candidates if p.is_file() and _file_digest(p) == digest), None)
        if path is None:
            raise HTTPException(409, "找不到与登记摘要一致的工程包，请从备份恢复")
    elif not path.is_file():
        raise HTTPException(404, "未找到该工程包，请核对持久数据目录或已保存的场景版本")
    return FileResponse(
        path, filename=f"MPDB-{project_id}.zip", media_type="application/zip"
    )


@router.post("/port-evidence", response_class=FileResponse, responses={
    200: {"content": {"application/json": {"schema": {"type": "object"}}},
          "description": "下载含摘要、分析参数和逐帧记录的完整结果"}
})
def analyze_port_evidence(archive: UploadFile, bandwidth_mhz: float = Form(..., gt=0, le=10000, allow_inf_nan=False),
                          points: int = Form(..., ge=3, le=257), members: UploadFile | None = File(None),
                          expected: UploadFile | None = File(None),
                          amplitude_floor: float | None = Form(None, gt=0, allow_inf_nan=False)):
    """只读核对各端口的成员，再比较同一批成员的两种时延。"""
    from starlette.background import BackgroundTask
    from app.services.channel_generation.mpdb_input import _archive

    if points % 2 == 0:
        raise HTTPException(422, "频点数须为包含中心和两端带边的奇数。")
    script = ROOT / "scripts/mpdb_port_evidence.py"
    if not script.is_file():
        raise HTTPException(503, "当前部署缺少端口分析脚本。")
    temporary = tempfile.TemporaryDirectory(prefix="mpdb-port-evidence-")
    directory = Path(temporary.name)
    output = directory / "port-evidence.json"
    command = [sys.executable, str(script), "--bandwidth-mhz", str(bandwidth_mhz),
               "--points", str(points), "--output", str(output)]
    try:
        if amplitude_floor is not None:
            command.extend(["--amplitude-floor", str(amplitude_floor)])
        for upload, option, name, limit in (
            (archive, "--archive", "source.zip", LIMIT),
            (members, "--members", "members.npz", 32 * 1024**2),
            (expected, "--expected", "results.json", 32 * 1024**2),
        ):
            if upload is None:
                continue
            path = directory / name
            with path.open("xb") as dest:
                while chunk := upload.file.read(1024**2):
                    if dest.tell() + len(chunk) > limit:
                        raise ValueError(f"{name} 超过 {limit // 1024**2} MiB")
                    dest.write(chunk)
            command.extend([option, str(path)])
        with _archive((directory / "source.zip").read_bytes()) as outer:
            with _archive(outer.read("R0B0S0D.mpdb")):
                pass
        if members is not None:
            with _archive((directory / "members.npz").read_bytes()) as container:
                if sum(entry.file_size for entry in container.infolist()) > 128 * 1024**2:
                    raise ValueError("解压后的成员表超过 128 MiB")
        env = worker_environment(ROOT)

        env.pop("HYPERRT_PATH", None)
        code, message = run_worker(command, env)
        if code:
            logger.warning("端口离线分析失败：%s", message[-2000:])
            raise HTTPException(422, "分析未完成，请检查原始数据和配套记录。")
        if not output.is_file():
            raise HTTPException(502, "分析程序未返回结果文件。")
        return FileResponse(output, filename=output.name, media_type="application/json",
                            background=BackgroundTask(temporary.cleanup))
    except (ValueError, KeyError, zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError) as exc:
        temporary.cleanup()
        raise HTTPException(422, f"无法读取分析文件：{exc}") from exc
    except subprocess.TimeoutExpired as exc:
        temporary.cleanup()
        raise HTTPException(504, "端口分析超时。") from exc
    except Exception:
        temporary.cleanup()
        raise


@router.post('/comparisons')
def compare_existing_channels(
    archive: UploadFile = File(...), asc: UploadFile = File(...), members: UploadFile = File(...),
    bandwidth_mhz: float = Form(100, gt=0, le=10000, allow_inf_nan=False),
    points: int = Form(41, ge=3, le=257),
    amplitude_floor: float = Form(1e-8, gt=0, allow_inf_nan=False),
):
    """比较已有文件，返回摘要及独立下载，不修改工程或设备。"""
    if points % 2 == 0:
        raise HTTPException(422, '频点数须为包含中心频点的奇数。')
    script = ROOT / 'scripts/mpdb_comparison.py'
    if not script.is_file():
        raise HTTPException(503, '当前部署缺少已有信道比较组件。')
    base = storage()
    for old in base.glob('comparison-*.zip'):
        if old.stat().st_mtime < time.time() - 86400:
            old.unlink(missing_ok=True)
    ident = uuid4()
    with tempfile.TemporaryDirectory(prefix='mpdb-comparison-') as tmp:
        stage = Path(tmp)
        command = [sys.executable, str(script), '--output', str(stage/'result'),
            '--bandwidth-mhz', str(bandwidth_mhz), '--points', str(points),
            '--amplitude-floor', str(amplitude_floor)]
        try:
            for upload, option, limit in ((archive,'archive',LIMIT),(asc,'asc',LIMIT),(members,'members',32*1024**2)):
                local = stage/option
                with local.open('xb') as dest:
                    while chunk := upload.file.read(1024**2):
                        if dest.tell()+len(chunk) > limit:
                            raise ValueError(f'{option} 文件超过允许大小')
                        dest.write(chunk)
                command.extend(['--'+option,str(local)])
            env = worker_environment(ROOT)

            env.pop('HYPERRT_PATH',None)
            python = ROOT/'channel-engine-service/.venv/bin/python'
            if python.is_file():
                command[0] = str(python)
            code,message = run_worker(command,env)
            if code:
                logger.warning('已有信道比较失败：%s',message[-2000:])
                raise HTTPException(422,'比较未完成，请检查同源成员表、八路 ASC、载频、极化和源帧依据。')
            result = stage/'result'
            summary = json.loads((result/'summary.json').read_text(encoding='utf-8'))
            if (summary.get('schema') != 'mpdb-comparison/1' or summary.get('formal_verdict') is not None
                    or summary.get('alignment_status') != 'unverified'):
                raise HTTPException(502,'比较程序返回的分析状态无效。')
            package = stage/'package.zip'
            with zipfile.ZipFile(package,'w',compression=zipfile.ZIP_DEFLATED) as z:
                for name in ('summary.json','report.json','points.csv'):
                    z.write(result/name,name)
            # 只有所有结果文件齐全才发布；打包与移动在同一存储目录完成。
            destination = base/f'comparison-{ident}.zip'
            with tempfile.NamedTemporaryFile(dir=base,delete=False) as target:
                unpublished = Path(target.name)
                try:
                    with package.open('rb') as source:
                        shutil.copyfileobj(source,target)
                    target.flush()
                    unpublished.replace(destination)
                finally:
                    unpublished.unlink(missing_ok=True)
            prefix = f'/api/v1/channel-assets/mpdb-projects/comparisons/{ident}'
            return dict(**summary,comparison_id=str(ident),download_url=prefix+'/report.zip',points_url=prefix+'/points.csv')
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(504,'已有信道比较超时。') from exc
        except (OSError,ValueError,KeyError,zipfile.BadZipFile) as exc:
            raise HTTPException(422,f'无法完成文件比较：{exc}') from exc


@router.get('/comparisons/{comparison_id}/{artifact}')
def download_channel_comparison(comparison_id: UUID, artifact: Literal['report.zip','points.csv']):
    from fastapi.responses import Response
    path = storage()/f'comparison-{comparison_id}.zip'
    if not path.is_file() or path.stat().st_mtime < time.time()-86400:
        raise HTTPException(404,'比较结果不存在或已过期，请重新比较。')
    if artifact == 'report.zip':
        return FileResponse(path,filename=f'channel-comparison-{comparison_id}.zip',media_type='application/zip')
    with zipfile.ZipFile(path) as package:
        data = package.read('points.csv')
    return Response(data,media_type='text/csv; charset=utf-8',headers={
        'Content-Disposition':f'attachment; filename="channel-comparison-{comparison_id}.csv"'})


@router.post('/budget-comparisons')
def compare_tap_budgets(
    archive: MultipartFile = File(...), members: MultipartFile = File(...),
    bandwidth_mhz: float = Form(100, gt=0, le=10000, allow_inf_nan=False),
    points: int = Form(41, ge=3, le=257),
    amplitude_floor: float = Form(1e-8, gt=0, allow_inf_nan=False),
):
    """比较已有文件，返回摘要及独立下载，不修改工程或设备。"""
    if points % 2 == 0:
        raise HTTPException(422, '频点数须为包含中心频点的奇数。')
    script = ROOT / 'scripts/mpdb_budget.py'
    if not script.is_file():
        raise HTTPException(503, '当前部署缺少固定成员预算比较组件。')
    base = storage()
    for old in base.glob('budget-comparison-*.zip'):
        if old.stat().st_mtime < time.time() - 86400:
            old.unlink(missing_ok=True)
    ident = uuid4()
    with tempfile.TemporaryDirectory(prefix='mpdb-budget-comparison-') as tmp:
        stage = Path(tmp)
        command = [sys.executable, str(script), '--output', str(stage/'result'),
            '--bandwidth-mhz', str(bandwidth_mhz), '--points', str(points),
            '--amplitude-floor', str(amplitude_floor)]
        try:
            for upload, option, limit in ((archive,'archive',LIMIT),(members,'members',32*1024**2)):
                local = stage/option
                with local.open('xb') as dest:
                    while chunk := upload.file.read(1024**2):
                        if dest.tell()+len(chunk) > limit:
                            raise ValueError(f'{option} 文件超过允许大小')
                        dest.write(chunk)
                command.extend(['--'+option,str(local)])
            env = worker_environment(ROOT)

            env.pop('HYPERRT_PATH',None)
            python = ROOT/'channel-engine-service/.venv/bin/python'
            if python.is_file():
                command[0] = str(python)
            code,message = run_worker(command,env)
            if code:
                logger.warning('固定成员预算比较失败：%s',message[-2000:])
                raise HTTPException(422,'比较未完成，请检查同源成员表、原始 MPDB 和源帧依据。')
            result = stage/'result'
            summary = json.loads((result/'summary.json').read_text(encoding='utf-8'))
            if (summary.get('schema') != 'mpdb-budget/1' or summary.get('formal_verdict') is not None
                    or summary.get('alignment_status') != 'unverified'):
                raise HTTPException(502,'比较程序返回的分析状态无效。')
            package = stage/'package.zip'
            with zipfile.ZipFile(package,'w',compression=zipfile.ZIP_DEFLATED) as z:
                for name in ('summary.json','report.json','points.csv'):
                    z.write(result/name,name)
            # 只有所有结果文件齐全才发布；打包与移动在同一存储目录完成。
            destination = base/f'budget-comparison-{ident}.zip'
            with tempfile.NamedTemporaryFile(dir=base,delete=False) as target:
                unpublished = Path(target.name)
                try:
                    with package.open('rb') as source:
                        shutil.copyfileobj(source,target)
                    target.flush()
                    unpublished.replace(destination)
                finally:
                    unpublished.unlink(missing_ok=True)
            prefix = f'/api/v1/channel-assets/mpdb-projects/budget-comparisons/{ident}'
            return dict(**summary,comparison_id=str(ident),download_url=prefix+'/report.zip',points_url=prefix+'/points.csv')
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(504,'固定成员预算比较超时。') from exc
        except (OSError,ValueError,KeyError,zipfile.BadZipFile) as exc:
            raise HTTPException(422,f'无法完成文件比较：{exc}') from exc


@router.get('/budget-comparisons/{comparison_id}/{artifact}')
def download_budget_comparison(comparison_id: UUID, artifact: Literal['report.zip','points.csv']):
    from fastapi.responses import Response
    path = storage()/f'budget-comparison-{comparison_id}.zip'
    if not path.is_file() or path.stat().st_mtime < time.time()-86400:
        raise HTTPException(404,'比较结果不存在或已过期，请重新比较。')
    if artifact == 'report.zip':
        return FileResponse(path,filename=f'channel-budget-comparison-{comparison_id}.zip',media_type='application/zip')
    with zipfile.ZipFile(path) as package:
        data = package.read('points.csv')
    return Response(data,media_type='text/csv; charset=utf-8',headers={
        'Content-Disposition':f'attachment; filename="channel-budget-comparison-{comparison_id}.csv"'})


@router.post('/purpose-evaluations')
def evaluate_channel_purpose(
    archive: MultipartFile = File(...), members: MultipartFile = File(...),
    asc: MultipartFile | None = File(None),
    bandwidth_mhz: float = Form(100, gt=0, le=10000, allow_inf_nan=False),
    points: int = Form(41, ge=3, le=257),
    amplitude_floor: float = Form(1e-8, gt=0, allow_inf_nan=False),
    selection_start: int = Form(0, ge=0), selection_end: int = Form(25, ge=0),
    holdout_start: int = Form(26, ge=0), holdout_end: int | None = Form(None, ge=0, description="省略时采用实际源帧与上传ASC实际恢复范围的共同末帧；显式不可用帧会被拒绝。"),
    objective: Literal['phase','matrix'] = Form('phase'),
    mode: Literal['conducted','ota'] = Form('conducted'),
    tap_budget_max: int = Form(31, ge=1, le=31),
    matrix_nmse_p95_max: float = Form(1., ge=0, allow_inf_nan=False),
    phase_error_p95_max_deg: float = Form(60., ge=0, le=180, allow_inf_nan=False),
    manual_candidate: Literal['independent-24','independent-26','independent-31','shared-24','shared-26','shared-31','existing-asc'] | None = Form(None),
):
    """比较已有文件，返回摘要及独立下载，不修改工程或设备。"""
    if manual_candidate == 'existing-asc' and asc is None:
        raise HTTPException(422, '人工选择已有 ASC 时须上传真实 ASC 压缩包。')
    if not (selection_start <= selection_end < holdout_start and holdout_start == selection_end + 1 and (holdout_end is None or holdout_start <= holdout_end)):
        raise HTTPException(422, '选择集和留出集须为相邻、不重叠的连续源帧区间。')
    if points % 2 == 0:
        raise HTTPException(422, '频点数须为包含中心频点的奇数。')
    script = ROOT / 'scripts/mpdb_purpose.py'
    if not script.is_file():
        raise HTTPException(503, '当前部署缺少候选方案目的评估组件。')
    base = storage()
    for old in base.glob('purpose-evaluation-*.zip'):
        if old.stat().st_mtime < time.time() - 86400:
            old.unlink(missing_ok=True)
    ident = uuid4()
    with tempfile.TemporaryDirectory(prefix='mpdb-purpose-evaluation-') as tmp:
        stage = Path(tmp)
        command = [sys.executable, str(script), '--output', str(stage/'result'),
            '--bandwidth-mhz', str(bandwidth_mhz), '--points', str(points),
            '--amplitude-floor', str(amplitude_floor)]
        for key, value in dict(selection_start=selection_start,selection_end=selection_end,
                holdout_start=holdout_start,holdout_end=holdout_end,objective=objective,
                mode=mode,tap_budget_max=tap_budget_max,matrix_nmse_p95_max=matrix_nmse_p95_max,
                phase_error_p95_max_deg=phase_error_p95_max_deg).items():
            if value is not None:
                command.extend(['--'+key.replace('_','-'),str(value)])
        if manual_candidate is not None:
            command.extend(['--manual-candidate',manual_candidate])
        try:
            for upload, option, limit in ((archive,'archive',LIMIT),(members,'members',32*1024**2)):
                local = stage/option
                with local.open('xb') as dest:
                    while chunk := upload.file.read(1024**2):
                        if dest.tell()+len(chunk) > limit:
                            raise ValueError(f'{option} 文件超过允许大小')
                        dest.write(chunk)
                command.extend(['--'+option,str(local)])
            if asc is not None:
                local = stage/'asc'
                with local.open('xb') as dest:
                    while chunk := asc.file.read(1024**2):
                        if dest.tell()+len(chunk)>LIMIT:
                            raise ValueError('ASC 文件超过允许大小')
                        dest.write(chunk)
                command.extend(['--asc',str(local)])
            env = worker_environment(ROOT)

            env.pop('HYPERRT_PATH',None)
            python = ROOT/'channel-engine-service/.venv/bin/python'
            if python.is_file():
                command[0] = str(python)
            code,message = run_worker(command,env)
            if code:
                logger.warning('候选方案目的评估失败：%s',message[-2000:])
                raise HTTPException(422,'比较未完成，请检查同源成员表、原始 MPDB 和源帧依据。')
            result = stage/'result'
            summary = json.loads((result/'summary.json').read_text(encoding='utf-8'))
            if (summary.get('schema') != 'mpdb-purpose/1' or summary.get('formal_verdict') is not None
                    or summary.get('alignment_status') != 'unverified'
                    or summary.get('hardware_verified') is not False):
                raise HTTPException(502,'比较程序返回的分析状态无效。')
            package = stage/'package.zip'
            with zipfile.ZipFile(package,'w',compression=zipfile.ZIP_DEFLATED) as z:
                for name in ('summary.json','report.json','points.csv'):
                    z.write(result/name,name)
            # 只有所有结果文件齐全才发布；打包与移动在同一存储目录完成。
            destination = base/f'purpose-evaluation-{ident}.zip'
            with tempfile.NamedTemporaryFile(dir=base,delete=False) as target:
                unpublished = Path(target.name)
                try:
                    with package.open('rb') as source:
                        shutil.copyfileobj(source,target)
                    target.flush()
                    unpublished.replace(destination)
                finally:
                    unpublished.unlink(missing_ok=True)
            prefix = f'/api/v1/channel-assets/mpdb-projects/purpose-evaluations/{ident}'
            return dict(**summary,comparison_id=str(ident),download_url=prefix+'/report.zip',points_url=prefix+'/points.csv')
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(504,'候选方案目的评估超时。') from exc
        except (OSError,ValueError,KeyError,zipfile.BadZipFile) as exc:
            raise HTTPException(422,f'无法完成文件比较：{exc}') from exc




@router.get('/purpose-evaluations/{comparison_id}/{artifact}')
def download_purpose_evaluation(comparison_id: UUID, artifact: Literal['report.zip','points.csv']):
    from fastapi.responses import Response
    path = storage()/f'purpose-evaluation-{comparison_id}.zip'
    if not path.is_file() or path.stat().st_mtime < time.time()-86400:
        raise HTTPException(404,'比较结果不存在或已过期，请重新比较。')
    if artifact == 'report.zip':
        return FileResponse(path,filename=f'channel-purpose-evaluation-{comparison_id}.zip',media_type='application/zip')
    with zipfile.ZipFile(path) as package:
        data = package.read('points.csv')
    return Response(data,media_type='text/csv; charset=utf-8',headers={
        'Content-Disposition':f'attachment; filename="channel-purpose-evaluation-{comparison_id}.csv"'})


class SceneName(BaseModel):
    name: str = Field(min_length=1, max_length=160)


def _scene_library():
    return channel_data_root() / "road-scenes"


def scene_has_project(record, source_id, project_id):
    if (record["source_id"], record["project_id"]) == (str(source_id), str(project_id)):
        return True
    reference = (_scene_library() / record["source_sha256"] / record["version"] / "references"
                 / str(UUID(str(source_id))) / str(UUID(str(project_id))))
    return reference.is_file()


def _file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _generated_at(package):
    try:
        stamp = datetime.fromisoformat(package.with_suffix(".generated-at").read_text(encoding="ascii"))
    except FileNotFoundError:
        return None  # 旧包没有首次生成记录。登记时间和文件时间均不是它的替代值。
    if stamp.tzinfo is None:
        raise ValueError("工程生成时间缺少时区")
    return stamp.astimezone(timezone.utc).isoformat()


def _package_modified_at(package):
    try:
        info = package.stat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(info.st_mode):
        return datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
    return None


@router.post("/{source_id}/{project_id}/scene")
def register_scene(source_id: UUID, project_id: UUID, request: SceneName):
    """从已生成的包登记一个持久版本。来源摘要相同的版本归入同一道路场景。"""
    name = request.name.strip()
    if not name:
        raise HTTPException(422, "请输入道路场景名称")
    return archive_scene(project_storage() / str(source_id), source_id, project_id, name)


def _source_layout(timing):
    if not isinstance(timing, dict):
        raise ValueError("源帧时间清单应为对象")
    for key in ("tx_ports", "rx_ports", "frame_ids"):
        values = timing.get(key)
        if (not isinstance(values, list) or not values or not all(type(x) is int and x >= 0 for x in values)
                or len(set(values)) != len(values)):
            raise ValueError(f"源帧时间清单缺少有效的 {key}")
    return timing


def _read_source_evidence(folder):
    with zipfile.ZipFile(folder / "source.zip") as outer:
        entries = [i for i in outer.infolist() if i.filename == "R0B0S0D.mpdb"]
        if len(entries) != 1 or entries[0].file_size > LIMIT:
            raise ValueError("无法唯一确认原始下行 MPDB 或文件超出导入上限")
        raw = outer.read(entries[0])
    plan = folder / "compute-link-plan.manifest.json"
    if plan.is_symlink() or (plan.exists() and plan.stat().st_size > 8 * 1024**2):
        raise ValueError("配套链路计算清单无效")
    clocks, _ = offline_modules()
    with zipfile.ZipFile(io.BytesIO(raw)) as db:
        if len(db.namelist()) != len(set(db.namelist())) or sum(i.file_size for i in db.infolist()) > 512 * 1024**2:
            raise ValueError("原始下行 MPDB 内容重名或超过解压上限")
        timing = clocks.inspect_timing(db, json.loads(db.read("mpdb.json")), plan.read_bytes() if plan.exists() else None)
    return hashlib.sha256(raw).hexdigest(), timing


def _ota_clock(timing, manifest):
    clocks, _ = offline_modules()
    axis = manifest.get("source_times_s")
    if (not isinstance(axis, list) or len(axis) != len(timing["frame_ids"]) or not axis
            or not all(map(clocks.finite, axis)) or axis[0] != 0 or any(b <= a for a,b in zip(axis,axis[1:]))):
        raise ValueError("动态工程的逐帧时间与源帧数或顺序不符")
    header = manifest["header"]
    rate = header["rate_hz"]
    if not clocks.finite(rate) or rate <= 0 or len(clocks.output_grid(axis[-1], rate)) != header["cir_count"]:
        raise ValueError("动态工程的末帧时间与波形更新率、实际响应数量不符")
    source = manifest.get("time_source")
    if timing["source_times_s"] is not None:
        original = timing["source_times_s"]
        expected = [t - original[0] for t in original]
        if source != timing["time_source"]:
            raise ValueError("动态工程的时间来源与原始输入不符")
    elif source == "operator_constant_speed":
        expected = clocks.resolve_playback(timing, manifest.get("speed_m_s"), None, "standard")["source_times_s"]
    elif source == "operator_segment_durations":
        expected = axis  # 工程记录的是操作员填写的各段时长，不能当作原始轨迹时钟。
    elif source == "compute-link-plan.manifest.json:rtSampleTimesSeconds":
        return {"source_times_s":None, "time_source":None}  # 旧导入未保存配套清单，无法复核。
    else:
        raise ValueError("无法核对动态工程声明的时间来源")
    if expected != axis:
        raise ValueError("动态工程的逐帧时间与来源不符")
    return {"source_times_s":axis, "time_source":source}


def _verify_ota_archive(manifest, names, prefix, timing):
    geometry = manifest["geometry"]
    probes = geometry["probe_azimuth_zenith_deg"]
    baseline = prefix == "baseline/"
    frames = timing["frame_ids"]
    if manifest.get("source_frames_only") is not baseline:
        raise ValueError("OTA 基线与动态工程的文件角色不符")
    if (not isinstance(probes, list) or not probes or manifest.get("frame_ids", frames if baseline else None) != frames
            or (baseline and manifest["header"]["cir_count"] != len(frames))):
        raise ValueError("OTA 工程的源帧或探头列表不完整")
    expected = {(tx, probe, polarization) for tx in timing["tx_ports"]
                for probe in range(len(probes)) for polarization in ("theta", "phi")}
    declared = [(r["tx"], r["probe"], r["polarization"]) for r in manifest["links"]]
    if set(declared) != expected or len(declared) != len(expected):
        raise ValueError("OTA 工程缺少或重复发射口到探头极化的波形")
    expected_files = {f"{prefix}TX{t}_PROBE{p:02d}_{pol}.asc" for t,p,pol in expected}
    if expected_files != {n for n in names if n.startswith(prefix) and n.lower().endswith(".asc")}:
        raise ValueError("OTA 工程的实际 ASC 文件与探头映射不一致")
    for r in manifest["links"]:
        if r["file"] != f"TX{r['tx']}_PROBE{r['probe']:02d}_{r['polarization']}.asc":
            raise ValueError("OTA 工程的端口与文件名不一致")


def _ota_wave_digest(stream, header):
    digest = hashlib.sha256()
    lines = [stream.readline(64 * 1024) for _ in range(12)]
    for line in lines:
        digest.update(line)
    for index, key, unit in ((1, "cir_count", b"CIRs"), (2, "taps", b"Taps/CIR"),
                             (3, "carrier_hz", b"Carrier_Frequency"), (9, "rate_hz", b"CIR_Update_Rate")):
        parts = lines[index].split()
        if len(parts) != 2 or parts[1] != unit or float(parts[0]) != header[key]:
            raise ValueError("OTA 波形文件头与工程清单不一致")
    def data_rows():
        for line in stream:
            if not line.strip():
                raise ValueError("OTA 波形包含空白响应")
            digest.update(line)
            yield line

    samples = np.loadtxt(data_rows(), ndmin=2, comments=None)
    if samples.shape != (header["cir_count"], 3 * header["taps"]) or not np.isfinite(samples).all():
        raise ValueError("OTA 波形的有效响应数、抽头数或数值与工程清单不符")
    return digest.hexdigest()


def waveform_version(manifests, clock, package_digest):
    version = hashlib.sha256()
    for raw in manifests:
        version.update(hashlib.sha256(raw).digest())
    version.update(json.dumps([clock.get("source_times_s"), clock.get("time_source")],
                              allow_nan=False).encode())
    version.update(bytes.fromhex(package_digest))
    return version.hexdigest()


def archive_scene(folder, source_id, project_id, name, *, keep_existing_name=False):
    package = folder / f"{project_id}.zip"
    root = _scene_library()
    root.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            stage = Path(temporary) / "version"
            stage.mkdir()
            archived = stage / "project.zip"
            shutil.copyfile(package, archived)
            layout = _source_layout(json.loads((folder / "timing.json").read_text()))
            source, timing = _read_source_evidence(folder)
            if any(timing[k] != layout[k] for k in ("tx_ports", "rx_ports", "frame_ids")):
                raise ValueError("保存的端口或帧号与原始 MPDB 不符")
            if timing.get("plan_sha256") != layout.get("plan_sha256"):
                raise ValueError("配套链路计算清单的摘要与导入时不符")
            with zipfile.ZipFile(archived) as archive:
                names = archive.namelist()
                if len(names) != len(set(names)):
                    raise ValueError("工程包包含重名文件")
                roles = [""] if "manifest.json" in names else ["baseline/", "dynamic/"]
                manifests = []
                baseline_geometry = None
                for prefix in roles:
                    raw = archive.read(prefix + "manifest.json")
                    manifests.append(raw)
                    manifest = json.loads(raw)
                    mode = "ota" if prefix else "conducted"
                    digest = manifest["source_sha256"] if prefix else manifest["source"]["mpdb"]
                    if mode == "conducted":
                        pairs = [(item["tx"], item["rx"]) for item in manifest["links"]]
                        expected = [(tx, rx) for tx in timing["tx_ports"] for rx in timing["rx_ports"]]
                        if sorted(pairs) != sorted(expected) or manifest["frames"] != timing["frame_ids"]:
                            raise ValueError("传导工程的源帧或端口对不完整")
                    elif manifest["tx_ports"] != timing["tx_ports"] or manifest["rx_ports"] != timing["rx_ports"]:
                        raise ValueError("空口工程端口与原文件不一致")
                    if prefix:
                        _verify_ota_archive(manifest, names, prefix, timing)
                        if baseline_geometry is not None and manifest["geometry"] != baseline_geometry:
                            raise ValueError("OTA 基线与动态工程的探头布局不一致")
                        baseline_geometry = manifest["geometry"]
                    if (digest != source or manifest["mode"] != mode or manifest["direction"] != "downlink"
                            or any(manifest.get(k, timing[k]) != timing[k] for k in ("tx_ports", "rx_ports"))):
                        raise ValueError("工程来源、方向或端口与原文件不一致")
                    for row in manifest["links"]:
                        with archive.open(prefix + row["file"]) as stream:
                            actual_digest = (_ota_wave_digest(stream, manifest["header"]) if prefix
                                             else hashlib.file_digest(stream, "sha256").hexdigest())
                            if actual_digest != row["sha256"]:
                                raise ValueError("工程文件摘要不符：" + row["file"])
            clock = _ota_clock(timing, manifest) if mode == "ota" else timing
            package_digest = _file_digest(archived)
            key = waveform_version(manifests, clock, package_digest)
            record = dict(name=name, source_sha256=source, version=key, mode=mode, direction="downlink",
                          tx_ports=timing["tx_ports"], rx_ports=timing["rx_ports"],
                          source_frames=len(timing["frame_ids"]), carrier_hz=manifest["header"]["carrier_hz"],
                          time_source=clock.get("time_source"),
                          source_times_s=clock.get("source_times_s"), package_sha256=package_digest,
                          source_id=str(source_id), project_id=str(project_id), generated_at=_generated_at(package))
            (stage / "scene.json").write_text(json.dumps(record, ensure_ascii=False))
            target = root / source / key
            target.parent.mkdir(exist_ok=True)
            try:
                stage.rename(target)
            except OSError:
                if not (target / "scene.json").is_file():
                    raise
            saved = json.loads((target / "scene.json").read_text())
            if any(saved.get(k) != record[k] for k in record if k not in ("source_id", "project_id", "name", "generated_at")):
                raise ValueError("已有登记与核对过的工程身份不一致")
            installed = target / "project.zip"
            if not installed.exists() and archived.is_file():
                try:
                    os.link(archived, installed)
                except FileExistsError:
                    pass
            if _file_digest(installed) != package_digest:
                raise ValueError("持久目录中的工程包与登记摘要不一致")
            if not keep_existing_name and saved["name"] != name:
                raise HTTPException(409, f"此工程版本已登记为“{saved['name']}”")
            if (saved["source_id"], saved["project_id"]) != (str(source_id), str(project_id)):
                reference = target / "references" / str(source_id) / str(project_id)
                reference.parent.mkdir(parents=True, exist_ok=True)
                reference.touch(exist_ok=True)
            return saved
    except FileNotFoundError as exc:
        raise HTTPException(404, "工程包、原始 MPDB 或时间清单缺失，无法保存场景版本") from exc
    except (KeyError, TypeError, AttributeError, ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, f"道路场景登记失败：{exc}") from exc


def _directories(root, errors):
    """列出实际可读的目录；空目录与没有读取权限分别报告。"""
    try:
        return sorted(Path(item.path) for item in os.scandir(root) if item.is_dir(follow_symlinks=False))
    except FileNotFoundError:
        return []
    except OSError as exc:
        errors.append(f"无法读取工程目录 {root}：{exc.strerror}")
        return []


@router.get("/scenes")
def list_project_scenes():
    errors = []
    scenes = _saved_scenes(errors)
    if errors:
        raise HTTPException(409, "；".join(errors))
    return [scene for scene in scenes if scene.get("source_kind") != "standard_cdl_conducted"]


def _saved_scenes(errors):
    rows = []
    folders = (version for source in _directories(_scene_library(), errors)
               if len(source.name) == 64 for version in _directories(source, errors) if len(version.name) == 64)
    for folder in folders:
        path = folder / "scene.json"
        try:
            record = json.loads(path.read_text())
            if (not isinstance(record, dict) or record.get("mode") not in ("conducted", "ota")
                    or not isinstance(record.get("name"), str)
                    or not all(isinstance(record.get(k), list) and record[k] for k in ("tx_ports", "rx_ports"))
                    or not _valid_scene_count(record)):
                raise ValueError("缺少工程模式、名称、端口或帧数")
            UUID(record["source_id"])
            UUID(record["project_id"])
            if record["version"] != path.parent.name or record["source_sha256"] != path.parent.parent.name:
                raise ValueError("目录与来源不一致")
            record["package_modified_at"] = _package_modified_at(folder / "project.zip")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append(f"无法读取场景版本 {path}：{exc}")
            logger.error("道路场景登记损坏：%s (%s)", path, exc)
            continue
        record["available"] = record["package_modified_at"] is not None
        rows.append(record)
    return rows


def _valid_scene_count(record):
    # 标准模型在合成时钟上产生响应，并没有外部传播轨迹的“源帧”。
    field = "response_count" if record.get("source_kind") == "standard_cdl_conducted" else "source_frames"
    return type(record.get(field)) is int and record[field] > 0

@router.get("/scene-candidates")
def scene_candidates():
    return _generated_scenes([], project_storage())


def _generated_scenes(errors, root):
    candidates = []
    for folder in _directories(root, errors):
        try:
            UUID(folder.name)
            files = sorted(folder.iterdir())
        except ValueError:
            continue
        except OSError as exc:
            errors.append(f"无法读取工程目录 {folder}：{exc.strerror}")
            continue
        timing_path = folder / "timing.json"
        if timing_path not in files and not any(f.suffix == ".zip" and f.stem != "source" for f in files):
            continue
        try:
            source = UUID(timing_path.parent.name)
            timing = _source_layout(json.loads(timing_path.read_text()))
        except (OSError, ValueError) as exc:
            errors.append(f"无法读取工程时间清单 {timing_path}：{exc}")
            logger.warning("跳过损坏的工程时间清单 %s：%s", timing_path, exc)
            continue
        for package in (path for path in files if path.suffix == ".zip"):
            try:
                project = UUID(package.stem)
            except ValueError:
                continue
            try:
                with zipfile.ZipFile(package) as archive:
                    names = archive.namelist()
                    if "manifest.json" in names:
                        mode, filename = "conducted", "manifest.json"
                    elif {"baseline/manifest.json", "dynamic/manifest.json"}.issubset(names):
                        mode, filename = "ota", "dynamic/manifest.json"
                    else:
                        raise ValueError("未包含传导或 OTA 工程清单")
                    if archive.getinfo(filename).file_size > LIMIT:
                        raise ValueError("工程清单超过读取上限")
                    manifest = json.loads(archive.read(filename))
                    carrier = (manifest.get("header") or {}).get("carrier_hz")
                    if type(carrier) not in (int, float) or not 0 < carrier <= sys.float_info.max:
                        carrier = None
                generated_at = _generated_at(package)
                modified_at = _package_modified_at(package)
            except (OSError, ValueError, AttributeError, EOFError, RuntimeError,
                    zipfile.BadZipFile, zlib.error, lzma.LZMAError) as exc:
                errors.append(f"无法读取工程包 {package}：{exc}")
                continue
            source_digest = (manifest.get("source", {}).get("mpdb") if mode=="conducted" and isinstance(manifest.get("source"), dict)
                             else manifest.get("source_sha256"))
            candidates.append(dict(source_sha256=source_digest if isinstance(source_digest,str) else None, source_id=str(source), project_id=str(project), mode=mode,
                                   carrier_hz=carrier, generated_at=generated_at, package_modified_at=modified_at,
                                   tx_ports=timing["tx_ports"], rx_ports=timing["rx_ports"],
                                   source_frames=len(timing["frame_ids"])))
    return candidates
