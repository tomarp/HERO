#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
video_manifest.py

What it does
------------
1) Scans a directory for video files.
2) Extracts container/video/audio metadata via ffprobe (fast; no full decode).
3) Optional: 1-frame decode check via OpenCV (--readable-check).
4) Writes:
   - <stem>_raw.(csv|parquet)        : INTERNAL (includes mtime_* for resume)
   - <stem>_clean.(csv|parquet)      : PUBLISHABLE (mtime_* removed)
   - <stem>_public.(csv|parquet)     : Same as clean (alias for clarity)
   - data_dictionary.csv             : for the PUBLIC/CLEAN manifest
   - processing_parameters.json      : reproducibility info
   - manifest_summary.json           : quick totals

Next-step quality fixes (based on your real outputs)
----------------------------------------------------
1) PUBLISHABLE BY DEFAULT
   - *_clean.* and *_public.* DO NOT include filesystem timestamps (mtime_*).
   - *_raw.* keeps mtime_* ONLY to support --resume.

2) PARTICIPANT ID FORMAT
   - participant_id is emitted as "P01", "P02", ... (zero-padded).
   - Previously it was emitted as an integer (1, 2, 3) which is annoying for merging.

3) CONTAINER FORMAT
   - container_format is normalized from file extension (e.g., ".mp4" -> "mp4"),
     because ffprobe's format_name may be a compatibility list ("mov,mp4,m4a,...").
   - ffprobe's raw format_name is preserved as container_format_raw.

Outputs
-------
- <stem>_raw.(csv|parquet)    : internal (has mtime_utc/mtime_ns)
- <stem>_clean.(csv|parquet)  : publishable (no mtime_*)
- <stem>_public.(csv|parquet) : publishable alias (same as clean)
- data_dictionary.csv         : for the publishable manifest
- processing_parameters.json
- manifest_summary.json

Usage
-----
python vid_manifest.py \
  --indir ../data/raw/vid/trim \
  --outdir ../data/processed/vid/metadata \
  --stem manifest_videos \
  --resume \
  --readable-check

