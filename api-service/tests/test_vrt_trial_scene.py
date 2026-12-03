"""执行准备采用本次参数，且保留原场景、已登记版本和真实校准条件。"""
import pytest
from fastapi import HTTPException

from app.data.scenario_library import get_scenario_by_id
from app.services.road_test.scene_edits import SceneEdits, apply_scene_edits
from app.services.road_test.scenario_reference import scene_revision, scenario_digest
from app.services.road_test.twin_playback import freeze
from app.api import road_test_conducted as conducted, road_test_ota as ota


@pytest.mark.parametrize("selection_type", [conducted.Selection, ota.Selection])
def test_selection_round_trip_keeps_only_changed_fields(selection_type):
    base = get_scenario_by_id("highway-high-speed-001")
    original = base.model_dump(mode="json")
    assert "terminal_protocol" not in original["network"]
    revision = scene_revision(base)
    edit = SceneEdits(revision=revision, changes={"network": {**original["network"], "band":"n41"},
                                                 "description":"仅本次使用"})
    values = dict(scenario_id=base.id, scene_edits=edit)
    selected = selection_type(**values)
    ids = selected.model_dump(mode="json")
    effective = apply_scene_edits(base, selected.scene_edits, ids)
    reopened = selection_type.model_validate(ids)
    assert apply_scene_edits(base, reopened.scene_edits).model_dump() == effective.model_dump()
    assert effective.network.band == "n41" and effective.route == base.route
    assert base.model_dump(mode="json") == original
    assert set(ids["scene_edits"]["changes"]) == {"network", "description"}
    old = selection_type(scenario_id=base.id).model_dump()
    assert apply_scene_edits(base, None, old) is base and "scene_edits" not in old
    with pytest.raises(HTTPException, match="场景已更新"):
        apply_scene_edits(base.model_copy(update={"name":"变更场景"}), edit)


def test_twin_refuses_different_prepared_version_and_protects_recorded_track():
    base = get_scenario_by_id("highway-high-speed-001")
    with pytest.raises(HTTPException, match="重新核对"):
        freeze(base, {"expected_scenario_sha256":"0"*64})
    base = base.model_copy(update={"route":base.route.model_copy(update={"type":"recorded"})})
    edit = SceneEdits(revision=scene_revision(base),
                      changes={"route":{**base.route.model_dump(), "waypoints":[]}})
    with pytest.raises(HTTPException, match="原始轨迹只读"):
        apply_scene_edits(base, edit)

def test_duplex_conflict_blocks_preparation_and_terminal_note_keeps_wiring_valid():
    from app.services.road_test.run_settings import check_downlink_band
    from app.services.road_test.scenario_reference import same_operating_conditions
    scene = get_scenario_by_id("highway-high-speed-001")
    original = scene.model_dump(mode="json")
    assert scene_revision(scene) == scene_revision(scene.model_copy(update={"created_at":None}))
    changed = {**original, "network":{**original["network"], "terminal_protocol":"车载终端"}}
    assert same_operating_conditions(original, scenario_digest(original), changed)
    invalid = scene.model_copy(update={"network":scene.network.model_copy(update={"duplex_mode":"FDD"})})
    reasons = []
    check_downlink_band(invalid.network, 3500, reasons)
    assert "TDD" in reasons[0] and "FDD" in reasons[0]
    with pytest.raises(HTTPException, match="双工"):
        freeze(invalid, {})


def test_quick_band_change_uses_effective_duplex_without_masking_explicit_conflict():
    from app.services.road_test.run_settings import network_overrides
    preset = {"type":"5G_NR", "band":"n78", "duplex_mode":"TDD"}
    overrides = network_overrides({"band":"n1"}, preset)
    assert overrides["duplex_mode"] == "FDD" and overrides["scs_khz"] is None
    assert "duplex_mode" not in network_overrides({"band":"n78"}, {**preset, "duplex_mode":"FDD"})
