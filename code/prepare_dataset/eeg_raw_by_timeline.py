#!/usr/bin/env python
"""
Filter raw Muse EEG CSVs according to experiment timelines (Level 0).

For each ID_Session in timeline.csv:
    - Load the corresponding raw EEG CSV (e.g. P01_LT.csv)
    - Convert 'ts' (Unix seconds) to UTC datetime
    - For each phase [t_start_iso, t_end_iso), assign phase_name/label/order
    - Drop samples outside all phases
    - Save filtered CSV with phase columns added

Usage: 
    python eeg_raw_by_timeline.py \
    --timeline ../data/processed/timeline.csv \
    --raw-dir ../data/raw/eeg \
    --out-dir ../data/processed/eeg_timeline

Outputs:
    - One trimmed CSV per ID_Session in out_dir:
        {ID_Session}_timeline_filtered.csv
    - A summary CSV:
        eeg_timeline_filter_summary.csv
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import pandas as pd


def filter_eeg_cohort_by_timeline(
    timeline_csv: str | Path,
    raw_dir: str | Path,
    out_dir: str | Path,
    file_pattern: str = "{ID_Session}.csv",
) -> pd.DataFrame:
    """
    Filter raw EEG CSVs for a cohort according to phase timelines.

    Parameters
    ----------
    timeline_csv : str or Path
        Path to timeline.csv with columns at least:
        ['ID_Session','phase_name','phase_label','phase_order',
         't_start_iso','t_end_iso', ...].
    raw_dir : str or Path
        Directory containing raw EEG CSVs, assumed to be named by ID_Session
        using `file_pattern`, e.g. 'P01_LT.csv' for ID_Session='P01_LT'.
    out_dir : str or Path
        Output directory. One filtered CSV per ID_Session will be written here.
    file_pattern : str, optional
        Pattern for raw filenames. Must contain '{ID_Session}' placeholder.
        Default: '{ID_Session}.csv'.

    Returns
    -------
    summary_df : pd.DataFrame
        Summary with columns:
        ['ID_Session','n_raw_samples','n_kept_samples',
         'n_phases_with_data','status'].
    """
    timeline_csv = Path(timeline_csv)
    raw_dir = Path(raw_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # --- Load and sanity check timeline ---
    if not timeline_csv.exists():
        raise FileNotFoundError(f"timeline_csv not found: {timeline_csv}")

    timeline_df = pd.read_csv(timeline_csv)

    required_cols = {
        "ID_Session",
        "phase_name",
        "phase_label",
        "phase_order",
        "t_start_iso",
        "t_end_iso",
    }
    missing = required_cols - set(timeline_df.columns)
    if missing:
        raise ValueError(
            f"timeline.csv is missing required columns: {sorted(missing)}"
        )

    # Parse datetimes as timezone-aware (UTC)
    timeline_df["t_start_dt"] = pd.to_datetime(timeline_df["t_start_iso"], utc=True)
    timeline_df["t_end_dt"] = pd.to_datetime(timeline_df["t_end_iso"], utc=True)

    summary_rows: list[dict] = []

    # Process each ID_Session separately
    for id_sess in sorted(timeline_df["ID_Session"].unique()):
        tl_sess = (
            timeline_df[timeline_df["ID_Session"] == id_sess]
            .copy()
            .sort_values("t_start_dt")
        )

        raw_path = raw_dir / file_pattern.format(ID_Session=id_sess)
        if not raw_path.exists():
            print(f"[WARN] Raw file not found for {id_sess}: {raw_path}", file=sys.stderr)
            summary_rows.append(
                {
                    "ID_Session": id_sess,
                    "n_raw_samples": 0,
                    "n_kept_samples": 0,
                    "n_phases_with_data": 0,
                    "status": "missing_raw",
                }
            )
            continue

        # --- Load EEG CSV for this session ---
        eeg_df = pd.read_csv(raw_path)
        n_raw = len(eeg_df)

        if "ts" not in eeg_df.columns:
            raise ValueError(
                f"Raw file {raw_path} has no 'ts' column "
                "(Unix timestamp in seconds expected)."
            )

        # Convert Unix seconds → datetime (UTC)
        eeg_df["ts_dt"] = pd.to_datetime(eeg_df["ts"], unit="s", utc=True)

        # Initialize phase columns
        eeg_df["phase_name"] = pd.NA
        eeg_df["phase_label"] = pd.NA
        eeg_df["phase_order"] = pd.NA

        # --- Assign phase based on [t_start, t_end) ---
        for _, ph in tl_sess.iterrows():
            start = ph["t_start_dt"]
            end = ph["t_end_dt"]

            # Half-open interval [start, end)
            mask = (eeg_df["ts_dt"] >= start) & (eeg_df["ts_dt"] < end)
            if mask.any():
                eeg_df.loc[mask, "phase_name"] = ph["phase_name"]
                eeg_df.loc[mask, "phase_label"] = ph["phase_label"]
                eeg_df.loc[mask, "phase_order"] = ph["phase_order"]

        # Keep only samples that fall into any defined phase
        filtered = eeg_df.dropna(subset=["phase_name"]).copy()
        n_kept = len(filtered)
        n_phases_with_data = filtered["phase_name"].nunique()

        # Write filtered CSV for this session
        out_path = out_dir / f"{id_sess}_eeg_timeline.csv"
        filtered.to_csv(out_path, index=False)

        summary_rows.append(
            {
                "ID_Session": id_sess,
                "n_raw_samples": n_raw,
                "n_kept_samples": n_kept,
                "n_phases_with_data": int(n_phases_with_data),
                "status": "ok",
            }
        )

        print(
            f"[OK] {id_sess}: raw={n_raw}, kept={n_kept}, "
            f"phases_with_data={n_phases_with_data} -> {out_path}"
        )

    summary_df = pd.DataFrame(summary_rows)
    return summary_df


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Filter raw Muse EEG CSVs according to experiment timeline "
            "(Level 0 dataset trimming)."
        )
    )
    parser.add_argument(
        "--timeline",
        "-t",
        required=True,
        help="Path to timeline.csv (with ID_Session, t_start_iso, t_end_iso, etc.).",
    )
    parser.add_argument(
        "--raw-dir",
        "-r",
        required=True,
        help="Directory containing raw EEG CSVs (e.g. P01_LT.csv, P01_HT.csv, ...).",
    )
    parser.add_argument(
        "--out-dir",
        "-o",
        required=True,
        help="Directory where trimmed CSVs and summary will be written.",
    )
    parser.add_argument(
        "--file-pattern",
        default="{ID_Session}.csv",
        help=(
            "Filename pattern for raw EEG CSVs, must contain '{ID_Session}'. "
            "Default: '{ID_Session}.csv'"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    summary_df = filter_eeg_cohort_by_timeline(
        timeline_csv=args.timeline,
        raw_dir=args.raw_dir,
        out_dir=args.out_dir,
        file_pattern=args.file_pattern,
    )

    # Save summary CSV next to outputs
    out_dir = Path(args.out_dir)
    summary_path = out_dir / "eeg_timeline_filter_summary.csv"
    summary_df.to_csv(summary_path, index=False)
    print(f"\n[INFO] Wrote summary to: {summary_path}")


if __name__ == "__main__":
    main()