"""


from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from tqdm import tqdm

SCRIPT_VERSION = "simple-1.2"

try:
    import cv2  # type: ignore
except Exception:
    cv2 = None  # type: ignore


def require_cmd(cmd: str) -> None:
    if shutil.which(cmd) is None:
        raise RuntimeError(f"Required command not found on PATH: {cmd}")


def require_pyarrow() -> None:
    try:
        import pyarrow  # noqa: F401
    except Exception as e:
        raise RuntimeError("Parquet output requires pyarrow. Install: pip install -U pyarrow") from e


def utc_iso(ts: float) -> str:
    return dt.datetime.utcfromtimestamp(ts).isoformat(timespec="seconds") + "Z"


def parse_ratio(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    try:
        if "/" in s:
            a, b = s.split("/", 1)
            a = float(a)
            b = float(b)
            return None if b == 0 else a / b
        return float(s)
    except Exception:
        return None


def is_missing(x: Any) -> bool:
    if x is None:
        return True
    if isinstance(x, float) and pd.isna(x):
        return True
    if isinstance(x, str) and x.strip() == "":
        return True
    return False


def ffprobe_json(video_path: Path, timeout_s: int = 30) -> Optional[Dict[str, Any]]:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=timeout_s)
        return json.loads(out.decode("utf-8", errors="replace"))
    except Exception:
        return None


def parse_ffprobe(ffj: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not ffj:
        return {}

    fmt = ffj.get("format", {}) or {}
    streams = ffj.get("streams", []) or []

    v0 = next((s for s in streams if s.get("codec_type") == "video"), {}) or {}
    a0 = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration_raw = fmt.get("duration") or v0.get("duration")
    duration_s = float(duration_raw) if duration_raw is not None else None

    fps = parse_ratio(v0.get("avg_frame_rate")) or parse_ratio(v0.get("r_frame_rate"))

    nb_frames = v0.get("nb_frames")
    frame_count = None
    if nb_frames is not None and str(nb_frames).isdigit():
        frame_count = int(nb_frames)
    elif duration_s is not None and fps is not None:
        frame_count = int(round(duration_s * fps))

    bit_rate = fmt.get("bit_rate")
    bit_rate = int(bit_rate) if bit_rate and str(bit_rate).isdigit() else None

    w = v0.get("width")
    h = v0.get("height")

    return {
        "container_format_raw": fmt.get("format_name"),
        "duration_s": duration_s,
        "bit_rate": bit_rate,
        "video_codec": v0.get("codec_name"),
        "pix_fmt": v0.get("pix_fmt"),
        "width": int(w) if w is not None else None,
        "height": int(h) if h is not None else None,
        "fps": float(fps) if fps is not None else None,
        "frame_count": frame_count,
        "has_audio": bool(a0 is not None),
        "audio_codec": a0.get("codec_name") if a0 else None,
        "audio_sample_rate": int(a0.get("sample_rate")) if a0 and str(a0.get("sample_rate", "")).isdigit() else None,
    }


def readable_first_frame(video_path: Path) -> bool:
    if cv2 is None:
        raise RuntimeError("opencv-python not installed. Install: pip install -U opencv-python")
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return False
    ok, frame = cap.read()
    cap.release()
    return bool(ok and frame is not None)


def file_key(indir: Path, p: Path) -> Tuple[str, int, int]:
    st = p.stat()
    return str(p.relative_to(indir)), int(st.st_size), int(st.st_mtime_ns)


def load_existing_raw(raw_csv: Path, raw_parquet: Path) -> pd.DataFrame:
    if raw_parquet.exists():
        return pd.read_parquet(raw_parquet)
    if raw_csv.exists():
        return pd.read_csv(raw_csv, keep_default_na=False)
    return pd.DataFrame()


DEFAULT_ID_REGEX = r"(P(?P<pid>\d{1,3}))(?:[_-]?(?P<session>LT|HT))"


def format_pid(pid_digits: str) -> str:
    """Convert '1'/'01'/'001' -> 'P01'/'P01'/'P001' (preserve at least 2 digits, or original width if larger)."""
    pid_digits = str(pid_digits)
    if not pid_digits.isdigit():
        return ""
    width = max(2, len(pid_digits))
    return f"P{int(pid_digits):0{width}d}"


def clean_manifest(df_raw: pd.DataFrame, id_regex: str) -> pd.DataFrame:
    out = df_raw.copy()

    out["qc_flags"] = out.get("qc_flags", "").fillna("").astype(str)
    out["qc_status"] = out["qc_flags"].str.strip().apply(lambda s: "ok" if s == "" else "flagged")

    out["size_gb"] = pd.to_numeric(out.get("bytes", 0), errors="coerce").fillna(0) / 1e9
    out["duration_min"] = pd.to_numeric(out.get("duration_s", 0), errors="coerce").fillna(0) / 60.0

    rx = re.compile(id_regex, re.IGNORECASE)
    pids, sess = [], []
    for f in out["file"].astype(str):
        m = rx.search(f)
        if m and m.groupdict().get("pid"):
            pids.append(format_pid(m.group("pid")))
        else:
            pids.append("")
        sess.append(m.group("session").upper() if m and m.groupdict().get("session") else "")
    out["participant_id"] = pids
    out["session"] = sess

    # publishable: remove timestamps
    out = out.drop(columns=["mtime_utc", "mtime_ns"], errors="ignore")

    preferred = [
        "file", "relative_path", "participant_id", "session",
        "container_format", "container_format_raw",
        "bytes", "size_gb",
        "duration_s", "duration_min",
        "fps", "width", "height", "frame_count",
        "video_codec", "pix_fmt",
        "has_audio", "audio_codec", "audio_sample_rate",
        "readable", "qc_status", "qc_flags",
        "bit_rate",
    ]
    cols = [c for c in preferred if c in out.columns] + [c for c in out.columns if c not in preferred]
    out = out[cols]

    if "relative_path" in out.columns:
        out = out.sort_values(["relative_path"])
    return out


def write_data_dictionary(df_clean: pd.DataFrame, out_csv: Path) -> None:
    defs: Dict[str, Dict[str, str]] = {
        "file": {"unit": "", "description": "Base filename."},
        "relative_path": {"unit": "", "description": "Path relative to --indir."},
        "participant_id": {"unit": "", "description": "Parsed from filename as Pxx (best-effort)."},
        "session": {"unit": "", "description": "Parsed session (LT/HT; best-effort)."},
        "container_format": {"unit": "", "description": "Normalized container from file extension (e.g., mp4)."},
        "container_format_raw": {"unit": "", "description": "ffprobe format_name (may list multiple compatible formats)."},
        "bytes": {"unit": "bytes", "description": "File size."},
        "size_gb": {"unit": "GB", "description": "bytes / 1e9."},
        "duration_s": {"unit": "s", "description": "Duration from container metadata (ffprobe)."},
        "duration_min": {"unit": "min", "description": "duration_s / 60."},
        "fps": {"unit": "Hz", "description": "Frames per second (ffprobe; may be missing)."},
        "width": {"unit": "px", "description": "Width in pixels (ffprobe)."},
        "height": {"unit": "px", "description": "Height in pixels (ffprobe)."},
        "frame_count": {"unit": "frames", "description": "Reported or estimated frame count."},
        "video_codec": {"unit": "", "description": "Video codec (ffprobe)."},
        "pix_fmt": {"unit": "", "description": "Pixel format (ffprobe)."},
        "has_audio": {"unit": "", "description": "Audio stream present (ffprobe)."},
        "audio_codec": {"unit": "", "description": "Audio codec (ffprobe), if present."},
        "audio_sample_rate": {"unit": "Hz", "description": "Audio sample rate (ffprobe), if present."},
        "readable": {"unit": "", "description": "OpenCV 1-frame decode check (only if --readable-check)."},
        "qc_status": {"unit": "", "description": "ok if qc_flags empty else flagged."},
        "qc_flags": {"unit": "", "description": "Semicolon-separated QC flags."},
        "bit_rate": {"unit": "bit/s", "description": "Container bit rate (ffprobe), if present."},
    }

    rows = []
    for col in df_clean.columns:
        meta = defs.get(col, {"unit": "", "description": "See processing_parameters.json"})
        example = ""
        try:
            for v in df_clean[col].tolist():
                if not is_missing(v):
                    example = str(v)
                    break
        except Exception:
            pass
        rows.append({"column": col, "dtype": str(df_clean[col].dtype), "unit": meta["unit"], "description": meta["description"], "example": example})
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(out_csv, index=False)


def summarize(df_clean: pd.DataFrame) -> Dict[str, Any]:
    bytes_ = pd.to_numeric(df_clean.get("bytes", 0), errors="coerce").fillna(0)
    dur_s = pd.to_numeric(df_clean.get("duration_s", 0), errors="coerce").fillna(0)
    n_flagged = int((df_clean.get("qc_status", "") == "flagged").sum()) if "qc_status" in df_clean.columns else 0
    return {
        "n_rows": int(len(df_clean)),
        "total_bytes": float(bytes_.sum()),
        "total_gb": float(bytes_.sum() / 1e9),
        "total_duration_s": float(dur_s.sum()),
        "total_duration_h": float(dur_s.sum() / 3600.0),
        "n_flagged": n_flagged,
    }


def write_processing_parameters(out_json: Path, args: argparse.Namespace, summary: Dict[str, Any]) -> None:
    payload = {
        "script_version": SCRIPT_VERSION,
        "run_utc": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "command": "vid_manifest.py",  # no local paths in a published file
        "python": sys.version.split()[0],
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "inputs": {
            "indir": Path(args.indir).name,
            "outdir": Path(args.outdir).name,
            "patterns": args.patterns,
            "workers": args.workers,
            "resume": bool(args.resume),
            "readable_check": bool(args.readable_check),
            "id_regex": args.id_regex,
        },
        "qc_flags_definition": {
            "unreadable": "OpenCV could not decode first frame (only if --readable-check).",
            "duration_missing_or_zero": "ffprobe duration missing or 0.",
            "fps_missing_or_zero": "ffprobe fps missing or 0.",
        },
        "privacy_note": "Publishable outputs (clean/public) exclude filesystem modification timestamps (mtime_*).",
        "summary": summary,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def process_one(indir: Path, p: Path, do_readable: bool) -> Dict[str, Any]:
    st = p.stat()
    file_ext = p.suffix.lower().lstrip(".")

    row: Dict[str, Any] = {
        "file": p.name,
        "relative_path": str(p.relative_to(indir)),
        "bytes": int(st.st_size),
        # internal only (kept in RAW for resume)
        "mtime_utc": utc_iso(st.st_mtime),
        "mtime_ns": int(st.st_mtime_ns),
        # normalized container
        "container_format": file_ext,
    }

    row.update(parse_ffprobe(ffprobe_json(p)))

    row["readable"] = readable_first_frame(p) if do_readable else ""

    flags = []
    if do_readable and row["readable"] is False:
        flags.append("unreadable")
    if row.get("duration_s") in (None, 0.0):
        flags.append("duration_missing_or_zero")
    if row.get("fps") in (None, 0.0):
        flags.append("fps_missing_or_zero")
    row["qc_flags"] = ";".join(flags)

    return row


def main() -> None:
    ap = argparse.ArgumentParser(description="Create RAW+CLEAN/PUBLIC video manifests (CSV+Parquet) + Zenodo helper files.")
    ap.add_argument("--indir", type=Path, required=True)
    ap.add_argument("--outdir", type=Path, default=Path("metadata"))
    ap.add_argument("--stem", type=str, default="manifest_videos")
    ap.add_argument("--patterns", nargs="+", default=["*.mp4", "*.mkv", "*.mov", "*.avi"])
    ap.add_argument("--workers", type=int, default=min(16, os.cpu_count() or 4))
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--readable-check", action="store_true")
    ap.add_argument("--id-regex", type=str, default=DEFAULT_ID_REGEX)
    args = ap.parse_args()

    require_cmd("ffprobe")
    require_pyarrow()

    indir = args.indir.resolve()
    outdir = args.outdir.resolve()
    outdir.mkdir(parents=True, exist_ok=True)

    raw_csv = outdir / f"{args.stem}_raw.csv"
    raw_parquet = outdir / f"{args.stem}_raw.parquet"
    clean_csv = outdir / f"{args.stem}_clean.csv"
    clean_parquet = outdir / f"{args.stem}_clean.parquet"
    public_csv = outdir / f"{args.stem}_public.csv"
    public_parquet = outdir / f"{args.stem}_public.parquet"

    files: List[Path] = []
    for pat in args.patterns:
        files.extend(indir.rglob(pat))
    files = sorted(set(files))

    existing = load_existing_raw(raw_csv, raw_parquet) if args.resume else pd.DataFrame()
    existing_map: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
    if not existing.empty:
        for _, r in existing.iterrows():
            try:
                key = (str(r["relative_path"]), int(r["bytes"]), int(r.get("mtime_ns", 0)))
                existing_map[key] = r.to_dict()
            except Exception:
                continue

    rows: List[Dict[str, Any]] = []
    to_process: List[Path] = []

    for p in files:
        key = file_key(indir, p)
        if args.resume and key in existing_map:
            row = existing_map[key]
            if args.readable_check and is_missing(row.get("readable")):
                to_process.append(p)
            else:
                rows.append(row)
        else:
            to_process.append(p)

    if to_process:
        with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(process_one, indir, p, args.readable_check) for p in to_process]
            for fut in tqdm(cf.as_completed(futs), total=len(futs), desc="Probing videos", unit="file"):
                rows.append(fut.result())

    df_raw = pd.DataFrame(rows)
    if "relative_path" in df_raw.columns:
        df_raw = df_raw.sort_values(["relative_path"])

    df_clean = clean_manifest(df_raw, args.id_regex)

    df_raw.to_csv(raw_csv, index=False, na_rep="")
    df_raw.to_parquet(raw_parquet, index=False, engine="pyarrow", compression="zstd")

    df_clean.to_csv(clean_csv, index=False, na_rep="")
    df_clean.to_parquet(clean_parquet, index=False, engine="pyarrow", compression="zstd")

    # publishable alias
    df_clean.to_csv(public_csv, index=False, na_rep="")
    df_clean.to_parquet(public_parquet, index=False, engine="pyarrow", compression="zstd")

    write_data_dictionary(df_clean, outdir / "data_dictionary.csv")
    summary = summarize(df_clean)
    (outdir / "manifest_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    write_processing_parameters(outdir / "processing_parameters.json", args, summary)

    print(f"Videos found: {len(files)}")
    print(f"Wrote RAW (internal): {raw_csv.name}, {raw_parquet.name}")
    print(f"Wrote CLEAN (publishable): {clean_csv.name}, {clean_parquet.name}")
    print(f"Wrote PUBLIC (alias): {public_csv.name}, {public_parquet.name}")
    print("Wrote: data_dictionary.csv, processing_parameters.json, manifest_summary.json")


if __name__ == "__main__":
    main()
