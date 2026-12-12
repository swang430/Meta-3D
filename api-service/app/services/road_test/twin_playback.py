"""路线航点上的确定性演示模型与道路事件时间轴，只用于模拟回放。"""
import hashlib
import json
import math
import os
import socket
import sys
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from .run_settings import band_duplex, check_downlink_band
from .scene_edits import SceneEdits, apply_scene_edits

_PLAYBACK_BASIS_LABELS = {
    "timed_demo": "定时演示（软件模型，不冒充物理重放）",
    "source_spatiotemporal": "原始 RT 时空对应重放（仅模拟软件模型，不入正式判定）",
}

_ORIGIN_LABELS = {
    "rt_measured": "原 RT 实测",
    "statistical_model": "统计模型构造",
    "synthetic_demo": "软件演示生成",
    "operator_authored": "人工编排",
    "unverified": "来源未核验",
}

_SCOPE_HANDLING_NOTES = {
    "rt_embedded_propagation": "原 RT 传播已包含，软件模型不重复叠加遮挡或衰落。",
    "executed_traffic": "由数字孪生软件模型按时间轴执行（仅模拟，不入正式判定）。",
    "annotation_only": "纯时间线注记，不改变传播或业务。",
}


def _finite_speed(waypoint):
    velocity = waypoint.get("velocity") if isinstance(waypoint, dict) else None
    speed = velocity.get("speed_kmh") if isinstance(velocity, dict) else None
    return float(speed) if type(speed) in (int, float) and math.isfinite(speed) else None


def _resolve_trajectory_origin(route):
    declared = route.get("trajectory_origin")
    if declared in _ORIGIN_LABELS:
        return declared
    return "synthetic_demo" if route.get("type") == "generated" else "unverified"


def _default_event_scope(event):
    explicit = event.get("execution_scope")
    if explicit in _SCOPE_HANDLING_NOTES:
        return explicit
    if event.get("event_type") == "traffic_burst":
        return "executed_traffic"
    return "annotation_only"


_OPERATOR_TIME_SOURCES = frozenset(
    {
        "operator_constant_speed",
        "operator_segment_durations",
    }
)


