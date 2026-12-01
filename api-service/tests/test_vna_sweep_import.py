"""网络分析仪原始文件按实际频点和传输方向回读。"""
import pytest

from app.services.calibration.vna_sweep import read_s21, compare_sweeps


def test_touchstone_preserves_forward_phase_and_frequency():
    raw = b"! two-port\n# MHz S RI R 50\n100 0 0 0 .5 .7 0 0 0\n101 0 0 -1 0 .7 0 0 0"
    first, second = read_s21("cable.s2p", raw)
    assert first["frequency_hz"] == 100_000_000
    assert first["gain_db"] == pytest.approx(-6.0205999)
    assert first["phase_deg"] == 90
    assert second["phase_deg"] == 180


def test_same_actual_frequency_in_ghz_and_hz_matches_exactly():
    before = read_s21("before.s2p", b"# GHz S DB R 50\n1.00001 -40 0 -3 0 -2 0 -40 0")
    after = read_s21("after.csv", b"frequency_hz,s21_db\n1000010000,-1\n1000010001,-2")
    assert before[0]["frequency_hz"] == 1_000_010_000
    assert compare_sweeps(before, after) == [
        {"frequency_hz": 1_000_010_000, "gain_change_db": 2, "phase_change_deg": None}]


def test_magnitude_only_and_no_frequency_interpolation():
    rows = read_s21("cable.csv", b"frequency_hz,s21_db\n100000000,-6\n103000000,-7")
    other = read_s21("new.csv", b"frequency_hz,s21_db,phase_deg\n100000000,-5,2\n101000000,-7,10")
    assert rows[0]["phase_deg"] is None
    assert compare_sweeps(rows, other) == [
        {"frequency_hz": 100000000, "gain_change_db": 1, "phase_change_deg": None}]


@pytest.mark.parametrize("raw", [
    b"# GHz Y RI R 50\n1 0 0 1 0 1 0 0 0",
    b"# GHz S RI R 50\n1 0 0 1 0 1 0 0",
    b"# GHz S RI R 50\n1 0 0 nan 0 1 0 0 0",
    b"# GHz S DB R 50\n1 0 0 -3 0 -3 0 0 0\n1 0 0 -3 0 -3 0 0 0",
])
def test_reject_ambiguous_or_incomplete_sweep(raw):
    with pytest.raises(ValueError):
        read_s21("c.s2p", raw)


def test_different_measured_frequencies_do_not_produce_a_difference():
    before = read_s21("before.s2p", b"# GHz S DB R 50\n1.00001 -40 0 -3 0 -2 0 -40 0")
    after = read_s21("after.csv", b"frequency_hz,s21_db\n1000010000.00000005,-1")
    assert compare_sweeps(before, after) == []


@pytest.mark.parametrize("token", ["1e_9", "1__00"])
def test_invalid_spelling_is_not_a_measured_frequency(token):
    with pytest.raises(ValueError, match="频点"):
        read_s21("invalid.csv", f"frequency_hz,s21_db\n{token},-3".encode())


def test_old_history_reads_original_frequency_with_digit_separators():
    from types import SimpleNamespace
    from app.api.vna_sweep import _summary

    raw = b"frequency_hz,s21_db\n1_000_000_000.00000005,-3"
    row = SimpleNamespace(id=None, lab_id=None, topology_id=None, revision=1, connection_id="c",
                          filename="old.csv", sha256="", created_at=None, raw=raw,
                          details=dict(start_hz=1e9, end_hz=1e9))
    assert _summary(row)["start_hz"] == "1000000000.00000005"
    with pytest.raises(ValueError):
        read_s21(row.filename, raw)
