"""Helper to build small synthetic PhysioNet records for the tests."""
import numpy as np
import wfdb


def make_record(root, database, name, fs, n_samples, comments, annotators, signal=None):
    """Write a tiny two-channel record and annotation files in PhysioNet format.

    signal: optional array (n_samples, 2); default is random noise

    annotators: {extension: (sample positions, symbols)}
    """
    folder = root / database
    folder.mkdir(parents=True, exist_ok=True)
    if signal is None:
        signal = np.random.default_rng(0).normal(size=(n_samples, 2))
    wfdb.wrsamp(name, fs=fs, units=["mV", "mV"], sig_name=["MLII", "V5"],
                p_signal=signal, fmt=["16", "16"], comments=comments, write_dir=str(folder))
    for extension, (samples, symbols) in annotators.items():
        # wfdb can read extensions with digits (pu0, q1c) but only writes letters,
        # so we write with letters and rename the file, as in the real QT database
        temporary = "".join(chr(ord("a") + int(c)) if c.isdigit() else c for c in extension)
        wfdb.wrann(name, temporary, np.array(samples), np.array(symbols), write_dir=str(folder))
        if temporary != extension:
            (folder / f"{name}.{temporary}").rename(folder / f"{name}.{extension}")
    # the ANNOTATORS file of the database lists the real annotation files, as on PhysioNet
    description = "reference beat annotations" if database == "mitdb" else "manually determined boundaries"
    listed = {line.split("\t")[0] for line in (folder / "ANNOTATORS").read_text().splitlines()} \
        if (folder / "ANNOTATORS").exists() else set()
    with open(folder / "ANNOTATORS", "a") as file:
        for extension in annotators:
            if extension not in listed:
                file.write(f"{extension}\t{description}\n")
