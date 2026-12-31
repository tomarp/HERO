#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build full 9-phase timeline per session from datetime_iso8601.csv

Input
=====
datetime_iso8601.csv
    Required columns:
      - ID_Session
      - Reading_Start, Reading_End
      - Writing_Start, Writing_End
      - Discussion_Start, Discussion_End
      - Call_Start, Call_End
    All timestamps should be ISO 8601 strings (e.g. 2024-07-18T10:05:00).

Output
======
timeline.csv
    Columns:
      - ID_Session
      - phase_name
      - phase_label
      - phase_order
      - t_start_iso
      - t_end_iso
      - duration_sec
"""

import argparse
from pathlib import Path

import pandas as pd
from datetime import timedelta


PHASE_ORDER = [
    "baseline",
    "activity_reading",
    "first_washout",
    "activity_writing",
    "second_washout",
    "activity_discussion",
    "third_washout",
    "activity_call",
    "fourth_washout",
]

PHASE_LABELS = {
    "baseline": "B",
    "activity_reading": "A_R",
    "first_washout": "W_1",
    "activity_writing": "A_W",
    "second_washout": "W_2",
    "activity_discussion": "A_D",
    "third_washout": "W_3",
    "activity_call": "A_C",
    "fourth_washout": "W_4",
}


def build_phase_rows(row: pd.Series) -> list[dict]:
    """Given one row of datetime_iso8601, return a list of per-phase dicts."""
    id_session = row["ID_Session"]

    # Parse anchor timestamps
    r_start = pd.to_datetime(row["Reading_Start"])
    r_end   = pd.to_datetime(row["Reading_End"])
    w_start = pd.to_datetime(row["Writing_Start"])
    w_end   = pd.to_datetime(row["Writing_End"])
    d_start = pd.to_datetime(row["Discussion_Start"])
    d_end   = pd.to_datetime(row["Discussion_End"])
    c_start = pd.to_datetime(row["Call_Start"])
    c_end   = pd.to_datetime(row["Call_End"])

    # Define 9 phase intervals according to HERO protocol
    phase_intervals = {
        "baseline":           (r_start - timedelta(minutes=5), r_start),
        "activity_reading":   (r_start, r_end),
        "first_washout":      (r_end, w_start),
        "activity_writing":   (w_start, w_end),
        "second_washout":     (w_end, d_start),
        "activity_discussion": (d_start, d_end),
        "third_washout":      (d_end, c_start),
        "activity_call":      (c_start, c_end),
        "fourth_washout":     (c_end, c_end + timedelta(minutes=3)),
    }

    rows = []
    for order, phase_name in enumerate(PHASE_ORDER, start=1):
        t_start, t_end = phase_intervals[phase_name]

        # defend against any weird overlaps
        if t_end < t_start:
            duration_sec = 0.0
        else:
            duration_sec = (t_end - t_start).total_seconds()

        rows.append(
            {
                "ID_Session":  id_session,
                "phase_name":  phase_name,
                "phase_label": PHASE_LABELS[phase_name],
                "phase_order": order,
                "t_start_iso": t_start.isoformat(),
                "t_end_iso":   t_end.isoformat(),
                "duration_sec": duration_sec,
            }
        )

    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the nine-phase timeline of every session.")
    ap.add_argument("--schedule", type=Path, required=True, help="datetime_iso8601.csv: start and end of the four activities per session")
    ap.add_argument("--out", type=Path, required=True, help="timeline.csv to write")
    args = ap.parse_args()
    infile, outfile = args.schedule, args.out
    df = pd.read_csv(infile)

    required_cols = [
        "ID_Session",
        "Reading_Start", "Reading_End",
        "Writing_Start", "Writing_End",
        "Discussion_Start", "Discussion_End",
        "Call_Start", "Call_End",
    ]
    missing = [c for c in required_cols if c not in df.columns]
    if missing:
        raise ValueError(f"Missing columns in {infile}: {missing}")

    all_rows: list[dict] = []
    for _, row in df.iterrows():
        all_rows.extend(build_phase_rows(row))

    out_df = pd.DataFrame(all_rows)
    out_df = out_df.sort_values(["ID_Session", "phase_order"]).reset_index(drop=True)
    out_df.to_csv(outfile, index=False)
    print(f"Wrote {len(out_df)} rows to {outfile}")


if __name__ == "__main__":
    main()
