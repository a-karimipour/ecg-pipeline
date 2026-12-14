"""Tests for the quality checks: each check is tried on a signal that is good and on one that is bad."""
import numpy as np
import pytest

from helpers import make_record
from ecgpipe import quality
from ecgpipe.db import connect
from ecgpipe.importer import import_database

FS = 250


def noisy_ecg_like(seconds=20, seed=1):
    """A signal that moves all the time (sine plus noise), so no check should complain."""
    t = np.arange(seconds * FS) / FS
    rng = np.random.default_rng(seed)
    return 1.0 * np.sin(2 * np.pi * 1.2 * t) + 0.05 * rng.normal(size=t.size)


# ---------------------------------------------------------------- signal checks

def test_good_signal_passes_all_signal_checks():
    x = noisy_ecg_like()
    assert quality.check_missing_values(x)[0] == "pass"
    assert quality.check_flat_run(x, FS)[0] == "pass"
    assert quality.check_clipping(x)[0] == "pass"
    assert quality.check_amplitude(x)[0] == "pass"


def test_missing_values_are_found():
    x = noisy_ecg_like()
    x[:10] = np.nan                       # 10 of 5000 samples = 0.2 %
    status, value, _ = quality.check_missing_values(x)
    assert status == "warn" and value == pytest.approx(0.002)
    x[:100] = np.nan                      # 2 %
    assert quality.check_missing_values(x)[0] == "fail"


def test_flat_run_is_measured_in_seconds():
    x = noisy_ecg_like()
    x[1000:1000 + FS] = 0.3               # 1 second without change
    status, seconds, _ = quality.check_flat_run(x, FS)
    assert status == "warn" and seconds == pytest.approx(1.0, abs=0.01)
    x[1000:1000 + 3 * FS] = 0.3           # 3 seconds
    assert quality.check_flat_run(x, FS)[0] == "fail"


def test_a_missing_value_breaks_a_flat_run():
    x = np.zeros(10 * FS)
    x[5 * FS] = np.nan                    # a NaN is not "no change", it splits the run in two
    assert quality.check_flat_run(x, FS)[1] == pytest.approx(5.0, abs=0.01)


def test_clipping_is_found_when_the_signal_sits_at_its_limit():
    x = noisy_ecg_like()
    x[::10] = x.max()                     # 10 % of the samples at the top
    status, fraction, _ = quality.check_clipping(x)
    assert status == "fail" and fraction > 0.09


def test_constant_signal_counts_as_fully_clipped():
    assert quality.check_clipping(np.ones(100))[:2] == ("fail", 1.0)


def test_amplitude_too_high_and_too_low_give_a_warning():
    x = noisy_ecg_like()
    assert quality.check_amplitude(x * 15)[0] == "warn"       # reaches about 15 mV
    assert quality.check_amplitude(x * 0.1)[0] == "warn"      # moves about 0.2 mV in total


def test_longest_constant_run():
    assert quality.longest_constant_run(np.array([1, 2, 2, 2, 3, 3])) == 3
    assert quality.longest_constant_run(np.array([1, 2, 3])) == 1
    assert quality.longest_constant_run(np.array([])) == 0


# ---------------------------------------------------------------- annotation checks

def test_annotations_outside_the_signal_fail():
    assert quality.check_annotations_in_range(np.array([0, 10, 99]), 100)[0] == "pass"
    status, outside, _ = quality.check_annotations_in_range(np.array([-1, 10, 100]), 100)
    assert status == "fail" and outside == 2


def test_annotations_that_go_backwards_fail():
    assert quality.check_annotations_sorted(np.array([1, 2, 2, 5]))[0] == "pass"
    assert quality.check_annotations_sorted(np.array([1, 5, 3]))[0] == "fail"


def test_unknown_symbols_fail():
    assert quality.check_annotation_symbols(["N", "V", "(", "p"])[0] == "pass"
    status, _, detail = quality.check_annotation_symbols(["N", "#", "Z"])
    assert status == "fail" and "#" in detail and "Z" in detail


def test_regular_beats_pass_and_impossible_intervals_warn():
    regular = np.arange(0, 100 * FS, FS)                      # one beat per second
    assert quality.check_beat_intervals(regular, ["N"] * len(regular), FS)[0] == "pass"
    beats = list(regular)
    beats[50] = beats[49] + 5                                 # two beats 0.02 s apart
    status, fraction, _ = quality.check_beat_intervals(np.array(beats), ["N"] * len(beats), FS)
    assert status == "warn" and fraction > 0


