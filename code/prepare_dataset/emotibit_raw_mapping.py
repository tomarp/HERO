#!/usr/bin/env python3
"""
emotibit-mapping.py

Purpose:
Read EmotiBit CSV logs (columns: 'ts' epoch seconds, 'data' nested JSON),
reconstruct per-modality time series, and map them onto EmotiBit's stock
sampling grids via time-based interpolation. Outputs are written into
participant-specific folders using the required naming scheme:

  <OUT_ROOT>/<ID>/<ID>_<HT|LT>_<eda|ppg|st|motion>.csv

Modalities & stock rates (fixed in code, per EmotiBit stock firmware):
- EDA ............... key: 'eda'                      -> 15.0 Hz
- PPG ............... keys: 'pgi','pgr','pgg'         -> 25.0 Hz
- Skin Temp (ST) .... key: 'thr' (exported as 'st')   ->  7.5 Hz
- Motion ............ keys: 'acx','acy','acz'         -> 25.0 Hz

---------------
Notes / Caveats:
- Each row’s JSON arrays are aggregated by MEAN to a single value per sensor
  at that timestamp (change aggregate_values() to adjust).
- Resulting stock-rate series are INTERPOLATIONS/UPSAMPLES onto uniform grids.
  They align streams but do not recreate high-frequency information that is
  absent in the exported logs.
- Output timestamps are ISO 8601 with UTC designator 'Z' in a column named 'datetime'.

---------------
Usage:
python3 emotibit_raw_mapping.py ../../../data/raw/emotibit ../../../data/processed/emotibit_mapped  \
  --interp linear --chunksize 10000 -v

--interp {linear, ffill, nearest} → interpolation policy (default: linear)
--chunksize → streaming read size
--verbose

"""

import argparse
import json
import math
import os
import re
from typing import Dict, Iterable, List, Tuple

import numpy as np
import pandas as pd


# -------------------- Modalities & stock rates (and outfile tags) --------------------

MODALITIES = {
    # tag -> dict with keys, stock_hz, rename map for columns
    "eda": {
        "keys": ["eda"],
        "stock_hz": 15.0,
        "rename": {"eda": "eda"},   # keep column name 'eda'
    },
    "ppg": {
        "keys": ["pgi", "pgr", "pgg"],
        "stock_hz": 25.0,
        "rename": {},               # keep pgi/pgr/pgg as-is
    },
    "st": {
        "keys": ["thr"],
        "stock_hz": 7.5,
        "rename": {"thr": "st"},    # rename to 'st' in output
    },
    "motion": {
        "keys": ["acx", "acy", "acz"],
        "stock_hz": 25.0,
        "rename": {},               # keep acx/acy/acz as-is
    },
}


# -------------------- Helpers --------------------

def guess_participant_and_session(filename: str) -> Tuple[str, str]:
    """
    Infer participant ID and session from a filename like 'P01_HT.csv'.
    Returns (participant, session). If not found, returns ('UNK','UNK').
    """
    base = os.path.basename(filename)
    m = re.match(r"^([A-Za-z0-9]+)_(HT|LT)\.csv$", base, flags=re.IGNORECASE)
    if m:
        pid, sess = m.group(1), m.group(2).upper()
        return pid, sess
    m2 = re.match(r"^([A-Za-z0-9]+)_.*\.csv$", base)  # fallback: prefix before underscore
    pid = m2.group(1) if m2 else "UNK"
    return pid, "UNK"


def iter_rows(path: str, chunksize: int = 10000) -> Iterable[pd.DataFrame]:
    """Yield DataFrame chunks with at least 'ts' and 'data' columns."""
    for chunk in pd.read_csv(
        path,
        usecols=["ts", "data"],
        dtype={"ts": "float64", "data": "string"},
        chunksize=chunksize,
        low_memory=True,
    ):
        yield chunk


def aggregate_values(val) -> float:
    """
    Convert a JSON array (or scalar) into a single numeric value for that sensor at this timestamp.
    Default: mean of numeric array; if scalar, return as float; if empty/malformed, return NaN.
    """
    try:
        if isinstance(val, list) and len(val) > 0:
            nums = []
            for x in val:
                if isinstance(x, (int, float)):
                    nums.append(float(x))
                else:
                    try:
                        nums.append(float(str(x)))
                    except Exception:
                        pass
            return float(np.mean(nums)) if len(nums) > 0 else math.nan
        elif isinstance(val, (int, float)):
            return float(val)
        else:
            return math.nan
    except Exception:
        return math.nan


