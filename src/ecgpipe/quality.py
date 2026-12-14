"""Automatic quality checks for the imported ECG records.

Each check returns (status, value, detail):
    status  'pass', 'warn' or 'fail'
    value   the measured number
    detail  one sentence that explains the result

The limits in THRESHOLDS are simple defaults. I chose them after looking at the
distribution of these two databases (for example, the longest flat run in MIT-BIH is
0.74 s, the ADC limit of MIT-BIH is +-5.12 mV). They are not clinical limits.

Run from the project folder:
    python -m ecgpipe.quality
"""
import argparse
import warnings

import numpy as np
import wfdb
from wfdb.io.annotation import ann_label_table

from .db import connect

THRESHOLDS = {
    "missing_fraction": (0.0, 0.01),        # warn above 0, fail above 1 % of the samples
    "flat_run_seconds": (0.4, 2.0),         # warn from 0.4 s, fail from 2 s without any change
    "clipping_fraction": (0.001, 0.01),     # samples at the highest or lowest value: warn 0.1 %, fail 1 %
    "max_abs_mv": 10.0,                     # warn if the signal goes beyond +-10 mV
    "min_peak_to_peak_mv": 0.5,             # warn if the whole signal moves less than 0.5 mV
    "rr_outlier_fraction": (0.005, 0.10),   # beat intervals outside 0.2 to 3 s: warn 0.5 %, fail 10 %
    "rr_seconds": (0.2, 3.0),
}

# Standard beat symbols (MIT-BIH beat annotation codes). Other symbols mark rhythm or noise.
BEAT_SYMBOLS = set("NLRBAaJSVrFejnE/fQ?")
KNOWN_SYMBOLS = set(ann_label_table["symbol"])


def grade(value, warn_limit, fail_limit):
    """'fail' from fail_limit, 'warn' from warn_limit (but a value of 0 is always fine)."""
    if value >= fail_limit:
        return "fail"
    if value >= warn_limit and value > 0:
        return "warn"
    return "pass"


# ---------------------------------------------------------------- signal checks

def longest_constant_run(x):
    """Length (in samples) of the longest stretch where the value does not change."""
    if len(x) == 0:
        return 0
    same = np.concatenate(([0], (np.diff(x) == 0).astype(np.int8), [0]))
    edges = np.flatnonzero(np.diff(same))
    if len(edges) == 0:
        return 1
    return int((edges[1::2] - edges[0::2]).max()) + 1


def check_missing_values(signal):
    fraction = float(np.isnan(signal).mean()) if len(signal) else 1.0
    status = grade(fraction, *THRESHOLDS["missing_fraction"])
    return status, fraction, f"{fraction:.2%} of the samples are missing (NaN)"


def check_flat_run(signal, fs):
    # NaN is never equal to its neighbour, so missing samples split a flat run in two
    seconds = longest_constant_run(signal) / fs
    status = grade(seconds, *THRESHOLDS["flat_run_seconds"])
    return status, seconds, f"the longest stretch without any change is {seconds:.2f} s"


def check_clipping(signal):
    valid = signal[~np.isnan(signal)]
    if len(valid) == 0:
        return "fail", 1.0, "no valid samples"
    fraction = float((valid == valid.max()).mean() + (valid == valid.min()).mean())
    if valid.max() == valid.min():
        fraction = 1.0
    status = grade(fraction, *THRESHOLDS["clipping_fraction"])
    return status, fraction, f"{fraction:.3%} of the samples are at the highest or lowest value"


def check_amplitude(signal):
    valid = signal[~np.isnan(signal)]
    if len(valid) == 0:
        return "fail", float("nan"), "no valid samples"
    max_abs = float(np.abs(valid).max())
    peak_to_peak = float(valid.max() - valid.min())
    if max_abs > THRESHOLDS["max_abs_mv"]:
        return "warn", max_abs, f"the signal reaches {max_abs:.1f} mV, which is unusually high for an ECG"
    if peak_to_peak < THRESHOLDS["min_peak_to_peak_mv"]:
        return "warn", peak_to_peak, f"the signal moves only {peak_to_peak:.2f} mV in total"
    return "pass", max_abs, f"the signal reaches {max_abs:.1f} mV, peak to peak {peak_to_peak:.1f} mV"


# ---------------------------------------------------------------- annotation checks

def check_annotations_in_range(samples, n_samples):
    outside = int(((samples < 0) | (samples >= n_samples)).sum())
    status = "fail" if outside else "pass"
    return status, float(outside), f"{outside} annotations lie outside the signal (0 to {n_samples - 1})"


def check_annotations_sorted(samples):
    backwards = int((np.diff(samples) < 0).sum())
    status = "fail" if backwards else "pass"
    return status, float(backwards), f"{backwards} annotations are earlier than the one before"


def check_annotation_symbols(symbols):
    unknown = sorted({symbol for symbol in symbols if symbol not in KNOWN_SYMBOLS})
    status = "fail" if unknown else "pass"
    return status, float(len(unknown)), (f"unknown symbols: {unknown}" if unknown else "all symbols are known")


