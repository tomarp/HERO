#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""

Usage
-----
python vid_features_extract.py \
  --manifest ../data/processed/vid/metadata/manifest_videos_clean.parquet \
  --videos-root ../data/raw/vid/trim/ \
  --outdir ../data/processed/vid/features \
  --resume \
  --do-face \
  --fps-motion 0.5 \
  --fps-face 0.1

"""



from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, Optional, Tuple

import numpy as np
import pandas as pd
from tqdm import tqdm

try:
    import cv2  # type: ignore
except Exception:
    cv2 = None  # type: ignore


def even(n: int) -> int:
    return n if n % 2 == 0 else n + 1


def scaled_h(orig_w: int, orig_h: int, target_w: int) -> int:
    return even(int(round(orig_h * target_w / float(orig_w))))


def stream_gray_frames(video: Path, fps: float, out_w: int, out_h: int) -> Iterator[np.ndarray]:
    """
    Stream grayscale frames from ffmpeg as raw bytes -> numpy arrays.
    """
    vf = f"fps={fps},scale={out_w}:{out_h},format=gray"
    bytes_per = out_w * out_h
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-i", str(video),
        "-vf", vf,
        "-f", "rawvideo",
        "-pix_fmt", "gray",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    assert proc.stdout is not None
    try:
        while True:
            buf = proc.stdout.read(bytes_per)
            if not buf or len(buf) < bytes_per:
                break
            yield np.frombuffer(buf, dtype=np.uint8).reshape(out_h, out_w)
    finally:
        if proc.stdout:
            proc.stdout.close()
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"ffmpeg failed (rc={rc}) for {video}")


def stream_rgb_frames(video: Path, fps: float, out_w: int, out_h: int) -> Iterator[np.ndarray]:
    """
    Stream RGB frames from ffmpeg (for face presence). Low FPS recommended.
    """
    vf = f"fps={fps},scale={out_w}:{out_h},format=rgb24"
    bytes_per = out_w * out_h * 3
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-i", str(video),
        "-vf", vf,
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    assert proc.stdout is not None
    try:
        while True:
            buf = proc.stdout.read(bytes_per)
            if not buf or len(buf) < bytes_per:
                break
            yield np.frombuffer(buf, dtype=np.uint8).reshape(out_h, out_w, 3)
    finally:
        if proc.stdout:
            proc.stdout.close()
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"ffmpeg failed (rc={rc}) for {video}")


@dataclass
class Params:
    fps_motion: float = 0.5          # 0.5 fps = one frame every 2 seconds
    w_motion: int = 160
    black_luma_thresh: float = 10.0  # 0..255
    freeze_motion_thresh: float = 1.0
    lapvar_blur_thresh: float = 30.0 # dataset-dependent; use as a QC heuristic

    do_face: bool = False
    fps_face: float = 0.1            # one frame every 10 seconds
    w_face: int = 256


class FaceCounter:
    def __init__(self):
        if cv2 is None:
            raise RuntimeError("opencv-python not installed. Install: pip install -U opencv-python")
        cascade = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        self.det = cv2.CascadeClassifier(str(cascade))
        if self.det.empty():
            raise RuntimeError("Failed to load Haar cascade.")

    def present(self, rgb: np.ndarray) -> bool:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        faces = self.det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(20, 20))
        return len(faces) > 0


def per_video_features(
    video_path: Path,
    orig_w: int,
    orig_h: int,
    p: Params,
    face_counter: Optional[FaceCounter],
) -> Dict:
    hm = scaled_h(orig_w, orig_h, p.w_motion)

    prev = None
    motion_vals = []
    luma_vals = []
    lapvar_vals = []

    for fr in stream_gray_frames(video_path, p.fps_motion, p.w_motion, hm):
        luma = float(fr.mean())
        lap = cv2.Laplacian(fr, cv2.CV_64F).var() if cv2 is not None else float(np.var(np.diff(fr.astype(np.float32), axis=0)))
        if prev is None:
            motion = 0.0
        else:
            motion = float(np.mean(np.abs(fr.astype(np.int16) - prev.astype(np.int16))))
        prev = fr

        luma_vals.append(luma)
        motion_vals.append(motion)
        lapvar_vals.append(float(lap))

    motion = np.asarray(motion_vals, dtype=np.float32)
    luma = np.asarray(luma_vals, dtype=np.float32)
    lapv = np.asarray(lapvar_vals, dtype=np.float32)

    black_ratio = float(np.mean(luma < p.black_luma_thresh)) if len(luma) else 0.0
    freeze_ratio = float(np.mean(motion < p.freeze_motion_thresh)) if len(motion) else 0.0
    blur_ratio = float(np.mean(lapv < p.lapvar_blur_thresh)) if len(lapv) else 0.0

    out = {
        "file": video_path.name,
        "n_samples_motion": int(len(motion)),
        "motion_mean": float(motion.mean()) if len(motion) else 0.0,
        "motion_p95": float(np.percentile(motion, 95)) if len(motion) else 0.0,
        "luma_mean": float(luma.mean()) if len(luma) else 0.0,
        "black_ratio": black_ratio,
        "freeze_ratio": freeze_ratio,
        "lapvar_mean": float(lapv.mean()) if len(lapv) else 0.0,
        "blur_ratio": blur_ratio,
    }

    if p.do_face and face_counter is not None:
        hf = scaled_h(orig_w, orig_h, p.w_face)
        present = []
        for rgb in stream_rgb_frames(video_path, p.fps_face, p.w_face, hf):
            present.append(face_counter.present(rgb))
        out["n_samples_face"] = int(len(present))
        out["face_present_ratio"] = float(np.mean(present)) if present else 0.0

    return out


def write_data_dictionary(out_csv: Path) -> None:
    rows = [
        ("file", "", "Video filename.", ""),
        ("participant_id", "", "Parsed from filename (best-effort).", ""),
        ("session", "", "Parsed session (LT/HT) from filename (best-effort).", "LT|HT|empty"),
        ("duration_s", "s", "Duration from manifest.", ">=0"),
        ("fps", "Hz", "FPS from manifest.", ">=0"),
        ("n_samples_motion", "samples", "Number of sampled frames used for motion/luma/lapvar.", ">=0"),
        ("motion_mean", "0..255", "Mean abs frame difference on downsampled grayscale frames.", ">=0"),
        ("motion_p95", "0..255", "95th percentile of motion_energy.", ">=0"),
        ("luma_mean", "0..255", "Mean grayscale brightness.", "0..255"),
        ("black_ratio", "0..1", "Fraction of sampled frames with luma < black_luma_thresh.", "0..1"),
        ("freeze_ratio", "0..1", "Fraction with motion < freeze_motion_thresh.", "0..1"),
        ("lapvar_mean", "arb", "Variance of Laplacian (focus proxy).", ">=0"),
        ("blur_ratio", "0..1", "Fraction with lapvar < lapvar_blur_thresh.", "0..1"),
        ("face_present_ratio", "0..1", "Optional: fraction of sampled frames with a detectable face (Haar).", "0..1"),
    ]
    df = pd.DataFrame(rows, columns=["column", "unit", "description", "allowed_values"])
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_csv, index=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", type=Path, required=True, help="manifest_videos_clean.csv or .parquet")
    ap.add_argument("--videos-root", type=Path, required=True, help="Root folder containing the actual video files.")
    ap.add_argument("--outdir", type=Path, default=Path("features"))
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--do-face", action="store_true")

    ap.add_argument("--fps-motion", type=float, default=0.5)
    ap.add_argument("--w-motion", type=int, default=160)
    ap.add_argument("--black-luma-thresh", type=float, default=10.0)
    ap.add_argument("--freeze-motion-thresh", type=float, default=1.0)
    ap.add_argument("--lapvar-blur-thresh", type=float, default=30.0)

    ap.add_argument("--fps-face", type=float, default=0.1)
    ap.add_argument("--w-face", type=int, default=256)

    args = ap.parse_args()

    # Load manifest
    if args.manifest.suffix.lower() == ".parquet":
        man = pd.read_parquet(args.manifest)
    else:
        man = pd.read_csv(args.manifest, keep_default_na=False)

    outdir = args.outdir
    outdir.mkdir(parents=True, exist_ok=True)
    per_video = outdir / "per_video"
    per_video.mkdir(parents=True, exist_ok=True)

    p = Params(
        fps_motion=args.fps_motion,
        w_motion=args.w_motion,
        black_luma_thresh=args.black_luma_thresh,
        freeze_motion_thresh=args.freeze_motion_thresh,
        lapvar_blur_thresh=args.lapvar_blur_thresh,
        do_face=args.do_face,
        fps_face=args.fps_face,
        w_face=args.w_face,
    )

    face_counter = FaceCounter() if args.do_face else None

    results = []

    for _, r in tqdm(man.iterrows(), total=len(man), desc="Extracting features", unit="video"):
        rel = Path(str(r["relative_path"]))
        vp = args.videos_root / rel
        out_json = per_video / f"{vp.stem}.json"

        if args.resume and out_json.exists():
            results.append(json.loads(out_json.read_text(encoding="utf-8")))
            continue

        if not vp.exists():
            results.append({"file": rel.name, "status": "missing"})
            continue

        orig_w = int(r.get("width") or 0)
        orig_h = int(r.get("height") or 0)
        if orig_w <= 0 or orig_h <= 0:
            results.append({"file": vp.name, "status": "error", "error": "missing_width_height_in_manifest"})
            continue

        try:
            feat = per_video_features(vp, orig_w, orig_h, p, face_counter)
            # bring through identifiers from manifest (no extra probing)
            feat["participant_id"] = str(r.get("participant_id", ""))
            feat["session"] = str(r.get("session", ""))
            feat["duration_s"] = float(r.get("duration_s") or 0.0)
            feat["fps"] = float(r.get("fps") or 0.0)
            feat["status"] = "ok"

            out_json.write_text(json.dumps(feat, indent=2), encoding="utf-8")
            results.append(feat)
        except Exception as e:
            results.append({"file": vp.name, "status": "error", "error": repr(e)})

    df = pd.DataFrame(results)
    # Save summary as CSV + Parquet
    df.to_csv(outdir / "video_features_summary.csv", index=False)
    df.to_parquet(outdir / "video_features_summary.parquet", index=False)

    # Zenodo helper files
    write_data_dictionary(outdir / "video_features_data_dictionary.csv")

    params_out = {
        "fps_motion": p.fps_motion,
        "w_motion": p.w_motion,
        "black_luma_thresh": p.black_luma_thresh,
        "freeze_motion_thresh": p.freeze_motion_thresh,
        "lapvar_blur_thresh": p.lapvar_blur_thresh,
        "do_face": p.do_face,
        "fps_face": p.fps_face,
        "w_face": p.w_face,
        "note": "Derived numeric features only; no frames/audio exported.",
    }
    (outdir / "video_features_processing_parameters.json").write_text(
        json.dumps(params_out, indent=2), encoding="utf-8"
    )

    print("Wrote:")
    print(" - video_features_summary.csv")
    print(" - video_features_summary.parquet")
    print(" - video_features_data_dictionary.csv")
    print(" - video_features_processing_parameters.json")


if __name__ == "__main__":
    main()
