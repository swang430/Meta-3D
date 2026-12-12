"""从冻结时间线及播放证据核对实际生成的报告。"""

from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

from pypdf import PdfReader
import pytest

from app.data.scenario_library import create_highway_high_speed_scenario
from app.services.bootstrap.report_templates import create_virtual_road_test_template
from app.services.pdf_generator import PDFGenerator
from app.services.road_test import twin_playback


def render(tmp_path, data, sections=None):
    if sections is None:
        storage = SimpleNamespace(add=lambda row: None, flush=lambda: None)
        sections = create_virtual_road_test_template(storage).sections
    path = tmp_path / "report.pdf"
    before = deepcopy(data)
    PDFGenerator().generate_report(data, {"sections": sections}, str(path))
    assert data == before
    return [p.extract_text() for p in PdfReader(path).pages]


def report(mode):
    return dict(mode=mode, scenario_name="道路", vrt_archive_trust_schema_version=2,
                generated_at="2026-12-12T01:00:00Z", observations=[], events=[])


@pytest.mark.parametrize("mode", ["digital_twin", "conducted", "ota", "ordinary"])
def test_cover_starts_body_on_second_page(tmp_path, mode):
    if mode == "ordinary":
        pages = render(tmp_path, {}, [{"type": "cover", "page_break_after": True},
                                      {"type": "execution_summary", "title": "正文"}])
        assert len(pages) == 2 and "正文" in pages[1]
    else:
        pages = render(tmp_path, report(mode))
        assert "Scenario Information" in pages[1]
    assert all(page.strip() for page in pages)


def test_section_spacing_cannot_create_a_page_before_template_break(tmp_path):
    data = report("conducted")
    data["observations"] = [
        dict(metric="dl_throughput_mbps", value=12, unit="Mbps", source="MockStation",
             provenance="simulated", sampled_at="2026-12-12T01:00:00Z", time_s=i)
        for i in range(1, 10)]
    assert all(page.strip() for page in render(tmp_path, data))


@pytest.mark.parametrize("stopped", [False, True])
def test_highway_annotations_follow_frozen_playback_not_measured_events(tmp_path, stopped):
    setup = twin_playback.freeze(create_highway_high_speed_scenario(), {})
    now = datetime.now(timezone.utc)
    cutoff = 25 if stopped else setup["scenario_snapshot"]["route"]["duration_s"]
    row = SimpleNamespace(mode="digital_twin", status="stopped" if stopped else "completed",
                          started_at=now, vrt_twin_input=setup, vrt_runtime_status={"twin_elapsed_s": cutoff})
    data = report(row.mode)
    data.update(simulation_input=setup, simulation_timeline=twin_playback.timeline(row, now),
                twin_playback=dict(playback_s=cutoff, wall_time_s=12.3456,
                                   finish_reason="stopped" if stopped else "manual"))
    text = "\n".join(render(tmp_path, data))
    for second, name in [(20, "First handover"), (40, "Second handover"), (60, "Third handover")]:
        state = "未触发" if second > cutoff else "已触发"
        assert f"{second} 秒 · 人工编排 · {state}" in text and name in text
    assert "没有已核验的实测网络事件" in text and "不计入切换成功率" in text
    assert "实际耗时 12.346 秒" in text and "66.599999" not in text
    assert ("播放时长 25 秒" if stopped else "主动补全") in text


def test_out_of_route_is_not_a_triggered_network_event(tmp_path):
    data = report("digital_twin")
    data.update(simulation_timeline={"events": [
        dict(trigger_time_s=70, description="范围外 <标记>", event_type="handover",
             origin_label="人工编排", status="out_of_route", execution_scope="annotation_only")]})
    text = "\n".join(render(tmp_path, data))
    assert "路线范围外" in text and "范围外 <标记>" in text
    assert "已触发" not in text


def test_fallback_template_also_keeps_route_events_and_execution_identity(tmp_path):
    data = report("digital_twin")
    data["execution_id"] = "322ea61c-a3a7-4544-827d-138a0fce58a0"
    data["simulation_input"] = {"scenario_snapshot": {"route": {"start_location": "起点甲"}}}
    data["simulation_timeline"] = {"events": [
        dict(trigger_time_s=5, description="隧道注记", status="pending", execution_scope="annotation_only")]}
    text = "\n".join(render(tmp_path, data, []))
    assert "起点甲" in text and "隧道注记" in text
    assert data["execution_id"] in text


def test_measured_aggregate_uses_same_precision_as_samples(tmp_path):
    data = report("conducted")
    data["kpi_summary"] = [dict(name="下行吞吐量", mean=418.85262605922, min=.00001, max=450)]
    text = "\n".join(render(tmp_path, data))
    assert "418.853" in text and "<0.001" in text


