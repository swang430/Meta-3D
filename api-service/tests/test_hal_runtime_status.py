"""Read the process driver inventory through the real route without starting hardware."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.instrument import router
from app.services import instrument_hal_service as hal


@pytest.fixture
def status(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    monkeypatch.setattr(hal, "_hal_service", None)
    monkeypatch.setattr(hal, "_hal_lifecycle_lock", None)
    with TestClient(app) as client:
        def read():
            response = client.get("/api/v1/instruments/hal/status")
            assert response.status_code == 200
            return response.json()
        yield read


def test_read_does_not_install_an_implicit_mock_service(status):
    data = status()
    assert hal._hal_service is None
    assert data["runtime_state"] == "unavailable"
    assert data["mode"] == "unknown"
    assert data["driver_modes"] == {}
    assert data["readiness_generated_at_iso"] is None


def test_global_mock_does_not_hide_real_override_or_missing_driver(status):
    service = hal.InstrumentHALService()
    hal._hal_service = service
    real_class = hal.get_real_driver_class("baseStation", "CMW500")
    # No constructor or transport; use the actual registered class identity.
    service.drivers = {
        "baseStation": object.__new__(real_class),
        "channelEmulator": object.__new__(hal.MockChannelEmulator),
        "vna": object.__new__(real_class),
        "positioner": object(),
        "signalAnalyzer": object.__new__(hal.MockBaseStation),
    }
    assert status()["runtime_state"] == "unavailable"
    service._initialized = True
    service.last_readiness_report = SimpleNamespace(generated_at_iso="2026-12-12T12:00:00.123456")
    data = status()
    assert data["readiness_generated_at_iso"] == "2026-12-12T12:00:00.123456"
    assert data["mode"] == "mock"
    assert data["driver_count"] == 5
    assert data["active_drivers"] == list(service.drivers)
    assert data["runtime_state"] == "ready"
    assert data["driver_modes"] == {
        "baseStation": "real", "channelEmulator": "mock", "vna": "unknown",
        "positioner": "unknown", "signalAnalyzer": "unknown",
        "vectorSignalGenerator": "unloaded", "rfSwitch": "unloaded",
    }


def test_forced_mock_and_reload_do_not_claim_real_or_stable(status):
    service = hal.InstrumentHALService(hal.DriverMode.MOCK_FORCE)
    hal._hal_service = service
    service._initialized = True
    service.drivers = {"baseStation": object.__new__(hal.MockBaseStation)}
    data = status()
    assert data["mode"] == "mock_force"
    assert data["driver_modes"]["baseStation"] == "mock"
    asyncio.run(hal._get_lifecycle_lock().acquire())
    try:
        busy = status()
        assert busy["runtime_state"] == "reloading"
        assert busy["driver_modes"] == {}
    finally:
        hal._get_lifecycle_lock().release()
