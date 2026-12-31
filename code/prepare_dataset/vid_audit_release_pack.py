#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
video_audit_next_steps.py

Purpose
-------
Take the outputs of:
  - manifest_videos_clean.(csv|parquet)
  - video_features_summary.(csv|parquet)
and produce:
  - video_modality_merged.csv
  - video_qc.csv
  - video_coverage.csv
  - video_paired_deltas.csv
  - video_modality_summary.json
  - video_qc_parameters.json

Design principle: simple, deterministic, Zenodo-friendly.

Usage
-----
python vid_audit_release_pack.py \
  --manifest ../data/processed/vid/metadata/manifest_videos_clean.csv \
  --features ../data/processed/vid/features/video_features_summary.csv \
  --outdir ../data/processed/vid/release_pack \
  --face-present-thresh 0.05

"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd


def load_table(p: Path) -> pd.DataFrame:
    if p.suffix.lower() == ".parquet":
        return pd.read_parquet(p)
    return pd.read_csv(p, keep_default_na=False)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", type=Path, required=True, help="manifest_videos_clean.csv or .parquet")
    ap.add_argument("--features", type=Path, required=True, help="video_features_summary.csv or .parquet")
    ap.add_argument("--outdir", type=Path, default=Path("video_nextstep_outputs"))
    ap.add_argument("--face-present-thresh", type=float, default=0.05, help="QC flag if face_present_ratio < thresh")
    args = ap.parse_args()

    man = load_table(args.manifest)
    feat = load_table(args.features)

    # Basic integrity checks (fail early)
    if "file" not in man.columns or "file" not in feat.columns:
        raise SystemExit("Both inputs must contain a 'file' column.")

    man_files = set(man["file"].astype(str))
    feat_files = set(feat["file"].astype(str))
    if man_files != feat_files:
        missing_in_feat = sorted(man_files - feat_files)
        missing_in_man = sorted(feat_files - man_files)
        raise SystemExit(
            "Mismatch between manifest and features.\n"
            f"Missing in features: {missing_in_feat[:10]} (n={len(missing_in_feat)})\n"
            f"Missing in manifest: {missing_in_man[:10]} (n={len(missing_in_man)})"
        )

    merged = man.merge(feat, on="file", how="inner", suffixes=("_manifest", "_feat"))

    # Coalesce participant_id/session (prefer features; fall back to manifest)
    for col in ["participant_id", "session"]:
        a = f"{col}_feat"
        b = f"{col}_manifest"
        if a in merged.columns and b in merged.columns:
            merged[col] = merged[a].where(~pd.isna(merged[a]), merged[b])
        elif a in merged.columns:
            merged[col] = merged[a]
        elif b in merged.columns:
            merged[col] = merged[b]

    # Coalesce duration (prefer manifest)
    if "duration_s_manifest" in merged.columns:
        merged["duration_s"] = merged["duration_s_manifest"]
    elif "duration_s" not in merged.columns and "duration_s_feat" in merged.columns:
        merged["duration_s"] = merged["duration_s_feat"]

    # Conservative QC thresholds (broken-recording oriented)
    TH = {
        "short_duration_s_lt": 60.0,
        "dark_luma_mean_lt": 20.0,
        "dark_black_ratio_gt": 0.80,
        "frozen_motion_mean_lt": 0.8,
        "frozen_freeze_ratio_gt": 0.95,
        "blurry_lapvar_mean_lt": 500.0,
        "blurry_blur_ratio_gt": 0.50,
        "face_present_ratio_lt": float(args.face_present_thresh),
    }

    qc_cols = [
        "file", "relative_path", "participant_id", "session",
        "duration_s", "fps", "width", "height",
        "n_samples_motion", "motion_mean", "freeze_ratio", "luma_mean", "black_ratio",
        "lapvar_mean", "blur_ratio",
        "n_samples_face", "face_present_ratio",
        "status",
    ]
    qc_cols = [c for c in qc_cols if c in merged.columns]
    qc = merged[qc_cols].copy()

    qc["flag_status_not_ok"] = qc.get("status", "ok").astype(str).str.lower().ne("ok")
    qc["flag_short"] = pd.to_numeric(qc.get("duration_s", 0), errors="coerce").fillna(0) < TH["short_duration_s_lt"]
    qc["flag_dark"] = (pd.to_numeric(qc.get("luma_mean", 0), errors="coerce").fillna(0) < TH["dark_luma_mean_lt"]) | \
                      (pd.to_numeric(qc.get("black_ratio", 0), errors="coerce").fillna(0) > TH["dark_black_ratio_gt"])
    qc["flag_frozen_feed"] = (pd.to_numeric(qc.get("motion_mean", 0), errors="coerce").fillna(0) < TH["frozen_motion_mean_lt"]) & \
                             (pd.to_numeric(qc.get("freeze_ratio", 0), errors="coerce").fillna(0) > TH["frozen_freeze_ratio_gt"])
    qc["flag_blurry"] = (pd.to_numeric(qc.get("lapvar_mean", 0), errors="coerce").fillna(0) < TH["blurry_lapvar_mean_lt"]) | \
                        (pd.to_numeric(qc.get("blur_ratio", 0), errors="coerce").fillna(0) > TH["blurry_blur_ratio_gt"])
    qc["flag_low_face_presence"] = pd.to_numeric(qc.get("face_present_ratio", 1), errors="coerce").fillna(1) < TH["face_present_ratio_lt"]

    flag_cols = [c for c in qc.columns if c.startswith("flag_")]
    qc["qc_any_flag"] = qc[flag_cols].any(axis=1)
    qc["qc_flag_list"] = qc[flag_cols].apply(lambda r: ";".join([c for c, v in r.items() if bool(v)]), axis=1)

    # Coverage and paired deltas
    coverage = qc.pivot_table(index="participant_id", columns="session", values="file", aggfunc="count", fill_value=0).reset_index()
    coverage["n_sessions"] = (coverage.drop(columns=["participant_id"]) > 0).sum(axis=1)

    metrics = [m for m in ["motion_mean", "freeze_ratio", "luma_mean", "lapvar_mean", "face_present_ratio"] if m in qc.columns]
    paired_ids = coverage.loc[coverage["n_sessions"] == 2, "participant_id"].tolist()
    paired = qc[qc["participant_id"].isin(paired_ids)].pivot(index="participant_id", columns="session", values=metrics)

    deltas = pd.DataFrame({"participant_id": paired.index.to_numpy()})
    for m in metrics:
        if "HT" in paired[m].columns and "LT" in paired[m].columns:
            deltas[f"{m}_delta_HT_minus_LT"] = paired[m]["HT"].to_numpy() - paired[m]["LT"].to_numpy()

    summary = {
        "n_videos": int(len(qc)),
        "n_ok_status": int((qc.get("status", "ok").astype(str).str.lower() == "ok").sum()),
        "qc_any_flag_count": int(qc["qc_any_flag"].sum()),
        "qc_flags_breakdown": qc[flag_cols].sum().to_dict(),
        "thresholds": TH,
        "paired_participants": int(len(paired_ids)),
        "sessions_count": qc["session"].value_counts().to_dict() if "session" in qc.columns else {},
    }

    outdir = args.outdir
    outdir.mkdir(parents=True, exist_ok=True)

    merged.to_csv(outdir / "video_modality_merged.csv", index=False)
    qc.to_csv(outdir / "video_qc.csv", index=False)
    coverage.to_csv(outdir / "video_coverage.csv", index=False)
    deltas.to_csv(outdir / "video_paired_deltas.csv", index=False)
    (outdir / "video_modality_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (outdir / "video_qc_parameters.json").write_text(json.dumps({"qc_thresholds": TH, "flag_columns": flag_cols}, indent=2), encoding="utf-8")

    print("Wrote to:", outdir.resolve())
    print(" - video_modality_merged.csv")
    print(" - video_qc.csv")
    print(" - video_coverage.csv")
    print(" - video_paired_deltas.csv")
    print(" - video_modality_summary.json")
    print(" - video_qc_parameters.json")


if __name__ == "__main__":
    main()