def test_zero_coordinates_visible_in_trajectory_detail(tmp_path):
    data = report("digital_twin")
    data["trajectory"] = [{"lat": 0, "lon": 0}, {"lat": 1, "lon": 0}]
    text = "\n".join(render(tmp_path, data))
    assert "(0.000000, 0.000000)" in text and "(1.000000, 0.000000)" in text


@pytest.mark.parametrize(("mode", "key"), [("conducted", "conducted_setup"),
                                          ("ota", "ota_setup"), ("digital_twin", "simulation_input")])
def test_route_uses_only_frozen_endpoints_and_keeps_zero(tmp_path, mode, key):
    data = report(mode)
    data["route"] = {"duration_s": 99, "waypoint_count": 2}
    data[key] = {"scenario_snapshot": {"route": {
        "duration_s": 66.59999999999859, "end_location": "终点 <乙>",
        "waypoints": [{"position": {"lat": 0, "lon": 120}}, {"position": {"lat": 1}}]}}}
    text = "\n".join(render(tmp_path, data))
    assert "起点：(0.000000, 120.000000)" in text
    assert "终点：终点 <乙>" in text and "场景路线时长 66.6 秒" in text
    del data[key]["scenario_snapshot"]["route"]["end_location"]
    assert "终点：未知" in "\n".join(render(tmp_path, data))


@pytest.mark.parametrize("mode", ["conducted", "ota"])
def test_simulated_progress_and_missing_values_remain_distinct(tmp_path, mode):
    data = report(mode)
    data["observations"] = [
        dict(metric=metric, value=value, unit=unit, source="模拟器", provenance="simulated",
             sampled_at="2026-12-12T01:00:00.123456Z", time_s=14.234567)
        for metric, value, unit in [("playback_position_s", 12.30000000001, "s"),
                                    ("dl_throughput_mbps", 418.85262605922, "Mbps"),
                                    ("ul_throughput_mbps", .000001, "Mbps"),
                                    ("dl_throughput_mbps", None, "Mbps")]]
    text = "\n".join(render(tmp_path, data))
    for expected in ("模拟播放 12.3 秒", "设备时间未测", "未建立与道路的对应关系", "418.853 Mbps",
                     "上行吞吐量 <0.001 Mbps",
                     "缺测", "14.235", "2026-12-12T01:00:00.123456Z"):
        assert expected in text
    assert "上行吞吐量 0 Mbps" not in text and "418.852626" not in text
    assert "没有可用于正式判定的测量指标" in text


def test_only_a_matching_simulated_batch_can_supply_progress(tmp_path):
    data = report("conducted")
    data["observations"] = [
        dict(metric=metric, value=value, unit=unit, source="模拟器", provenance=origin,
             sampled_at="2026-12-12T01:00:00Z", time_s=clock)
        for metric, value, unit, origin, clock in [
            ("dl_throughput_mbps", 12, "Mbps", "simulated", 4.0001),
            ("playback_position_s", 0, "s", "simulated", 4.0001),
            ("dl_throughput_mbps", 13, "Mbps", "simulated", 4.0002),
            ("playback_position_s", 9, "s", "unverified", 4.0002)]]
    text = "".join(render(tmp_path, data)).replace("\n", "")
    assert "下行吞吐量 12 Mbps，模拟播放 0 秒" in text
    assert "下行吞吐量 13 Mbps，模拟播放未知" in text
    assert "模拟播放 9 秒" not in text


@pytest.mark.parametrize(("source", "speed", "expected"), [
    ("operator_constant_speed", 5, "假定恒速 5 m/s 推算"),
    ("operator_constant_speed", None, "假定恒速推算，速度未知"),
    ("operator_segment_durations", 5, "操作员填写的分段时长"),
    ("FRAME.TIME_SECONDS", None, "原始帧时间"),
    ("unknown", 5, "工程时间依据：未知"),
])
def test_engineering_clock_not_confused_with_scenario(tmp_path, source, speed, expected):
    data = report("ota")
    data["ota_setup"] = dict(road_project={"version": "abc"}, playback=dict(
        time_source=source, source_duration_s=12.3000000001, speed_m_s=speed,
        duration_source="模拟文件首末响应间隔", start_s=0, duration_s=12.125))
    text = "\n".join(render(tmp_path, data))
    assert expected in text and "模拟文件首末响应间隔" in text
    assert "源轨迹时长 12.3 秒" in text and "播放 12.125 秒" in text
    if source != "operator_constant_speed":
        assert "假定恒速" not in text
