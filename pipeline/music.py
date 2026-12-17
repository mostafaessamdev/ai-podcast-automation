"""Stage 5 - music bed. Either the user's own tracks from a folder, or a
procedurally generated ambient pad (ffmpeg only) so the episode is never blocked
on licensing. Ducking against the voice happens in assemble.py."""
from __future__ import annotations

import os
import random

from . import util
from .util import log

# A minor open fifth, four voices with slow independent swells: calm, no melody to fight the voice.
PAD_EXPR = ("0.050*sin(2*PI*110.00*t)*(0.55+0.45*sin(2*PI*0.031*t))"
            "+0.042*sin(2*PI*164.81*t)*(0.60+0.40*sin(2*PI*0.023*t+1.1))"
            "+0.036*sin(2*PI*220.00*t)*(0.50+0.50*sin(2*PI*0.017*t+2.2))"
            "+0.024*sin(2*PI*329.63*t)*(0.40+0.60*sin(2*PI*0.013*t+0.7))")


def make(duration: float, cfg, workdir: str) -> str | None:
    if not cfg["music"].get("enabled", True):
        return None
    out = f"{workdir}/music.wav"
    user_track = _pick_user_track(cfg)
    if user_track:
        log(f"music: using your track {os.path.basename(user_track)}")
        _loop_track(user_track, duration, out, cfg)
    else:
        log("music: generating an ambient bed (ffmpeg, royalty-free by construction)")
        _generate_pad(duration, out, cfg)
    return out


def _pick_user_track(cfg) -> str | None:
    from .config import root_path
    folder = root_path(cfg["music"].get("path") or "")
    if not folder or not os.path.isdir(folder):
        return None
    exts = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}
    files = sorted(os.path.join(folder, f) for f in os.listdir(folder)
                   if os.path.splitext(f)[1].lower() in exts)
    if not files:
        return None
    return random.choice(files)


def _loop_track(src: str, duration: float, out: str, cfg) -> None:
    fade = float(cfg["music"].get("fade_seconds", 3))
    util.ffmpeg(["-y", "-stream_loop", "-1", "-i", src, "-t", f"{duration:.2f}",
                 "-af", f"aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=mono,"
                        f"afade=t=in:st=0:d={fade},afade=t=out:st={max(0, duration - fade):.2f}:d={fade}",
                 "-ac", "1", out])


def _generate_pad(duration: float, out: str, cfg) -> None:
    fade = float(cfg["music"].get("fade_seconds", 3))
    d = max(10.0, duration + 1.0)
    graph = (f"lowpass=f=1600,highpass=f=60,tremolo=f=0.12:d=0.25,"
             f"aecho=0.7:0.6:220|340:0.25|0.18,"
             f"afade=t=in:st=0:d={fade},afade=t=out:st={max(0, d - fade - 0.5):.2f}:d={fade}")
    util.ffmpeg(["-y", "-f", "lavfi", "-i", f"aevalsrc={PAD_EXPR}:s=44100:d={d:.2f}",
                 "-af", graph, "-ac", "1", out], timeout=600)