def collect_series_from_csv(csv_path: str,
                            modalities: Dict[str, Dict],
                            chunksize: int,
                            verbose: bool=False) -> Dict[str, pd.DataFrame]:
    """
    For a given CSV, return dict: tag -> DataFrame with columns:
      'datetime' (UTC, datetime64[ns, UTC]), plus value columns for that modality's keys (aggregated by mean).
    """
    buffers: Dict[str, List[Tuple[pd.Timestamp, Dict[str, float]]]] = {tag: [] for tag in modalities.keys()}

    for chunk in iter_rows(csv_path, chunksize=chunksize):
        # ensure ascending by timestamp
        chunk = chunk.sort_values("ts", kind="mergesort")
        for ts, data_str in zip(chunk["ts"].values, chunk["data"].values):
            if not isinstance(ts, (float, int)):
                continue
            if not isinstance(data_str, str) or not data_str:
                continue
            try:
                d = json.loads(data_str)
            except Exception:
                continue

            # UTC timestamp
            tstamp = pd.to_datetime(float(ts), unit='s', utc=True)

            for tag, spec in modalities.items():
                row_vals = {}
                found = False
                for k in spec["keys"]:
                    if k in d:
                        v = aggregate_values(d[k])
                        row_vals[k] = v
                        found = True
                if found:
                    buffers[tag].append((tstamp, row_vals))

    result: Dict[str, pd.DataFrame] = {}
    for tag, rows in buffers.items():
        if len(rows) == 0:
            continue
        dt_list = [r[0] for r in rows]
        df = pd.DataFrame([r[1] for r in rows])
        df.insert(0, "datetime", dt_list)
        # Deduplicate timestamps by grouping and averaging (if any duplicates across chunks)
        df = df.groupby("datetime", as_index=False).mean(numeric_only=True).sort_values("datetime")

        # Optional column renaming (e.g., 'thr' -> 'st')
        rename_map = modalities[tag].get("rename", {})
        if rename_map:
            df = df.rename(columns=rename_map)

        result[tag] = df
        if verbose:
            print(f"[{os.path.basename(csv_path)}] Collected {tag}: {df.shape[0]} rows, cols={list(df.columns)}")
    return result


def build_uniform_index(t_min: pd.Timestamp, t_max: pd.Timestamp, hz: float) -> pd.DatetimeIndex:
    """Create a uniform time grid from t_min to t_max inclusive at frequency 1/hz seconds (timezone-aware UTC)."""
    if not (isinstance(t_min, pd.Timestamp) and isinstance(t_max, pd.Timestamp)):
        raise ValueError("t_min and t_max must be pandas Timestamps")
    if t_max <= t_min:
        return pd.DatetimeIndex([t_min])
    step = pd.to_timedelta(1.0 / hz, unit="s")
    end = t_max + step / 10  # include endpoint
    return pd.date_range(start=t_min, end=end, freq=step, tz="UTC")



def map_to_stock_grid(df: pd.DataFrame, hz: float, interp: str = "linear") -> pd.DataFrame:
    if df.empty:
        return df
    df = df.sort_values("datetime").drop_duplicates(subset="datetime")
    t_min, t_max = df["datetime"].iloc[0], df["datetime"].iloc[-1]
    step = pd.to_timedelta(1.0 / hz, unit="s")
    grid = pd.date_range(t_min, t_max, freq=step, inclusive="both", tz="UTC")

    base = df.set_index("datetime").sort_index()

    # Key change: union original timestamps with the grid before interpolating
    union_idx = base.index.union(grid)
    out = base.reindex(union_idx)

    if interp == "linear":
        out = out.interpolate(method="time", limit_direction="both")
    elif interp == "ffill":
        out = out.ffill().bfill()
    elif interp == "nearest":
        out = out.interpolate(method="nearest", limit_direction="both")
    else:
        out = out.interpolate(method="time", limit_direction="both")

    # Now sample exactly on the grid
    out = out.loc[grid]
    return out.reset_index().rename(columns={"index": "datetime"})


