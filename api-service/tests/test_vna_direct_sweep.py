"""直接采集以仪器回读的频点和复数传输值为准。"""
import json
from decimal import Decimal

import pytest

from app.services.calibration.vna_sweep import read_s21


def capture(axis, pairs):
    return json.dumps({"frequency_hz_reply": axis, "s21_sdata_reply": pairs}).encode()


def test_direct_sweep_retains_actual_frequencies_phase_and_null_at_zero():
    raw = capture("1000000000.00000001,1200000000,1500000000", "0,1,0,0,0.5,0")
    rows = read_s21("正向传输.zna.json", raw)
    assert [row["frequency_hz"] for row in rows] == [
        Decimal("1000000000.00000001"), Decimal("1200000000"), Decimal("1500000000")
    ]
    assert (rows[0]["gain_db"], rows[0]["phase_deg"]) == (0, 90)
    assert (rows[1]["gain_db"], rows[1]["phase_deg"]) == (None, None)
    assert rows[2]["gain_db"] == pytest.approx(-6.020599913)


@pytest.mark.parametrize("axis,pairs", [("10,20", "1,0,1"), ("10,20", "1,0"), ("10", "NaN,1")])
def test_direct_sweep_rejects_truncated_or_nonfinite_complex_samples(axis, pairs):
    with pytest.raises(ValueError, match="复数|有限"):
        read_s21("正向传输.zna.json", capture(axis, pairs))


def test_mock_driver_runs_shared_sweep_and_cancellation():
    from app.hal.vna import MockVNA
    driver = MockVNA("mock-vna", {})
    identity, raw = driver.capture_prepared_s21(lambda: False)
    assert "SIMULATED" in identity
    assert [point["phase_deg"] for point in read_s21("模拟.zna.json", raw)] == [0, 90, 180]
    with pytest.raises(InterruptedError):
        driver.capture_prepared_s21(lambda: True)


@pytest.mark.parametrize("failure", ["sweep_timeout", "error_queue", "failed_stop", "output_still_on", "overload"])
def test_driver_attempts_both_stop_actions_and_never_returns_failed_data(failure):
    from app.hal.zna_s21_capture import capture_s21, SweepStopUnknown
    writes = []
    replies = {"*IDN?": "Rohde-Schwarz,ZNA26-4Port,1332450024100005,2.20", "SYST:LANG?": "'SCPI'",
               "INIT1:CONT?": "0", "SENS1:SWE:TYPE?": "LOG", "SENS1:SWE:COUN?": "1",
               "SENS1:SWE:POIN?": "1", "CALC1:PAR:CAT?": "'Trc1,S21'",
               "*OPC?": "1", "INIT1:IMM;*OPC?": "1", "CALC1:DATA:STIM?": "1e9",
               "CALC1:DATA? SDAT": "0,1"}
    def query(cmd):
        if cmd == "SYST:ERR?":
            return '-1,"setup failed"' if failure == "error_queue" and writes[-1:] == ["FORM:DATA ASC"] else '0,"No error"'
        if cmd == "OUTP?":
            return "1" if "OUTP OFF" not in writes or failure == "output_still_on" else "0"
        if cmd in {"STAT:QUES:INT:HARD:COND?", "STAT:QUES:INT:HARD:EVEN?"}:
            return "8" if failure == "overload" and "INIT1:IMM;*OPC" in writes else "0"
        if cmd == "*ESR?" and not (failure == "sweep_timeout" and "INIT1:IMM;*OPC" in writes):
            return "1" if "INIT1:IMM;*OPC" in writes else "0"
        if cmd == "*ESR?" and failure == "sweep_timeout":
            raise TimeoutError("扫频超时")
        return replies[cmd]
    def write(cmd):
        writes.append(cmd)
        if cmd == "INIT1:STOP" and failure == "failed_stop":
            raise OSError("停止未确认")
    expected = {"sweep_timeout": TimeoutError, "error_queue": ValueError,
                "failed_stop": SweepStopUnknown, "output_still_on": SweepStopUnknown, "overload": ValueError}
    with pytest.raises(expected[failure]):
        capture_s21(query, write, lambda: False)
    assert writes[-2:] == ["INIT1:STOP", "OUTP OFF"]


def test_upload_cannot_declare_direct_acquisition():
    from app.api.vna_sweep import ImportedMeasurement
    from pydantic import ValidationError
    with pytest.raises(ValidationError) as caught:
        ImportedMeasurement.model_validate(dict(revision=1, connection_id="cable", direction="forward",
            source="instrument_direct", instrument="ZNA", measured_at="2026-12-01T00:00:00Z"))
    assert [e["loc"] for e in caught.value.errors()] == [("source",)]


