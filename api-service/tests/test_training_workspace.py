import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.services.instrument_hal_service import DriverMode, InstrumentHALService

TRAINING_URL = "postgresql://meta3d_trainer@127.0.0.1:5432/meta3d_mock"


@pytest.mark.parametrize("workspace,mock,url", [
    (False, True, TRAINING_URL),
    (False, True, TRAINING_URL.replace("meta3d_mock", "other?dbname=meta3d_mock")),
    (True, False, TRAINING_URL),
    (True, True, TRAINING_URL.replace("meta3d_mock", "meta3d_ota")),
    (True, True, TRAINING_URL.replace("meta3d_trainer@", "meta3d@")),
])
def test_reject_mixed_training_settings(workspace, mock, url):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, training_workspace=workspace, use_mock_instruments=mock,
                 database_url=url)


def test_even_real_instrument_override_stays_simulated_in_training(monkeypatch):
    monkeypatch.setattr(settings, "training_workspace", True)
    driver_service = InstrumentHALService(mode=DriverMode.REAL)
    assert driver_service.mode == DriverMode.MOCK_FORCE
    assert driver_service._decide_use_real("real") is False