def test_only_beat_symbols_are_used_for_intervals():
    samples = np.array([0, 10, 250, 500])
    symbols = ["+", "~", "N", "N"]                            # rhythm and noise marks are not beats
    assert quality.check_beat_intervals(samples, symbols, FS)[0] == "pass"


def test_too_few_beats_cannot_be_checked():
    assert quality.check_beat_intervals(np.array([100]), ["N"], FS)[0] == "warn"


def test_metadata():
    assert quality.check_metadata(69, "M")[0] == "pass"
    status, missing, detail = quality.check_metadata(None, "F")
    assert status == "warn" and missing == 1 and "age" in detail


# ---------------------------------------------------------------- whole record

@pytest.fixture
def conn():
    connection = connect(":memory:")
    yield connection
    connection.close()


def results_by_check(conn):
    rows = conn.execute("SELECT check_name, target, status FROM quality_checks").fetchall()
    return {(row["check_name"], row["target"]): row["status"] for row in rows}


def test_run_all_on_a_good_and_a_bad_record(tmp_path, conn):
    good = np.column_stack([noisy_ecg_like(seed=1), noisy_ecg_like(seed=2)])
    bad = good.copy()
    bad[1000:1000 + 3 * FS, 0] = 0.3      # channel 0: 3 seconds flat
    beats = list(range(0, 20 * FS, FS))   # one beat per second
    make_record(tmp_path, "mitdb", "good", FS, len(good), ["50 M 1 1 x1"], {"atr": (beats, ["N"] * 20)}, signal=good)
    make_record(tmp_path, "mitdb", "bad", FS, len(bad), ["no age here"],
                {"atr": ([10, 5000 + 1, 99999], ["N", "N", "N"])}, signal=bad)
    import_database(conn, "mitdb", tmp_path, names=["good", "bad"], fetch=False)

    assert quality.run_all(conn) == 2

    worst = {row["name"]: row["worst_status"] for row in conn.execute(
        "SELECT r.name, q.worst_status FROM records r JOIN record_quality q ON q.record_id = r.id")}
    assert worst == {"good": "pass", "bad": "fail"}

    bad_id = conn.execute("SELECT id FROM records WHERE name = 'bad'").fetchone()[0]
    found = {(r["check_name"], r["target"]): r["status"] for r in conn.execute(
        "SELECT check_name, target, status FROM quality_checks WHERE record_id = ?", (bad_id,))}
    assert found[("flat_run", "channel:MLII")] == "fail"
    assert found[("flat_run", "channel:V5")] == "pass"
    assert found[("annotations_in_range", "annotator:atr")] == "fail"   # sample 99999 is outside
    assert found[("metadata", "record")] == "warn"


def test_run_all_twice_does_not_duplicate_results(tmp_path, conn):
    signal = np.column_stack([noisy_ecg_like(seed=1), noisy_ecg_like(seed=2)])
    make_record(tmp_path, "mitdb", "good", FS, len(signal), ["50 M 1 1 x1"],
                {"atr": (list(range(0, 20 * FS, FS)), ["N"] * 20)}, signal=signal)
    import_database(conn, "mitdb", tmp_path, names=["good"], fetch=False)

    quality.run_all(conn)
    first = conn.execute("SELECT COUNT(*) FROM quality_checks").fetchone()[0]
    quality.run_all(conn)

    assert conn.execute("SELECT COUNT(*) FROM quality_checks").fetchone()[0] == first


def test_selected_beats_files_are_not_checked_for_beat_intervals(tmp_path, conn):
    signal = np.column_stack([noisy_ecg_like(seed=1), noisy_ecg_like(seed=2)])
    make_record(tmp_path, "qtdb", "r", FS, len(signal), ["50 M 1 1 x1"],
                {"man": ([100, 2000, 4000], ["N", "N", "N"])}, signal=signal)
    # replace the description written by the helper: this file holds selected beats only
    (tmp_path / "qtdb" / "ANNOTATORS").write_text("man\treference beat annotations for selected beats only\n")
    import_database(conn, "qtdb", tmp_path, names=["r"], fetch=False)

    quality.run_all(conn)

    assert ("beat_intervals", "annotator:man") not in results_by_check(conn)
    assert ("annotations_in_range", "annotator:man") in results_by_check(conn)