def check_beat_intervals(samples, symbols, fs):
    """Intervals between consecutive beats should be between 0.2 and 3 s (20 to 300 beats per minute).

    Real pauses and fast rhythms exist, so a few outliers only give a warning.
    """
    beats = np.array([s for s, symbol in zip(samples, symbols) if symbol in BEAT_SYMBOLS])
    if len(beats) < 2:
        return "warn", float("nan"), f"only {len(beats)} beats, intervals cannot be checked"
    seconds = np.diff(beats) / fs
    low, high = THRESHOLDS["rr_seconds"]
    fraction = float(((seconds < low) | (seconds > high)).mean())
    status = grade(fraction, *THRESHOLDS["rr_outlier_fraction"])
    return status, fraction, f"{fraction:.2%} of {len(seconds)} beat intervals are outside {low} to {high} s"


# ---------------------------------------------------------------- record checks

def check_metadata(age, sex):
    missing = [name for name, value in (("age", age), ("sex", sex)) if value is None]
    status = "warn" if missing else "pass"
    return status, float(len(missing)), (f"missing in the header: {', '.join(missing)}" if missing
                                         else "age and sex are present")


def check_record(conn, record):
    """Run all checks on one record. Returns a list of (check_name, target, status, value, detail)."""
    results = []

    def add(name, target, outcome):
        results.append((name, target, *outcome))

    # metadata
    add("metadata", "record", check_metadata(record["age"], record["sex"]))

    # signal
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            signal = wfdb.rdrecord(record["path"]).p_signal
    except Exception as error:
        add("signal_readable", "record", ("fail", float("nan"), f"the signal cannot be read: {error}"))
        signal = None
    if signal is not None:
        length_ok = signal.shape[0] == record["n_samples"]
        add("signal_length", "record", (
            "pass" if length_ok else "fail", float(signal.shape[0]),
            f"the file has {signal.shape[0]} samples, the header says {record['n_samples']}"))
        channels = [row["name"] for row in conn.execute(
            "SELECT name FROM channels WHERE record_id = ? ORDER BY idx", (record["id"],))]
        for index, channel in enumerate(channels):
            target = f"channel:{channel}"
            column = signal[:, index]
            add("missing_values", target, check_missing_values(column))
            add("flat_run", target, check_flat_run(column, record["fs"]))
            add("clipping", target, check_clipping(column))
            add("amplitude", target, check_amplitude(column))

    # annotations
    annotators = conn.execute(
        "SELECT DISTINCT a.annotator, n.description, n.kind FROM annotations a "
        "JOIN annotators n ON n.extension = a.annotator AND n.database = ? "
        "WHERE a.record_id = ?", (record["database"], record["id"])).fetchall()
    if not annotators:
        add("has_annotations", "record", ("warn", 0.0, "the record has no annotations"))
    for annotator in annotators:
        rows = conn.execute(
            "SELECT sample, symbol FROM annotations WHERE record_id = ? AND annotator = ? ORDER BY rowid",
            (record["id"], annotator["annotator"])).fetchall()
        samples = np.array([row["sample"] for row in rows])
        symbols = [row["symbol"] for row in rows]
        target = f"annotator:{annotator['annotator']}"
        add("annotations_in_range", target, check_annotations_in_range(samples, record["n_samples"]))
        add("annotations_sorted", target, check_annotations_sorted(samples))
        add("annotation_symbols", target, check_annotation_symbols(symbols))
        # beat intervals only make sense if the file has every beat, not selected beats only
        if annotator["kind"] == "beat" and "selected" not in annotator["description"]:
            add("beat_intervals", target, check_beat_intervals(samples, symbols, record["fs"]))
    return results


def run_all(conn, limit=None):
    """Run the checks on every record and store the results (earlier results are replaced)."""
    records = conn.execute("SELECT * FROM records ORDER BY id").fetchall()
    if limit is not None:
        records = records[:limit]
    for record in records:
        results = check_record(conn, record)
        with conn:
            conn.execute("DELETE FROM quality_checks WHERE record_id = ?", (record["id"],))
            conn.executemany(
                "INSERT INTO quality_checks (record_id, check_name, target, status, value, detail) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(record["id"], name, target, status,
                  None if value is None or np.isnan(value) else float(value), detail)
                 for name, target, status, value, detail in results])
    return len(records)


def main():
    parser = argparse.ArgumentParser(description="Run quality checks on the imported records.")
    parser.add_argument("--db", default="data/ecg.db", help="SQLite file (default: data/ecg.db)")
    parser.add_argument("--limit", type=int, help="only the first N records")
    args = parser.parse_args()

    conn = connect(args.db)
    count = run_all(conn, limit=args.limit)
    print(f"{count} records checked")
    for status, n in conn.execute("SELECT worst_status, COUNT(*) FROM record_quality GROUP BY 1 ORDER BY 1"):
        print(f"  {status}: {n} records")
    print("checks that did not pass:")
    for name, status, n in conn.execute(
            "SELECT check_name, status, COUNT(*) FROM quality_checks WHERE status != 'pass' "
            "GROUP BY 1, 2 ORDER BY 3 DESC"):
        print(f"  {name} ({status}): {n}")


if __name__ == "__main__":
    main()
