from unittest.mock import AsyncMock, Mock

import pytest

from app.hal.base_station import CellState
from app.services.road_test import conducted_hardware as hardware


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["", "busy", "playing", "refused", "stale", "unexpected_state"])
async def test_idle_configuration_applies_case_then_verifies_without_rf(fault):
    point = (2565000000, 20, -50)
    scope = dict(zip(("center_frequency_hz", "bandwidth_mhz", "lte_rs_epre_dbm"), point))
    station = Mock(spec=["conducted_cell","stop_signaling","ensure_safe_idle","get_cell_state","set_cell_config","read_lte_conducted_working_point"])
    station.conducted_cell = "PCC"
    station.stop_signaling = AsyncMock(return_value=True)
    station.ensure_safe_idle = AsyncMock(return_value=True)
    station.get_cell_state = AsyncMock(side_effect=[
        CellState.CONNECTED if fault=="busy" else CellState.OFF,
        CellState.CONNECTED if fault=="unexpected_state" else CellState.OFF])
    station.set_cell_config = AsyncMock(return_value=fault!="refused")
    station.read_lte_conducted_working_point = AsyncMock(return_value=(
        (None, 10, -32.8) if fault=="stale" else point))
    channel = Mock(spec=["read_playback_state"])
    channel.read_playback_state = AsyncMock(return_value="RUNNING" if fault=="playing" else "CLOSED")
    if fault:
        with pytest.raises(RuntimeError):
            await hardware.configure_idle_b41(station, channel, scope)
    else:
        assert await hardware.configure_idle_b41(station, channel, scope) == point
    if fault in ("busy","playing"):
        station.set_cell_config.assert_not_awaited()
    else:
        station.set_cell_config.assert_awaited_once_with(dict(
            frequency_mhz=2565, bandwidth_mhz=20, dl_power_dbm=-50, mimo_layers=2,
            band="B41", duplex="TDD", earfcn=40340))


@pytest.mark.asyncio
async def test_start_applies_frozen_working_point_before_route_or_rf():
    import asyncio

    scope = {"center_frequency_hz":2565000000,"bandwidth_mhz":20,"lte_rs_epre_dbm":-50}
    setup = {"diagnostic": {}, "asset":{"instrument_path":"valid.smu"},
             "port_mapping":[{"input_port":t,"output_port":r} for t in (1,2) for r in (1,2)],
             "binding":{"real_preflight":{"diagnostic_power":{"scope":scope,"applicable":True}}}}
    # 设备拒绝本次设定。后面没有路由/发射方法，若继续控制就会使测试失败。
    station = Mock(spec=["conducted_cell","get_cell_state","set_cell_config","stop_signaling","ensure_safe_idle"])
    station.conducted_cell = "PCC"
    station.stop_signaling = AsyncMock(return_value=True)
    station.ensure_safe_idle = AsyncMock(return_value=True)
    station.get_cell_state = AsyncMock(return_value=CellState.OFF)
    station.set_cell_config = AsyncMock(return_value=False)
    channel = Mock(spec=["read_playback_state"])
    channel.read_playback_state = AsyncMock(return_value="CLOSED")
    with pytest.raises(RuntimeError, match="未确认用例的小区配置"):
        async with hardware.hardware_playback(setup,station,channel,asyncio.Event(),lambda:None,lambda:None):
            pytest.fail("配置被拒绝后不可启动播放")
    assert station.set_cell_config.await_args.args[0]["dl_power_dbm"] == -50
