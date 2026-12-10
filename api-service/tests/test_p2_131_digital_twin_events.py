"""P2-131：道路事件与数字孪生（区段/参与者/变速轨迹来源、三类事件语义、定时演示与确定性重放）。"""
from copy import deepcopy

from fastapi.testclient import TestClient

from app.main import app
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db


def _variable_speed_scenario(client, *, trajectory_origin="synthetic_demo", rt_source_evidence=None, events=None, segments=None, participants=None):
    base = client.get("/api/v1/road-test/scenarios/highway-high-speed-001").json()
    base["name"] = f"P2-131 变速道路场景 ({trajectory_origin})"
    base["route"]["trajectory_origin"] = trajectory_origin
    if rt_source_evidence is not None:
        base["route"]["rt_source_evidence"] = rt_source_evidence
    base["route"]["duration_s"] = 30.0
    base["route"]["waypoints"] = [
        {"time_s": 0.0, "position": {"lat": 39.9, "lon": 116.4, "alt": 0.0}, "velocity": {"speed_kmh": 60.0, "heading_deg": 90.0}},
        {"time_s": 10.0, "position": {"lat": 39.9, "lon": 116.41, "alt": 0.0}, "velocity": {"speed_kmh": 120.0, "heading_deg": 90.0}},
        {"time_s": 20.0, "position": {"lat": 39.9, "lon": 116.42, "alt": 0.0}, "velocity": {"speed_kmh": 80.0, "heading_deg": 90.0}},
        {"time_s": 30.0, "position": {"lat": 39.9, "lon": 116.43, "alt": 0.0}, "velocity": {"speed_kmh": 100.0, "heading_deg": 90.0}},
    ]
    base["segments"] = segments if segments is not None else [
        {"segment_id": "seg-accel", "name": "匝道加速段", "start_time_s": 0.0, "end_time_s": 10.0, "origin": trajectory_origin},
        {"segment_id": "seg-cruise", "name": "主路巡航段", "start_time_s": 10.0, "end_time_s": 30.0, "origin": trajectory_origin},
    ]
    base["participants"] = participants if participants is not None else [
        {"participant_id": "ego-1", "role": "ego_vehicle", "name": "被测整车", "origin": trajectory_origin},
        {"participant_id": "truck-1", "role": "blocker", "name": "右侧遮挡货车", "origin": "operator_authored"},
    ]
    base["events"] = events if events is not None else [
        {
            "event_type": "traffic_burst",
            "trigger_time_s": 10.0,
            "traffic_type": "ftp",
            "data_volume_mb": 20.0,
            "duration_s": 5.0,
            "origin": "operator_authored",
            "execution_scope": "executed_traffic",
            "segment_id": "seg-cruise",
            "participant_ids": ["ego-1"],
            "description": "巡航段突发下行下载",
        },
        {
            "event_type": "handover",
            "trigger_time_s": 20.0,
            "source_cell_id": "cell-1",
            "target_cell_id": "cell-2",
            "handover_type": "intra-freq",
            "origin": "operator_authored",
            "execution_scope": "annotation_only",
            "segment_id": "seg-cruise",
            "participant_ids": ["ego-1", "truck-1"],
            "description": "路侧切换参考注记",
        },
        {
            "event_type": "rf_impairment",
            "trigger_time_s": 45.0,
            "impairment_type": "fading",
            "duration_s": 3.0,
            "severity_db": -12.0,
            "origin": "operator_authored",
            "execution_scope": "annotation_only",
            "description": "超出路线的事件不应声称已测",
        },
    ]
    created = client.post("/api/v1/road-test/scenarios", json=base)
    assert created.status_code in (200, 201), created.text
    return created.json()


