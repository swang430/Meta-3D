"""仅在本次执行使用的场景参数。保留原始场景和历史执行。"""
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from app.schemas.road_test.scenario import RoadTestScenario, ScenarioUpdate
from .scenario_reference import scene_revision


class SceneEdits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str
    changes: ScenarioUpdate


def apply_scene_edits(scenario, edits, selection=None):
    if selection is not None:
        if edits is None:
            selection.pop("scene_edits", None)
        else:
            selection["scene_edits"] = edits.model_dump(mode="json", exclude_unset=True)
    if edits is None:
        return scenario
    original = scenario.model_dump(mode="json")
    if edits.revision != scene_revision(scenario):
        raise HTTPException(409, "场景已更新，请清除本次场景修改，重新读取后再核对。")
    changes = edits.changes.model_dump(exclude_unset=True)
    if "route" in changes and scenario.route.type != "generated" and changes["route"] != original["route"]:
        raise HTTPException(422, "原始轨迹只读，请选择其他轨迹或调整测试参数。")
    try:
        return RoadTestScenario.model_validate({**original, **changes})
    except ValidationError as exc:
        raise HTTPException(422, "本次场景参数无效：" + exc.errors()[0]["msg"]) from exc