def to_iso8601_z(dt_series: pd.Series) -> pd.Series:
    """
    Ensure a datetime64 series is UTC and return ISO 8601 strings with 'T' and 'Z'.
    Example: 2025-09-23T14:05:12.345678Z
    """
    if not pd.api.types.is_datetime64_any_dtype(dt_series):
        dt_series = pd.to_datetime(dt_series, utc=True, errors="coerce")
    else:
        # localize/convert to UTC
        try:
            tz = dt_series.dt.tz
        except Exception:
            tz = None
        if tz is None:
            dt_series = dt_series.dt.tz_localize("UTC")
        else:
            dt_series = dt_series.dt.tz_convert("UTC")
    # Format to ISO 8601 with microseconds and 'Z'
    s = dt_series.dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    # Drop trailing fractional zeros (e.g., ".000000Z" -> "Z")
    s = s.str.replace(r"(\.0+Z)$", "Z", regex=True)
    return s


def ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)


def process_file(csv_path: str,
                 out_root: str,
                 modalities: Dict[str, Dict],
                 interp: str = "linear",
                 chunksize: int = 10000,
                 verbose: bool = False) -> List[str]:
    """
    Process a single CSV: collect per-modality series, resample to stock grid,
    and write outputs under <out_root>/<participant>/<participant>_<session>_<tag>.csv.
    """
    participant, session = guess_participant_and_session(csv_path)
    part_dir = os.path.join(out_root, participant)
    ensure_dir(part_dir)

    collected = collect_series_from_csv(csv_path, modalities, chunksize=chunksize, verbose=verbose)
    written = []

    for tag, spec in modalities.items():
        if tag not in collected:
            if verbose:
                print(f"[{os.path.basename(csv_path)}] Skipping {tag}: no data found.")
            continue

        df_mod = collected[tag]
        hz = float(spec["stock_hz"])
        mapped = map_to_stock_grid(df_mod, hz=hz, interp=interp)

        # Ensure ISO 8601 UTC format and column name 'datetime'
        mapped["datetime"] = to_iso8601_z(mapped["datetime"])

        # Filename: ID_LT/HT_tag.csv (no Hz suffixes)
        if session == "UNK":
            fname = f"{participant}_{tag}.csv"
        else:
            fname = f"{participant}_{session}_{tag}.csv"
        out_path = os.path.join(part_dir, fname)

        mapped.to_csv(out_path, index=False)
        written.append(out_path)
        if verbose:
            print(f"  Wrote: {out_path}  ({mapped.shape[0]} samples @ {hz} Hz)")

    return written


def main():
    ap = argparse.ArgumentParser(description="Map EmotiBit exported logs onto nominal stock-rate grids per modality.")
    ap.add_argument("input_dir", help="Directory containing EmotiBit CSV files (e.g., P01_HT.csv, P01_LT.csv, ...).")
    ap.add_argument("output_root", help="Root directory where participant folders will be created.")
    ap.add_argument("--interp", default="linear", choices=["linear","ffill","nearest"],
                    help="Interpolation method for mapping to stock grids (default: linear).")
    ap.add_argument("--chunksize", type=int, default=10000, help="CSV read chunk size (rows per chunk).")
    ap.add_argument("-v", "--verbose", action="store_true", help="Verbose logging.")
    args = ap.parse_args()

    if not os.path.isdir(args.input_dir):
        raise SystemExit(f"Input directory not found: {args.input_dir}")
    ensure_dir(args.output_root)

    files = sorted([os.path.join(args.input_dir, f) for f in os.listdir(args.input_dir) if f.lower().endswith(".csv")])
    if len(files) == 0:
        raise SystemExit(f"No CSV files found in: {args.input_dir}")

    all_written = []
    for path in files:
        if args.verbose:
            print(f"Processing {os.path.basename(path)} ...")
        written = process_file(path, args.output_root, MODALITIES,
                               interp=args.interp, chunksize=args.chunksize, verbose=args.verbose)
        all_written.extend(written)

    if args.verbose:
        print(f"\nDone. Wrote {len(all_written)} files.")
        for p in all_written[:12]:
            print("  ", p)


if __name__ == "__main__":
    main()