def test_non_rt_scene_rejects_physical_replay_and_runs_timed_demo_deterministically():
    """无原始 RT 时空对应依据时，拒绝物理重放并可改用定时演示；相同输入确定性可重放，不入正式判定。"""
    with TestClient(app) as client:
        scene = _variable_speed_scenario(client, trajectory_origin="synthetic_demo")
        sid = scene["id"]

        # 1. 无原始 RT 来源时请求原始时空对应重放必须被拒绝
        rejected = client.post(
            f"/api/v1/road-test/scenarios/{sid}/digital-twin/prepare",
            json={"model_parameters": {"seed": 7}, "acceleration_factor": 10, "playback_basis": "source_spatiotemporal"},
        )
        assert rejected.status_code == 422
        assert "定时演示" in rejected.json()["detail"]

        # 2. 改用定时演示准备通过，并冻结变速轨迹摘要、区段、参与者与事件分类
        prep = client.post(
            f"/api/v1/road-test/scenarios/{sid}/digital-twin/prepare",
            json={"model_parameters": {"seed": 7}, "acceleration_factor": 10, "playback_basis": "timed_demo"},
        )
        assert prep.status_code == 200, prep.text
        frozen = prep.json()
        assert frozen["playback_basis"] == "timed_demo"
        assert "不冒充物理重放" in frozen["playback_basis_label"]
        assert frozen["trajectory_summary"]["variable_speed"] is True
        assert frozen["trajectory_summary"]["min_speed_kmh"] == 60.0
        assert frozen["trajectory_summary"]["max_speed_kmh"] == 120.0
        assert len(frozen["segments"]) == 2
        assert len(frozen["participants"]) == 2
        assert [e["execution_scope"] for e in frozen["event_schedule"]] == [
            "executed_traffic",
            "annotation_only",
            "annotation_only",
        ]
        assert frozen["event_schedule"][2]["within_route"] is False

        # 3. 相同输入运行两次并完成，时间轴和事件排程完全一致，且 formal_kpi=False
        timelines = []
        for _ in range(2):
            created = client.post(
                "/api/v1/road-test/executions",
                json={
                    "mode": "digital_twin",
                    "scenario_id": sid,
                    "config": {
                        "model_parameters": {"seed": 7},
                        "acceleration_factor": 10,
                        "playback_basis": "timed_demo",
                        "expected_scenario_sha256": frozen["scenario_sha256"],
                    },
                },
            )
            assert created.status_code == 201, created.text
            eid = created.json()["execution_id"]
            assert client.post(f"/api/v1/road-test/executions/{eid}/control", json={"action": "start"}).is_success
            assert client.post(f"/api/v1/road-test/executions/{eid}/control", json={"action": "complete"}).is_success
            tl = client.get(f"/api/v1/road-test/executions/{eid}/timeline")
            assert tl.status_code == 200, tl.text
            data = tl.json()
            assert data["provenance"] == "simulated"
            assert data["formal_kpi"] is False
            assert [p["speed_kmh"] for p in data["points"]] == [60.0, 120.0, 80.0, 100.0]
            assert [e["status"] for e in data["events"]] == ["triggered", "triggered", "out_of_route"]
            timelines.append(data)
        assert timelines[0] == timelines[1]