def _find_server_mpdb_scene_record(source_sha256: str, project_id: str) -> dict | None:
    """在服务器持久化道路场景库中核验已导入的原始 RT（MPDB）工程记录。"""
    if len(source_sha256) != 64 or any(c not in "0123456789abcdef" for c in source_sha256.lower()):
        return None
    try:
        canonical_project_id = str(UUID(project_id))
    except (ValueError, AttributeError, TypeError):
        return None
    from app.api.mpdb_projects import _scene_library

    source_dir = _scene_library() / source_sha256.lower()
    if not source_dir.is_dir():
        return None
    for version_dir in sorted(source_dir.iterdir()):
        if not version_dir.is_dir() or len(version_dir.name) != 64:
            continue
        scene_file = version_dir / "scene.json"
        if not scene_file.is_file():
            continue
        try:
            record = json.loads(scene_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if record.get("source_kind") == "standard_cdl_conducted":
            continue
        if str(record.get("source_sha256") or "").lower() != source_sha256.lower():
            continue
        if str(record.get("project_id") or "") == canonical_project_id:
            return record
        refs_dir = version_dir / "references"
        if refs_dir.is_dir():
            for src_dir in refs_dir.iterdir():
                if not src_dir.is_dir():
                    continue
                try:
                    UUID(src_dir.name)
                except ValueError:
                    continue
                if (src_dir / canonical_project_id).is_file():
                    return record
    return None


def _has_verified_rt_source_evidence(route) -> tuple[bool, str | None]:
    """对照服务器已导入的原始 RT（MPDB）工程核验轨迹依据，不轻信客户端自填声明。"""
    ev = route.get("rt_source_evidence")
    if not isinstance(ev, dict):
        return False, "缺少关联的原始 RT 工程（MPDB）、源帧数与帧时刻清单"
    project_id = ev.get("mpdb_project_id")
    digest = ev.get("source_sha256")
    source_frames = ev.get("source_frames")
    frame_times = ev.get("frame_times_s")
    if not isinstance(project_id, str) or not project_id.strip():
        return False, "缺少原始 RT 工程标识（mpdb_project_id）"
    if not isinstance(digest, str) or len(digest.strip()) != 64 or any(c not in "0123456789abcdef" for c in digest.strip().lower()):
        return False, "原始 RT 工程摘要（source_sha256）须为 64 位十六进制 SHA-256"
    if type(source_frames) is not int or source_frames <= 0:
        return False, "原始 RT 源帧总数（source_frames）须为正整数"
    if not isinstance(frame_times, list) or not frame_times:
        return False, "缺少原始 RT 帧时刻清单（frame_times_s）"
    if not all(type(t) in (int, float) and math.isfinite(t) for t in frame_times):
        return False, "原始 RT 帧时刻清单包含非法数值"
    duration_s = route.get("duration_s")
    if type(duration_s) not in (int, float) or not math.isfinite(duration_s) or duration_s <= 0:
        return False, "路线时长无效，无法核验原始 RT 帧时刻清单"
    if (
        not all(0 <= t <= duration_s for t in frame_times)
        or frame_times != sorted(set(frame_times))
    ):
        return False, "原始 RT 帧时刻清单须在路线时长内严格递增"
    if len(frame_times) > source_frames:
        return False, "原始 RT 帧时刻清单长度超出源帧总数"
    waypoint_times = [wp.get("time_s") for wp in (route.get("waypoints") or []) if isinstance(wp, dict)]
    if not waypoint_times or any(
        type(t) not in (int, float) or not math.isfinite(t) for t in waypoint_times
    ):
        return False, "路线航点时刻缺失或无效，无法与原始 RT 帧时刻对齐"
    frame_time_set = {float(t) for t in frame_times}
    if any(float(t) not in frame_time_set for t in waypoint_times):
        return False, "航点时刻与原始 RT 帧时刻清单不一致，手填航点不能混入原始射线轨迹回放"

    # 服务器端权威真值核对：必须命中服务器已导入的原始 MPDB 场景记录
    saved_scene = _find_server_mpdb_scene_record(digest.strip().lower(), project_id.strip())
    if saved_scene is None:
        return False, "服务器端未找到与该工程标识（须为有效 UUID）和摘要一致的已导入原始 RT（MPDB）工程记录"
    saved_time_source = saved_scene.get("time_source")
    if (
        not isinstance(saved_time_source, str)
        or not saved_time_source.strip()
        or saved_time_source in _OPERATOR_TIME_SOURCES
        or saved_time_source.startswith("operator_")
    ):
        return False, (
            f"服务器已导入工程的时间来源（{saved_time_source or '未知'}）不是原始射线追踪时钟，"
            "不能作为原始 RT 时空对应重放"
        )
    saved_frames = saved_scene.get("source_frames")
    if type(saved_frames) is not int or saved_frames != source_frames:
        return False, "声明的源帧总数与服务器已导入的原始 RT 工程不一致"
    saved_times = saved_scene.get("source_times_s")
    if (
        not isinstance(saved_times, list)
        or not saved_times
        or not all(type(t) in (int, float) and math.isfinite(t) for t in saved_times)
    ):
        return False, "服务器已导入的原始 RT 工程缺少有效的源帧时间清单（source_times_s）"
    saved_time_set = {float(t) for t in saved_times}
    if any(float(t) not in saved_time_set for t in frame_times) or any(
        float(t) not in saved_time_set for t in waypoint_times
    ):
        return False, "航点或声明帧时刻与服务器已导入原始 RT 工程的源帧时间清单不一致"
    return True, None


def _build_trajectory_summary(route):
    origin = _resolve_trajectory_origin(route)
    rt_verified, rt_reason = _has_verified_rt_source_evidence(route)
    speeds = [s for wp in route["waypoints"] if (s := _finite_speed(wp)) is not None]
    min_speed = min(speeds) if speeds else None
    max_speed = max(speeds) if speeds else None
    variable_speed = bool(speeds and max_speed is not None and min_speed is not None and (max_speed - min_speed) > 1e-6)
    return {
        "trajectory_origin": origin,
        "trajectory_origin_label": _ORIGIN_LABELS[origin],
        "rt_source_verified": bool(origin == "rt_measured" and rt_verified),
        "rt_source_unverified_reason": None if (origin == "rt_measured" and rt_verified) else rt_reason,
        "waypoint_count": len(route["waypoints"]),
        "duration_s": route["duration_s"],
        "min_speed_kmh": round(min_speed, 3) if min_speed is not None else None,
        "max_speed_kmh": round(max_speed, 3) if max_speed is not None else None,
        "variable_speed": variable_speed,
    }


def _build_segments_and_participants(snapshot, duration_s):
    segments = []
    seen_segments = set()
    for seg in snapshot.get("segments") or []:
        seg_id = seg["segment_id"]
        if seg_id in seen_segments:
            raise HTTPException(422, f"道路区段标识重复：{seg_id}。")
        seen_segments.add(seg_id)
        start_s, end_s = seg["start_time_s"], seg["end_time_s"]
        if not (math.isfinite(start_s) and math.isfinite(end_s) and 0 <= start_s < end_s <= duration_s):
            raise HTTPException(422, f"道路区段 {seg['name']} 的起止时刻须在路线时长内且满足开始小于结束。")
        origin = seg.get("origin") if seg.get("origin") in _ORIGIN_LABELS else "unverified"
        segments.append({
            **seg,
            "origin": origin,
            "origin_label": _ORIGIN_LABELS[origin],
        })

    participants = []
    seen_participants = set()
    for part in snapshot.get("participants") or []:
        part_id = part["participant_id"]
        if part_id in seen_participants:
            raise HTTPException(422, f"道路参与者标识重复：{part_id}。")
        seen_participants.add(part_id)
        origin = part.get("origin") if part.get("origin") in _ORIGIN_LABELS else "unverified"
        participants.append({
            **part,
            "origin": origin,
            "origin_label": _ORIGIN_LABELS[origin],
        })
    return segments, seen_segments, participants, seen_participants


def _build_event_schedule(snapshot, duration_s, trajectory_origin, seen_segments, seen_participants, *, rt_source_verified: bool = False):
    schedule = []
    for idx, event in enumerate(snapshot.get("events") or []):
        trigger_s = event.get("trigger_time_s")
        if type(trigger_s) not in (int, float) or not math.isfinite(trigger_s):
            raise HTTPException(422, f"第 {idx + 1} 条道路事件的触发时刻无效。")
        scope = _default_event_scope(event)
        if scope == "rt_embedded_propagation" and (trajectory_origin != "rt_measured" or not rt_source_verified):
            raise HTTPException(
                422,
                "存在标注为“原 RT 传播已包含”的事件，但当前轨迹缺少可核验的原始 RT 工程与帧时刻依据；"
                "请关联原始 RT 工程，或将事件改为实际执行业务或纯注记。",
            )
        seg_id = event.get("segment_id")
        if seg_id is not None and seg_id not in seen_segments:
            raise HTTPException(422, f"事件引用的道路区段不存在：{seg_id}。")
        part_ids = list(event.get("participant_ids") or [])
        missing_parts = [pid for pid in part_ids if pid not in seen_participants]
        if missing_parts:
            raise HTTPException(422, f"事件引用的道路参与者不存在：{', '.join(missing_parts)}。")
        origin = event.get("origin") if event.get("origin") in _ORIGIN_LABELS else (
            "rt_measured" if scope == "rt_embedded_propagation" else "operator_authored"
        )
        within_route = 0 <= trigger_s <= duration_s
        handling_note = (
            _SCOPE_HANDLING_NOTES[scope]
            if within_route
            else "事件超出所选路线时长，不生成对应区段结果。"
        )
        schedule.append({
            "index": idx,
            "event_type": event.get("event_type"),
            "trigger_time_s": float(trigger_s),
            "description": event.get("description"),
            "origin": origin,
            "origin_label": _ORIGIN_LABELS[origin],
            "execution_scope": scope,
            "within_route": within_route,
            "segment_id": seg_id,
            "participant_ids": part_ids,
            "handling_note": handling_note,
        })
    schedule.sort(key=lambda item: (item["trigger_time_s"], item["index"]))
    return schedule


def freeze(scenario, config):
    if config.get("scene_edits") is not None:
        try:
            edits = SceneEdits.model_validate(config["scene_edits"])
        except ValidationError as exc:
            raise HTTPException(422, "本次场景修改格式无效。") from exc
        scenario = apply_scene_edits(scenario, edits)
    reasons = []
    network_step = scenario.step_configuration.network_config if scenario.step_configuration else None
    known_band = band_duplex(scenario.network.type, scenario.network.band) != "未核验"
    if known_band:
        check_downlink_band(scenario.network, getattr(network_step, "frequency_mhz", None), reasons)
    if reasons:
        raise HTTPException(422, " ".join(reasons))
    params = config.get("model_parameters", {})
    if not isinstance(params, dict) or params.keys() - {"seed"}:
        raise HTTPException(422, "模型参数只接受整数种子。")
    seed = params.get("seed", 0)
    if type(seed) is not int or not 0 <= seed <= 2147483647:
        raise HTTPException(422, "模型种子须为 0 至 2147483647 的整数。")
    speed = config.get("acceleration_factor", 1)
    if type(speed) not in (int, float) or not 0 < speed <= 10000:
        raise HTTPException(422, "回放倍率须大于零且不超过 10000。")
    playback_basis = config.get("playback_basis", "timed_demo")
    if playback_basis not in _PLAYBACK_BASIS_LABELS:
        raise HTTPException(422, "回放依据仅支持定时演示（timed_demo）或原始 RT 时空对应（source_spatiotemporal）。")
    snapshot = scenario.model_dump(mode="json", exclude={"created_at", "updated_at"})
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    if config.get("expected_scenario_sha256", digest) != digest:
        raise HTTPException(409, "场景参数已改变，请重新核对本次准备。")
    route = snapshot["route"]
    times = [point["time_s"] for point in route["waypoints"]]
    if (not times or not math.isfinite(route["duration_s"]) or route["duration_s"] <= 0
            or not all(0 <= t <= route["duration_s"] for t in times)
            or times != sorted(set(times))):
        raise HTTPException(422, "路线须有有效时长，航点时刻须在路线内按顺序递增。")
    trajectory_summary = _build_trajectory_summary(route)
    if playback_basis == "source_spatiotemporal" and not trajectory_summary["rt_source_verified"]:
        detail_reason = trajectory_summary.get("rt_source_unverified_reason")
        raise HTTPException(
            422,
            f"当前场景缺少可核验的原始 RT 时空对应依据（{detail_reason or '轨迹来源非原 RT 实测'}），"
            "手填航点不能作为原始射线轨迹回放；请改用定时演示（timed_demo）。",
        )
    segments, seen_segments, participants, seen_participants = _build_segments_and_participants(
        snapshot, route["duration_s"]
    )
    event_schedule = _build_event_schedule(
        snapshot,
        route["duration_s"],
        trajectory_summary["trajectory_origin"],
        seen_segments,
        seen_participants,
        rt_source_verified=trajectory_summary["rt_source_verified"],
    )
    return dict(
        **({} if known_band else {"working_point_note": f"频段 {scenario.network.band} 的射频工作点未核验，仅运行软件模型。"}),
        scenario_snapshot=snapshot,
        scenario_sha256=digest,
        model_version="demo-v1",
        model_parameters={"seed": seed},
        acceleration_factor=speed,
        playback_basis=playback_basis,
        playback_basis_label=_PLAYBACK_BASIS_LABELS[playback_basis],
        trajectory_summary=trajectory_summary,
        segments=segments,
        participants=participants,
        event_schedule=event_schedule,
        provenance="simulated",
    )


def _host():
    # 不同容器可能重用同一进程编号；看不到进程命名空间时不作自动恢复。
    host = socket.gethostname()
    if sys.platform.startswith("linux"):
        try:
            host += "/" + os.readlink("/proc/self/ns/pid")
        except OSError:
            return None
    return host


def owner_gone(owner):
    """仅同一主机、同一进程命名空间且确认原进程不存在时才接管。"""
    if os.name != "posix" or not isinstance(owner, dict) or not owner.get("host"):
        return False
    pid = owner.get("pid")
    if owner["host"] != _host() or type(pid) is not int or not 0 < pid <= 2147483647:
        return False
    try:
        os.kill(pid, 0)  # 零信号只检查进程是否存在。
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def set_interval(runtime, now, running):
    runtime.update(
        twin_interval=uuid4().hex,
        twin_running_since=now.isoformat() if running else None,
        twin_checkpoint_s=runtime["twin_elapsed_s"],
        twin_owner={"host": _host(), "pid": os.getpid()} if running else None,
    )


def valid_interval(row, interval):
    runtime = row.vrt_runtime_status or {}
    setup = row.vrt_twin_input or {}
    if (row.mode != "digital_twin" or row.status != "running" or not row.started_at
            or not interval or interval != runtime.get("twin_interval")
            or setup.get("model_version") != "demo-v1"):
        return False
    try:
        since = datetime.fromisoformat(runtime["twin_running_since"])
        route = setup["scenario_snapshot"]["route"]
        duration, speed, offset = route["duration_s"], setup["acceleration_factor"], runtime["twin_elapsed_s"]
        return (since.tzinfo is None and since >= row.started_at
                and all(type(n) in (int, float) and math.isfinite(n) for n in (duration, speed, offset))
                and 0 < speed <= 10000 and duration > 0 and 0 <= offset <= duration
                and bool(route["waypoints"]))
    except (KeyError, TypeError, ValueError):
        return False


def elapsed(row, now):
    runtime = row.vrt_runtime_status or {}
    seconds = runtime.get("twin_elapsed_s", 0 if row.status == "idle" else None)
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        return None
    try:
        duration = row.vrt_twin_input["scenario_snapshot"]["route"]["duration_s"]
        if not 0 <= seconds <= duration or not math.isfinite(duration) or duration <= 0:
            return None
        if row.status == "running":
            since = datetime.fromisoformat(runtime["twin_running_since"])
            speed = row.vrt_twin_input["acceleration_factor"]
            if since < row.started_at or not 0 < speed <= 10000:
                return None
            seconds += max(0, (now - since).total_seconds()) * speed
        return min(seconds, duration)
    except (KeyError, TypeError, ValueError):
        return None


def timeline(row, now):
    setup = row.vrt_twin_input
    if row.mode != "digital_twin" or not setup or setup["model_version"] != "demo-v1":
        raise HTTPException(409, "本次执行没有可回放的数字孪生输入。")
    if row.status == "idle":
        raise HTTPException(409, "请先启动数字孪生执行。")
    route = setup["scenario_snapshot"]["route"]
    cutoff = elapsed(row, now)
    points = []
    for waypoint in route["waypoints"]:
        t = waypoint["time_s"]
        if row.started_at is None or cutoff is None or t > cutoff:
            break
        key = f"{setup['scenario_sha256']}/{setup['model_parameters']['seed']}/{t}"
        number = int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big")
        points.append(dict(
            source_frame_time_s=t,
            speed_kmh=_finite_speed(waypoint),
            dl_throughput_mbps=round(100 * number / 0xffffffff, 3),
            provenance="simulated",
        ))
    basis = setup.get("playback_basis", "timed_demo")
    basis_label = setup.get("playback_basis_label", _PLAYBACK_BASIS_LABELS.get(basis, _PLAYBACK_BASIS_LABELS["timed_demo"]))
    events = []
    for item in setup.get("event_schedule") or []:
        if not item.get("within_route", True):
            status = "out_of_route"
        elif row.started_at is not None and cutoff is not None and item["trigger_time_s"] <= cutoff:
            status = "triggered"
        else:
            status = "pending"
        events.append({**item, "status": status})
    return dict(
        points=points,
        events=events,
        playback_basis=basis,
        playback_basis_label=basis_label,
        trajectory_summary=setup.get("trajectory_summary") or _build_trajectory_summary(route),
        provenance="simulated",
        formal_kpi=False,
    )


def compare(twin, setup, points, observations):
    differences = []
    by_time = {p["source_frame_time_s"]: p["dl_throughput_mbps"] for p in points}
    reason = "场景版本不一致或缺少冻结资料。"
    if setup.get("scenario_sha256") == twin["scenario_sha256"]:
        prefix = "当前数字孪生为定时演示（不冒充物理重放）；" if twin.get("playback_basis", "timed_demo") == "timed_demo" else ""
        reason = prefix + "仅列出来源已核验且路线时刻相同的下行样本，其余时刻未核验。"
        for item in observations:
            t = item.source_frame_time_s
            if (item.metric == "dl_throughput_mbps" and item.provenance == "server_measured"
                    and t in by_time and item.device_playback_time_s == t):
                differences.append(dict(source_frame_time_s=t,
                                        delta_dl_throughput_mbps=round(by_time[t] - item.value, 3)))
    return dict(comparable=bool(differences), reason=reason, differences=differences, formal_kpi=False)
