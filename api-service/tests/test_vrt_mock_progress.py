"""软件播放进度和设备、道路时钟不能相互代替。"""
import pytest

from app.services.instrument_hal_service import get_hal_service, is_mock_driver
from app.schemas.road_test import TestMode as Mode
from app.services.road_test import conducted_runner as runner
from app.services.road_test.measurement_evidence import measured_item
from tests.test_road_test_executions import _TestingSessionLocal, _isolated_db


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [Mode.OTA, Mode.CONDUCTED])
async def test_mock_sample_keeps_batch_position_separate_from_device_and_route(client, mode):
    with _TestingSessionLocal() as db:
        row = runner.executions.create(db, mode=mode, scenario_id="progress")
        row.status = "running"
        db.commit()
        key = str(row.id)
        drivers = get_hal_service().drivers
        assert all(is_mock_driver(d) for d in drivers.values())
        for elapsed in (0.0, 1.234567):
            await runner._sample(db, key, drivers["baseStation"], drivers["channelEmulator"], elapsed)
        response = client.get(f"/api/v1/road-test/executions/{key}/metrics")
        assert response.is_success, response.text
        items = response.json()["observations"]
        positions = [i for i in items if i["metric"] == "playback_position_s"]
        assert [i["value"] for i in positions] == [0, 1.234567]
        assert [i["time_s"] for i in items if i["metric"] == "dl_throughput_mbps"] == [0, 1.234567]
        assert all(i["provenance"] == "simulated" and not measured_item(i) for i in items)
        assert all(i["device_playback_time_s"] is None and i["source_frame_time_s"] is None for i in items)