def test_rt_embedded_propagation_requires_rt_measured_trajectory(tmp_path, monkeypatch):
    """原 RT 已包含的传播事件与 source_spatiotemporal 必须对照服务器端已导入的原始 MPDB 工程核验。"""
    import json
    from app.api import mpdb_projects

    monkeypatch.setattr(mpdb_projects, "_scene_library", lambda: tmp_path / "road-scenes")

    with TestClient(app) as client:
        rt_event = [
            {
                "event_type": "rf_impairment",
                "trigger_time_s": 12.0,
                "impairment_type": "fading",
                "duration_s": 4.0,
                "severity_db": -15.0,
                "origin": "rt_measured",
                "execution_scope": "rt_embedded_propagation",
                "segment_id": "seg-cruise",
                "participant_ids": ["ego-1", "truck-1"],
                "description": "货车遮挡已体现在原始 RT 传播中",
            }
        ]
        # 非 RT 轨迹声明 rt_embedded_propagation → 422 拒绝
        fake_rt = _variable_speed_scenario(client, trajectory_origin="synthetic_demo", events=rt_event)
        bad = client.post(
            f"/api/v1/road-test/scenarios/{fake_rt['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "timed_demo"},
        )
        assert bad.status_code == 422
        assert "原 RT 传播已包含" in bad.json()["detail"]

        # 手填航点仅把 trajectory_origin 标为 rt_measured、缺少 MPDB/源帧/帧时刻清单时，
        # 必须拒绝进入 source_spatiotemporal，但仍允许走 timed_demo
        unverified_rt = _variable_speed_scenario(client, trajectory_origin="rt_measured", events=[])
        bad_spatio = client.post(
            f"/api/v1/road-test/scenarios/{unverified_rt['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "source_spatiotemporal"},
        )
        assert bad_spatio.status_code == 422
        assert "手填航点" in bad_spatio.json()["detail"]

        ok_demo = client.post(
            f"/api/v1/road-test/scenarios/{unverified_rt['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "timed_demo"},
        )
        assert ok_demo.status_code == 200, ok_demo.text
        assert ok_demo.json()["trajectory_summary"]["rt_source_verified"] is False

        # 无原始 RT 证据时，即使走 timed_demo 也不允许挂载 rt_embedded_propagation 事件
        unverified_rt_with_event = _variable_speed_scenario(
            client, trajectory_origin="rt_measured", events=rt_event
        )
        bad_embedded = client.post(
            f"/api/v1/road-test/scenarios/{unverified_rt_with_event['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "timed_demo"},
        )
        assert bad_embedded.status_code == 422

        # 客户端手填不存在的 MPDB 工程或摘要，服务器端核验不到必须 422 拒绝
        forged_rt = _variable_speed_scenario(
            client,
            trajectory_origin="rt_measured",
            rt_source_evidence={
                "mpdb_project_id": "nonexistent-project",
                "source_sha256": "b" * 64,
                "source_frames": 38,
                "frame_times_s": [0.0, 10.0, 20.0, 30.0],
            },
            events=[],
        )
        bad_forged = client.post(
            f"/api/v1/road-test/scenarios/{forged_rt['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "source_spatiotemporal"},
        )
        assert bad_forged.status_code == 422
        assert "服务器端未找到" in bad_forged.json()["detail"]

        # 在服务器道路场景库写入真实的已导入 MPDB 工程记录
        src_sha = "a" * 64
        ver_sha = "c" * 64
        valid_project_id = "11111111-2222-3333-4444-555555555555"
        scene_dir = tmp_path / "road-scenes" / src_sha / ver_sha
        scene_dir.mkdir(parents=True)
        (scene_dir / "references" / "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee").mkdir(parents=True)
        (scene_dir / "scene.json").write_text(
            json.dumps(
                {
                    "name": "已导入高速实测 MPDB",
                    "mode": "ota",
                    "source_sha256": src_sha,
                    "version": ver_sha,
                    "project_id": valid_project_id,
                    "source_frames": 38,
                    "time_source": "compute-link-plan.manifest.json:rtSampleTimesSeconds",
                    "source_times_s": [0.0, 10.0, 20.0, 30.0],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 路径穿越形式的工程标识（非 UUID）必须被拒绝
        traversal_rt = _variable_speed_scenario(
            client,
            trajectory_origin="rt_measured",
            rt_source_evidence={
                "mpdb_project_id": "../../scene.json",
                "source_sha256": src_sha,
                "source_frames": 38,
                "frame_times_s": [0.0, 10.0, 20.0, 30.0],
            },
            events=[],
        )
        bad_traversal = client.post(
            f"/api/v1/road-test/scenarios/{traversal_rt['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "source_spatiotemporal"},
        )
        assert bad_traversal.status_code == 422

        # 操作员编排时间（operator_constant_speed）的工程即使在服务器库里也不能认证为原始 RT 时空重放
        op_sha = "d" * 64
        op_ver = "e" * 64
        op_project_id = "22222222-3333-4444-5555-666666666666"
        op_dir = tmp_path / "road-scenes" / op_sha / op_ver
        op_dir.mkdir(parents=True)
        (op_dir / "scene.json").write_text(
            json.dumps(
                {
                    "name": "操作员等速编排工程",
                    "mode": "ota",
                    "source_sha256": op_sha,
                    "version": op_ver,
                    "project_id": op_project_id,
                    "source_frames": 38,
                    "time_source": "operator_constant_speed",
                    "source_times_s": [0.0, 10.0, 20.0, 30.0],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        op_rt = _variable_speed_scenario(
            client,
            trajectory_origin="rt_measured",
            rt_source_evidence={
                "mpdb_project_id": op_project_id,
                "source_sha256": op_sha,
                "source_frames": 38,
                "frame_times_s": [0.0, 10.0, 20.0, 30.0],
            },
            events=[],
        )
        bad_op_clock = client.post(
            f"/api/v1/road-test/scenarios/{op_rt['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "source_spatiotemporal"},
        )
        assert bad_op_clock.status_code == 422
        assert "不是原始射线追踪时钟" in bad_op_clock.json()["detail"]

        # 航点时刻与 frame_times_s 不一致时同样必须 422 拒绝
        mismatched_frames = _variable_speed_scenario(
            client,
            trajectory_origin="rt_measured",
            rt_source_evidence={
                "mpdb_project_id": valid_project_id,
                "source_sha256": src_sha,
                "source_frames": 38,
                "frame_times_s": [0.0],
            },
            events=[],
        )
        bad_frames = client.post(
            f"/api/v1/road-test/scenarios/{mismatched_frames['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "source_spatiotemporal"},
        )
        assert bad_frames.status_code == 422
        assert "航点时刻" in bad_frames.json()["detail"]

        # 关联服务器已导入的 MPDB 工程、源帧数与帧时刻清单且完全一致后，才允许 source_spatiotemporal
        real_rt = _variable_speed_scenario(
            client,
            trajectory_origin="rt_measured",
            rt_source_evidence={
                "mpdb_project_id": valid_project_id,
                "source_sha256": src_sha,
                "source_frames": 38,
                "frame_times_s": [0.0, 10.0, 20.0, 30.0],
            },
            events=rt_event,
        )
        ok = client.post(
            f"/api/v1/road-test/scenarios/{real_rt['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 1}, "playback_basis": "source_spatiotemporal"},
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["playback_basis"] == "source_spatiotemporal"
        assert body["event_schedule"][0]["execution_scope"] == "rt_embedded_propagation"
        assert "不重复叠加" in body["event_schedule"][0]["handling_note"]


def test_dangling_segment_and_participant_refs_rejected_and_legacy_timeline_compatible():
    """空区段/空参与者下的悬空事件引用必须 422 拒绝；旧历史执行缺新字段时 timeline 仍兼容返回。"""
    from app.models.test_plan import TestExecution

    with TestClient(app) as client:
        dangling_seg = _variable_speed_scenario(
            client,
            segments=[],
            participants=[],
            events=[
                {
                    "event_type": "traffic_burst",
                    "trigger_time_s": 5.0,
                    "traffic_type": "ftp",
                    "data_volume_mb": 10.0,
                    "duration_s": 2.0,
                    "segment_id": "seg-missing",
                }
            ],
        )
        res_seg = client.post(
            f"/api/v1/road-test/scenarios/{dangling_seg['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 0}},
        )
        assert res_seg.status_code == 422
        assert "seg-missing" in res_seg.json()["detail"]

        dangling_part = _variable_speed_scenario(
            client,
            segments=[],
            participants=[],
            events=[
                {
                    "event_type": "traffic_burst",
                    "trigger_time_s": 5.0,
                    "traffic_type": "ftp",
                    "data_volume_mb": 10.0,
                    "duration_s": 2.0,
                    "participant_ids": ["ghost-car"],
                }
            ],
        )
        res_part = client.post(
            f"/api/v1/road-test/scenarios/{dangling_part['id']}/digital-twin/prepare",
            json={"model_parameters": {"seed": 0}},
        )
        assert res_part.status_code == 422
        assert "ghost-car" in res_part.json()["detail"]

        # 正常场景执行并人工剥离新字段模拟旧历史记录，验证 timeline 兼容不崩
        valid = _variable_speed_scenario(client)
        created = client.post(
            "/api/v1/road-test/executions",
            json={"mode": "digital_twin", "scenario_id": valid["id"], "config": {"model_parameters": {"seed": 3}}},
        )
        assert created.status_code == 201
        eid = created.json()["execution_id"]
        assert client.post(f"/api/v1/road-test/executions/{eid}/control", json={"action": "start"}).is_success
        assert client.post(f"/api/v1/road-test/executions/{eid}/control", json={"action": "complete"}).is_success
        from uuid import UUID
        with _TestingSessionLocal() as db:
            row = db.query(TestExecution).filter_by(id=UUID(eid)).one()
            legacy_input = deepcopy(row.vrt_twin_input)
            for key in ("playback_basis", "playback_basis_label", "trajectory_summary", "segments", "participants", "event_schedule"):
                legacy_input.pop(key, None)
            row.vrt_twin_input = legacy_input
            db.commit()
        tl = client.get(f"/api/v1/road-test/executions/{eid}/timeline")
        assert tl.status_code == 200, tl.text
        data = tl.json()
        assert data["playback_basis"] == "timed_demo"
        assert data["events"] == []
        assert data["formal_kpi"] is False
