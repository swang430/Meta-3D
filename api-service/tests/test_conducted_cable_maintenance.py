from datetime import datetime, timezone
from types import SimpleNamespace

from app.services.road_test.conducted_maintenance import affected_paths, recalibration_reasons


def test_same_ports_new_output_cable_only_affects_one_receiver():
    mapping = [dict(tx=t, rx=r, input_port=t, output_port=r) for t in range(1,5) for r in (1,2)]
    edge = dict(start="ce", end="dut", source_port=2, target_port=2)
    assert [(p["tx"], p["rx"]) for p in affected_paths(edge, mapping, "bs", "ce", "dut")] == [(1,2),(2,2),(3,2),(4,2)]
    lab = SimpleNamespace(extra_metadata={"conducted_cable_changes":[dict(**edge, changed_at="2026-12-05T00:00:00+00:00")]})
    scope = dict(base_station_id="bs", channel_emulator_id="ce", dut_id="dut")
    reasons = recalibration_reasons(lab, scope, mapping, datetime(2026,12,4,tzinfo=timezone.utc))
    assert len(reasons)==1 and "1→2、2→2、3→2、4→2" in reasons[0]
    assert not recalibration_reasons(lab, scope, mapping, datetime(2026,12,6,tzinfo=timezone.utc))
