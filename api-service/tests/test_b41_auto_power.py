import csv
import hashlib
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest


def record(tmp_path, monkeypatch, approved_scope=None, **changes):
    monkeypatch.setenv("VRT_DIAGNOSTIC_POWER_DIR", str(tmp_path))
    scope = approved_scope or {"center_frequency_hz":2565000000, "lte_rs_epre_dbm":-15,"bandwidth_mhz":20}
    scope = {k:int(v) if type(v) is float and v.is_integer() else v for k,v in scope.items()}
    digest = hashlib.sha256(json.dumps(scope, ensure_ascii=False, sort_keys=True, separators=(",",":")).encode()).hexdigest()
    now = datetime.now(timezone.utc)
    rows = [dict(scope_sha256=digest, port=i, meter="bench", measured_at=(now-timedelta(minutes=10)).isoformat(),
                 valid_until=(now+timedelta(hours=1)).isoformat(), output_peak_dbm=0,
                 measured_loss_db=loss, dut_limit_dbm=20, dut_limit_source="DUT per connector",
                 margin_db=3, input_bound_dbm=-12, input_bound_source="fixture: independent upstream bound",
                 input_limit_dbm=0, input_limit_source="fixture: F64 connector rating",
                 input_uncertainty_db=1, rx_bound_dbm=4, rx_bound_source="fixture: unconditional receive-plane peak bound",
                 measured_setting_dbm="",measured_setting_source="",output_uncertainty_db=1) for i,loss in [(1,3),(2,3.5)]]
    rows[1].update(changes)
    with (tmp_path/f"b41-direct-{digest}.csv").open("w") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    return scope, [dict(tx=t,input_port=t,rx=r,output_port=r) for t in (1,2) for r in (1,2)]


def test_prepare_estimates_are_not_measurements_and_missing_policy_is_listed(tmp_path, monkeypatch):
    from app.services.road_test import conducted_diagnostic as diag
    scope,mapping=record(tmp_path,monkeypatch,input_bound_dbm="",margin_db="",rx_bound_source="")
    result=diag.direct_power(scope,mapping,60)
    assert not result["applicable"] and len(result["reasons"])>=3
    assert [r["estimated_rx_peak_dbm"] for r in result["estimates"]]==[-3,-3.5]
    assert "ports" not in result


@pytest.mark.parametrize("changes", [dict(rx_bound_dbm=17),dict(input_bound_dbm=-3),dict(output_uncertainty_db="nan"),
    dict(scope_sha256="another"),dict(port=1),dict(valid_until="2020-01-01T00:00:00+00:00")])
def test_invalid_or_insufficient_bound_never_authorizes_power(tmp_path,monkeypatch,changes):
    from app.services.road_test import conducted_diagnostic as diag
    scope,mapping=record(tmp_path,monkeypatch,**changes)
    assert not diag.direct_power(scope,mapping,60)["applicable"]


@pytest.mark.asyncio
async def test_auto_power_reads_settings_and_fresh_inputs_and_rejects_drift(tmp_path,monkeypatch):
    from app.services.road_test import conducted_diagnostic as diag
    from app.services.road_test.conducted_hardware import check_running_power, _verify_output_settings
    scope,mapping=record(tmp_path,monkeypatch)
    result=diag.direct_power(scope,mapping,60)
    assert result["applicable"] and all("dut_input" not in row for row in result["ports"])
    diag.check_still_valid(result,60)
    station,channel=AsyncMock(),AsyncMock()
    station.read_lte_conducted_working_point.return_value=(2565000000,20,-15)
    channel.read_conducted_output_setting.side_effect=[-17.,-18.,-17.,-18.,-17.,-16.]
    channel.measure_input.side_effect=[(-22,3),(-21,2)]*2
    channel.read_running_output_average_dbm.return_value=-16
    initial=await _verify_output_settings(channel,result,[1,2])
    current=await check_running_power(station,channel,result,initial)
    assert current["running_input_window_peak_dbm"]=={"1":-19,"2":-19}
    assert current["output_setting_readback_dbm"]=={"1":-17,"2":-18}
    with pytest.raises(RuntimeError):
        await check_running_power(station,channel,result,initial)


def test_replaced_bytes_and_changed_working_point_block(tmp_path,monkeypatch):
    from app.services.road_test import conducted_diagnostic as diag
    scope,mapping=record(tmp_path,monkeypatch)
    result=diag.direct_power(scope,mapping,60)
    assert result["applicable"]
    assert not diag.direct_power({**scope,"lte_rs_epre_dbm":-8},mapping,60)["applicable"]
    file=tmp_path/result["file"]
    file.write_bytes(file.read_bytes()+b"\n")
    with pytest.raises(RuntimeError):
        diag.check_still_valid(result,60)


@pytest.mark.asyncio
async def test_recent_inputs_do_not_replace_missing_fresh_peak(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from app.services.road_test.conducted_diagnostic import direct_power
    from app.services.road_test.conducted_hardware import recent_diagnostic_inputs, check_running_power
    scope,mapping=record(tmp_path,monkeypatch)
    result=direct_power(scope,mapping,60)
    station,channel=AsyncMock(),AsyncMock()
    channel.get_metrics.return_value=SimpleNamespace(metrics=dict(simulation_state="RUNNING",topology_source="readback",
        active_input_ports=[1,2],input_powers_dbm={1:-24,2:-25}))
    assert await recent_diagnostic_inputs(channel)=={"1":-24,"2":-25}
    station.read_lte_conducted_working_point.return_value=(2565000000,20,-15)
    channel.measure_input.return_value=None
    with pytest.raises(RuntimeError,match="无法测量"):
        await check_running_power(station,channel,result,{"1":-17,"2":-17})


@pytest.mark.asyncio
async def test_historical_setting_must_match_before_using_output_peak(tmp_path,monkeypatch):
    from app.services.road_test.conducted_diagnostic import direct_power
    from app.services.road_test.conducted_hardware import _verify_output_settings
    scope,mapping=record(tmp_path,monkeypatch,rx_bound_dbm="",rx_bound_source="",measured_setting_dbm=-17,
                         measured_setting_source="同一工作点双路同时测峰值时的设备回读")
    result=direct_power(scope,mapping,60)
    assert result["applicable"]
    channel=AsyncMock()
    channel.read_conducted_output_setting.side_effect=[-18,-16]
    with pytest.raises(RuntimeError,match="测峰值时"):
        await _verify_output_settings(channel,result,[1,2])
