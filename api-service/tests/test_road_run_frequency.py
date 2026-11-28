from tests.test_road_test_executions import _isolated_db


def test_run_frequency_is_validated_saved_and_shared_across_modes(client):
    root = "/api/v1/road-test"
    scenario_id = client.get(root + "/scenarios").json()[0]["id"]
    settings = {"center_frequency_mhz": 2565, "terminal_protocol": "终端 A",
                "traffic": {"type": "video", "direction": "DL", "data_rate_mbps": 12}}
    for mode in ("conducted", "ota"):
        payload = {"scenario_id": scenario_id, "test_settings": settings}
        response = client.post(f"{root}/{mode}/executions", json=payload)
        assert response.status_code == 201, response.text
        saved = response.json()["config"][mode]
        assert saved["test_settings"]["center_frequency_mhz"] == 2565
        assert saved["test_settings"]["traffic"]["data_rate_mbps"] == 12
        assert saved["operating_frequency_mhz"] == 2565
        assert not saved["ready"]
        invalid = {**settings, "center_frequency_mhz": 0}
        assert client.post(f"{root}/{mode}/prepare", json={**payload, "test_settings": invalid}).status_code == 422


def test_old_preparation_requires_same_frequency_or_new_preparation():
    from app.services.road_test.conducted_runner import _preparation_matches

    saved = {"scenario_snapshot": {"step_configuration": {"network_config": {"frequency_mhz": 3500}}}}
    assert _preparation_matches({**saved, "operating_frequency_mhz": 3500}, saved)
    assert not _preparation_matches({**saved, "operating_frequency_mhz": 3600}, saved)


def test_stale_simplified_route_edit_keeps_imported_waypoints(client):
    root = "/api/v1/road-test/scenarios"
    template = client.get(root + "/" + client.get(root).json()[0]["id"]).json()
    route = {"type": "generated", "waypoints": [], "duration_s": 15, "total_distance_m": 300}
    created = client.post(root, json={**template, "route": route}).json()
    url = root + "/" + created["id"]
    revision = client.get(url).headers["etag"]
    assert client.put(url, json={"route": template["route"], "description": "已导入航点"}).is_success
    stale = client.put(url, json={"route": route}, headers={"If-Match": revision})
    assert stale.status_code == 412
    assert client.put(url, json={"route": route}).status_code == 409
    saved = client.get(url).json()
    assert saved["route"]["waypoints"] == template["route"]["waypoints"] and saved["description"] == "已导入航点"


def test_nr_downlink_band_and_report_duplex_share_known_band_limits():
    from types import SimpleNamespace
    from app.services.road_test.run_settings import ConductedTestSettings, band_duplex, check_downlink_band

    for band, frequency, valid in ((" n1 ", 3500, False), ("n1", 1960, False),
                                   ("n1", 2140, True), ("n78 ", 2140, False),
                                   ("n41", 2565, True), ("n41", None, True),
                                   ("n999", None, False), ("n999", 3500, False)):
        settings = ConductedTestSettings(band=band, traffic={"type": "ftp", "direction": "DL"})
        reasons = []
        check_downlink_band(SimpleNamespace(type="5G_NR", band=settings.band), frequency, reasons)
        assert (not reasons) == valid
    assert band_duplex("5G_NR", "N1") == "FDD"
    assert band_duplex("5G_NR", "N41") == "TDD"
