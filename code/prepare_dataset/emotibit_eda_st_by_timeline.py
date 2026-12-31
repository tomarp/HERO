#!/usr/bin/env python
"""
Filter EmotiBit EDA and ST CSVs according to experiment timelines (Level 0).

For each ID_Session present in timeline.csv:

- Find corresponding *_eda.csv and *_st.csv under a nested raw_root
  (e.g. emotibit_raw/P01/P01_HT_eda.csv, emotibit_raw/P01/P01_HT_st.csv)
- Parse 'datetime' column (ISO8601, UTC)
- For each phase [t_start_iso, t_end_iso), attach:
    phase_name, phase_label, phase_order
- Drop samples outside all phases
- Ensure an 'ID_Session' column is present (aligned in position)
- Save filtered EDA files under out_root/eda/...
- Save filtered ST  files under out_root/st/...

Also writes:
- out_root/eda/eda_timeline_filter_summary.csv
- out_root/st/st_timeline_filter_summary.csv

Summary schema (per modality) matches EEG-level summary:
ID_Session, n_raw_samples, n_kept_samples, n_phases_with_data, status
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Optional

import pandas as pd


def _infer_id_session_from_stem(stem: str) -> Optional[str]:
    """
    Infer ID_Session from file stem like 'P01_LT_eda' -> 'P01_LT'.

    Assumes last underscore-separated token is the modality ('eda' or 'st').
    Returns None if the pattern does not match (no underscore).
    """
    parts = stem.split("_")
    if len(parts) < 2:
        return None
    return "_".join(parts[:-1])


def filter_eda_st_by_timeline(
    timeline_csv: str | Path,
    raw_root: str | Path,
    out_root: str | Path,
    eda_suffix: str = "_eda.csv",
    st_suffix: str = "_st.csv",
) -> pd.DataFrame:
    """
    Filter EDA and ST CSVs for a cohort according to phase timelines.

    Parameters
    ----------
    timeline_csv : str or Path
        Path to timeline.csv with columns at least:
        ['ID_Session','phase_name','phase_label','phase_order',
         't_start_iso','t_end_iso', ...].
    raw_root : str or Path
        Root directory containing nested EmotiBit CSVs, e.g.:
            raw_root/emotibit_raw/P01/P01_HT_eda.csv
            raw_root/emotibit_raw/P01/P01_HT_st.csv
    out_root : str or Path
        Root directory where trimmed EDA/ST CSVs and summaries will be written.
        EDA outputs go under out_root/eda/, ST outputs under out_root/st/.
    eda_suffix : str, optional
        Filename suffix indicating EDA files. Default: '_eda.csv'.
    st_suffix : str, optional
        Filename suffix indicating ST files. Default: '_st.csv'.

    Returns
    -------
    summary_df : pd.DataFrame
        One row per (ID_Session, modality) with columns:
        ['ID_Session','modality','n_raw_samples',
         'n_kept_samples','n_phases_with_data','status'].
        status can be: 'ok', 'missing_raw', or 'missing_timeline'.
    """
    timeline_csv = Path(timeline_csv)
    raw_root = Path(raw_root)
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    if not timeline_csv.exists():
        raise FileNotFoundError(f"timeline_csv not found: {timeline_csv}")

    # --- Load and prepare timeline ---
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

    # Group timeline by ID_Session for fast access
    tl_by_id: dict[str, pd.DataFrame] = {
        id_sess: grp.sort_values("t_start_dt").reset_index(drop=True)
        for id_sess, grp in timeline_df.groupby("ID_Session")
    }

    # --- Index available files by (ID_Session, modality) ---
    files_index: dict[str, dict[str, list[Path]]] = {
        "eda": {},
        "st": {},
    }

    for csv_path in raw_root.rglob("*.csv"):
        name = csv_path.name

        if name.endswith(eda_suffix):
            modality = "eda"
        elif name.endswith(st_suffix):
            modality = "st"
        else:
            continue  # ignore other CSVs

        stem = csv_path.stem  # e.g. 'P01_LT_eda'
        id_sess = _infer_id_session_from_stem(stem)
        if id_sess is None:
            # File that does not follow ID_Session_modality pattern → warn & skip
            print(
                f"[WARN] Could not infer ID_Session from stem '{stem}', "
                f"skipping {csv_path}",
                file=sys.stderr,
            )
            continue

        # We only care about ID_Session present in timeline
        if id_sess not in tl_by_id:
            print(
                f"[WARN] ID_Session={id_sess} not present in timeline.csv, "
                f"skipping {csv_path}",
                file=sys.stderr,
            )
            continue

        files_index[modality].setdefault(id_sess, []).append(csv_path)

    summary_rows: list[dict] = []

    # --- For each ID_Session in timeline, process both modalities ---
    for id_sess in sorted(tl_by_id.keys()):
        tl_sess = tl_by_id[id_sess]

        for modality in ["eda", "st"]:
            paths = files_index[modality].get(id_sess, [])

            if not paths:
                # No file found for this ID_Session + modality → missing_raw
                summary_rows.append(
                    {
                        "ID_Session": id_sess,
                        "modality": modality,
                        "n_raw_samples": 0,
                        "n_kept_samples": 0,
                        "n_phases_with_data": 0,
                        "status": "missing_raw",
                    }
                )
                print(
                    f"[WARN] No {modality.upper()} file found for ID_Session={id_sess} "
                    f"(status=missing_raw)",
                    file=sys.stderr,
                )
                continue

            if len(paths) > 1:
                print(
                    f"[WARN] Multiple {modality.upper()} files found for ID_Session={id_sess}: "
                    f"{', '.join(str(p) for p in paths)}. "
                    f"All will be processed; summary will aggregate counts.",
                    file=sys.stderr,
                )

            total_raw = 0
            total_kept = 0
            phases_union: set[str] = set()

            for csv_path in paths:
                # --- Load EDA/ST file ---
                df = pd.read_csv(csv_path)
                n_raw = len(df)
                total_raw += n_raw

                if "datetime" not in df.columns:
                    raise ValueError(
                        f"File {csv_path} has no 'datetime' column (ISO8601 expected)."
                    )

                # Parse datetime as timezone-aware UTC (temporary; not kept as extra column)
                dt = pd.to_datetime(df["datetime"], utc=True)

                # Ensure ID_Session column exists in a consistent position:
                # place it immediately after 'datetime', analogous to EEG having ts + ID.
                if "ID_Session" in df.columns:
                    df["ID_Session"] = id_sess
                else:
                    idx = df.columns.get_loc("datetime") + 1
                    df.insert(idx, "ID_Session", id_sess)

                # Initialize phase columns
                df["phase_name"] = pd.NA
                df["phase_label"] = pd.NA
                df["phase_order"] = pd.NA

                # --- Assign phases based on [t_start, t_end) ---
                for _, ph in tl_sess.iterrows():
                    start = ph["t_start_dt"]
                    end = ph["t_end_dt"]
                    mask = (dt >= start) & (dt < end)
                    if mask.any():
                        df.loc[mask, "phase_name"] = ph["phase_name"]
                        df.loc[mask, "phase_label"] = ph["phase_label"]
                        df.loc[mask, "phase_order"] = ph["phase_order"]

                # Keep only samples with a defined phase
                filtered = df.dropna(subset=["phase_name"]).copy()
                n_kept = len(filtered)
                total_kept += n_kept
                phases_union.update(filtered["phase_name"].unique().tolist())

                # Decide base output dir by modality
                base_out = out_root / modality  # out_root/eda or out_root/st
                # Preserve nested structure under raw_root
                rel_path = csv_path.relative_to(raw_root)
                out_path = base_out / rel_path
                out_path.parent.mkdir(parents=True, exist_ok=True)

                filtered.to_csv(out_path, index=False)

                print(
                    f"[OK] {id_sess} ({modality}): raw={n_raw}, kept={n_kept}, "
                    f"phases_with_data={filtered['phase_name'].nunique()} -> {out_path}"
                )

            summary_rows.append(
                {
                    "ID_Session": id_sess,
                    "modality": modality,
                    "n_raw_samples": int(total_raw),
                    "n_kept_samples": int(total_kept),
                    "n_phases_with_data": int(len(phases_union)),
                    "status": "ok" if total_raw > 0 else "missing_raw",
                }
            )

    summary_df = pd.DataFrame(summary_rows)
    return summary_df


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Filter EmotiBit EDA and ST CSVs according to experiment timeline "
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
        "--raw-root",
        "-r",
        required=True,
        help=(
            "Root directory containing nested EDA/ST CSVs, e.g. "
            "emotibit_raw/P01/P01_HT_eda.csv."
        ),
    )
    parser.add_argument(
        "--out-root",
        "-o",
        required=True,
        help=(
            "Root directory where trimmed EDA/ST CSVs and summaries will be written. "
            "EDA files go under out_root/eda/, ST files under out_root/st/."
        ),
    )
    parser.add_argument(
        "--eda-suffix",
        default="_eda.csv",
        help="Filename suffix for EDA files (default: '_eda.csv').",
    )
    parser.add_argument(
        "--st-suffix",
        default="_st.csv",
        help="Filename suffix for ST files (default: '_st.csv').",
    )

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    summary_df = filter_eda_st_by_timeline(
        timeline_csv=args.timeline,
        raw_root=args.raw_root,
        out_root=args.out_root,
        eda_suffix=args.eda_suffix,
        st_suffix=args.st_suffix,
    )

    out_root = Path(args.out_root)

    # Modality-specific summaries, with same schema as EEG summary
    eda_dir = out_root / "eda"
    st_dir = out_root / "st"
    eda_dir.mkdir(parents=True, exist_ok=True)
    st_dir.mkdir(parents=True, exist_ok=True)

    if not summary_df.empty:
        eda_summary = summary_df[summary_df["modality"] == "eda"].copy()
        st_summary = summary_df[summary_df["modality"] == "st"].copy()

        # Keep the same columns as EEG summary (drop 'modality')
        cols = ["ID_Session", "n_raw_samples", "n_kept_samples", "n_phases_with_data", "status"]

        if not eda_summary.empty:
            eda_summary_path = eda_dir / "eda_timeline_filter_summary.csv"
            eda_summary[cols].to_csv(eda_summary_path, index=False)
            print(f"[INFO] Wrote EDA summary to: {eda_summary_path}")

        if not st_summary.empty:
            st_summary_path = st_dir / "st_timeline_filter_summary.csv"
            st_summary[cols].to_csv(st_summary_path, index=False)
            print(f"[INFO] Wrote ST summary to: {st_summary_path}")


if __name__ == "__main__":
    main()