def test_wrong_instrument_model_refused_before_any_write():
    from app.hal.zna_s21_capture import capture_s21
    writes = []
    from app.hal.zna_s21_capture import SweepStopUnknown
    with pytest.raises(SweepStopUnknown, match="型号"):
        capture_s21(lambda command: "Rohde&Schwarz,ZNA26,12345,4", writes.append,
                    lambda: False, expected_model="ZNA67")
    assert writes == []


def test_interrupted_visa_query_discards_session_and_reports_unknown():
    from unittest.mock import Mock
    from app.hal.rs_zna import RealRsZnaDriver
    from app.hal.zna_s21_capture import SweepStopUnknown

    transport = Mock()
    driver = RealRsZnaDriver("test-zna", {"endpoint": "192.0.2.1"})
    driver._visa_session = transport
    transport.query.side_effect = TimeoutError("no reply")
    with pytest.raises(SweepStopUnknown, match="重新连接"):
        driver.capture_prepared_s21(lambda: False, expected_model="ZNA67")
    transport.close.assert_called_once()
    assert driver._visa_session is None


def test_unconfirmed_previous_stop_blocks_retry_until_manual_check(tmp_path):
    import asyncio
    from uuid import uuid4
    from fastapi import HTTPException
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.api import vna_capture as jobs
    from app.db.database import Base
    from app.models.diagnostic_run import DiagnosticRun

    engine = create_engine(f"sqlite:///{tmp_path/'recovery.db'}")
    Base.metadata.create_all(engine)
    lab, topology, run_id = uuid4(), uuid4(), uuid4()
    request = jobs.CaptureRequest(topology_id=topology, revision=0, connection_id="cable",
        direction="forward", mode="simulated", passive_cable_confirmed=True, reference_planes="两端",
        calibration_reference="模拟双端口", applied_corrections="无")
    with Session(engine) as db:
        row = DiagnosticRun(id=run_id, lab_profile_id=lab, target_name=jobs.TARGET, kind="scpi_sequence",
                            params=request.model_dump(mode="json"))
        jobs._set_state(row, "running", "采集进程意外中断")
        db.add(row)
        db.commit()
        assert jobs.status(lab, run_id, db).status == "stop_unknown"
        with pytest.raises(HTTPException) as refused:
            asyncio.run(jobs.start(lab, request, db))
        assert refused.value.status_code == 409 and str(run_id) in refused.value.detail
        assert jobs.confirm_stopped(lab, run_id, db).status == "stop_checked"
        assert jobs.status(lab, run_id, db).sweep_id is None
        with pytest.raises(HTTPException) as again:
            asyncio.run(jobs.start(lab, request, db))
        assert str(run_id) not in str(again.value.detail)
    engine.dispose()


def test_full_length_direct_sweep_is_readable_without_relaxing_upload_limit():
    from app.services.calibration.vna_sweep import MAX_BYTES

    count = 100001  # ZNA 手册第 1727 页，频率扫频支持的最大点数。
    raw = capture(",".join(str(1000000000 + i) for i in range(count)),
                  ",".join(["1.0000000000E+000,0.0000000000E+000"] * count))
    assert len(raw) > MAX_BYTES
    samples = read_s21("S21.zna.json", raw)
    assert len(samples) == count
    assert samples[-1]["frequency_hz"] == 1000100000
    with pytest.raises(ValueError, match="2 MiB"):
        read_s21("import.csv", raw)


@pytest.mark.parametrize("output,expected", [("0", InterruptedError), ("1", RuntimeError)])
def test_cancel_before_worker_starts_still_verifies_stop(output, expected):
    from app.hal.zna_s21_capture import capture_s21
    operations = []
    replies = {"*IDN?": "Rohde-Schwarz,ZNA67-4Port,12345,4", "SYST:LANG?": "SCPI",
               "*OPC?": "1", "OUTP?": output, "SYST:ERR?": '0,"No error"'}
    def query(command):
        operations.append(command)
        return replies[command]
    with pytest.raises(expected):
        capture_s21(query, operations.append, lambda: True, expected_model="ZNA67")
    assert operations == ["*IDN?", "SYST:LANG?", "INIT1:STOP", "OUTP OFF", "*OPC?", "OUTP?", "SYST:ERR?"]
