"""Optional stage - talking head. Feeds the cloned voice through a free, local
lip-sync model so the face on screen actually says the words.

Engines:
  none    : no face stage (b-roll episode)
  wav2lip : Wav2Lip (free, MIT-ish research license, runs on CPU, 96x96 mouth region)
            needs a one-time `python tools/setup_wav2lip.py` download (~500 MB)

Everything here is measured and written to face_report.json so the real CPU cost
on the user's machine is on record instead of guessed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

from . import util
from .config import root_path
from .util import PipelineError, log


def build(voice_wav: str, timeline: dict, cfg, workdir: str) -> str | None:
    mode = (cfg.get("face", {}) or {}).get("mode", "none")
    if mode in (None, "", "none"):
        return None
    if mode != "wav2lip":
        util.warn(f"unknown face mode '{mode}' - skipping the face stage")
        return None

    fcfg = cfg["face"]
    base = root_path(fcfg.get("base_video") or "")
    if not base or not os.path.exists(base):
        util.warn("face.base_video is not set or missing - skipping the face stage "
                  "(the episode still renders with b-roll)")
        return None

    wav2lip_dir = root_path(fcfg.get("wav2lip_dir") or "tools/Wav2Lip")
    ckpt = root_path(fcfg.get("checkpoint") or "tools/Wav2Lip/checkpoints/wav2lip_gan.pth")
    if not os.path.exists(os.path.join(wav2lip_dir, "inference.py")):
        util.warn(f"Wav2Lip not installed at {wav2lip_dir} - run: python tools/setup_wav2lip.py")
        return None
    if not os.path.exists(ckpt):
        util.warn(f"Wav2Lip checkpoint missing at {ckpt} - run: python tools/setup_wav2lip.py")
        return None

    fdir = util.ensure_dir(f"{workdir}/face")
    is_image = os.path.splitext(base)[1].lower() in (".jpg", ".jpeg", ".png", ".webp")
    prepared = base if is_image else _prepare_base(base, timeline["total"], fdir, cfg)

    out_path = f"{fdir}/talking_head.mp4"
    cmd = [sys.executable, os.path.join(wav2lip_dir, "inference.py"),
           "--checkpoint_path", ckpt,
           "--face", prepared,
           "--audio", voice_wav,
           "--outfile", out_path,
           "--pads", str(fcfg.get("pads", "0 10 0 0")),
           "--resize_factor", str(fcfg.get("resize_factor", 1)),
           "--nosmooth"]
    if is_image:
        cmd += ["--static", "True"]
    if fcfg.get("wav2lip_batch_size"):
        cmd += ["--wav2lip_batch_size", str(fcfg["wav2lip_batch_size"])]

    log("face: running Wav2Lip on CPU (this is the slow stage; measured below)")
    t0 = time.time()
    cp = subprocess.run(cmd, cwd=wav2lip_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    elapsed = time.time() - t0
    out = (cp.stdout or b"").decode("utf-8", "replace")
    report = {
        "engine": "wav2lip",
        "base": base,
        "seconds_of_video": round(float(timeline["total"]), 2),
        "wall_seconds": round(elapsed, 1),
        "realtime_factor": round(elapsed / max(0.1, float(timeline["total"])), 2),
        "cpu_count": os.cpu_count(),
        "returncode": cp.returncode,
        "tail": out.strip().splitlines()[-15:],
        "output": out_path if cp.returncode == 0 else "",
    }
    util.write_json(f"{workdir}/face_report.json", report)
    if cp.returncode != 0 or not os.path.exists(out_path):
        util.warn(f"Wav2Lip failed ({cp.returncode}); see {workdir}/face_report.json. "
                  "Episode continues without the face stage.")
        return None
    log(f"face: done in {elapsed:.0f}s for {timeline['total']:.0f}s of video "
        f"({report['realtime_factor']}x realtime)")
    return out_path


def _prepare_base(base: str, total: float, fdir: str, cfg) -> str:
    """Loop/trim the base video to the episode length, 1080p, 25 fps, square-ish framing kept."""
    W, H = (int(x) for x in cfg["output"]["resolution"].lower().split("x"))
    out = f"{fdir}/base_prepared.mp4"
    util.ffmpeg(["-y", "-stream_loop", "-1", "-i", base, "-t", f"{total:.2f}",
                 "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=25",
                 "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", out], timeout=3600)
    return out


def preflight(cfg) -> dict:
    """Used by tools/doctor.py - what would the face stage do on this machine?"""
    fcfg = cfg.get("face", {}) or {}
    wav2lip_dir = root_path(fcfg.get("wav2lip_dir") or "tools/Wav2Lip")
    ckpt = root_path(fcfg.get("checkpoint") or "tools/Wav2Lip/checkpoints/wav2lip_gan.pth")
    base = root_path(fcfg.get("base_video") or "")
    torch_ok = False
    try:
        import torch  # noqa: F401
        torch_ok = True
    except Exception:  # noqa: BLE001
        torch_ok = False
    return {
        "mode": fcfg.get("mode", "none"),
        "wav2lip_installed": os.path.exists(os.path.join(wav2lip_dir, "inference.py")),
        "checkpoint_present": os.path.exists(ckpt),
        "base_video_present": bool(base) and os.path.exists(base),
        "torch_installed": torch_ok,
        "cpu_count": os.cpu_count(),
        "ready": all([os.path.exists(os.path.join(wav2lip_dir, "inference.py")),
                      os.path.exists(ckpt), bool(base) and os.path.exists(base), torch_ok]),
    }
