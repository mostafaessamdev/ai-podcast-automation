"""Stage 6 - assembly, in three cheap steps so a long episode can resume:
  1. one clip per section: images -> slow zoom -> cross-fades -> burned captions -> fade out
  2. concat the clips with stream copy (instant, no re-encode)
  3. mux voice + ducked music onto the video (video stream copied again)
"""
from __future__ import annotations

import os

from . import timeline as timeline_mod, util
from .util import PipelineError, log


def _dims(cfg) -> tuple[int, int]:
    w, h = cfg["output"]["resolution"].lower().split("x")
    return int(w), int(h)


def build_section_clip(sec: dict, visuals: dict, cfg, workdir: str, index: int,
                       ass_path: str | None = None, face_video: str | None = None) -> str:
    fps = int(cfg["output"]["fps"])
    W, H = _dims(cfg)
    W2, H2 = int(W * 4 / 3), int(H * 4 / 3)
    T = float(cfg["visuals"].get("transition_seconds", 0.7))
    items = visuals["items"]
    D = max(1.5, float(sec["duration"]))
    n = len(items)
    per = max(float(cfg["visuals"].get("min_seconds_per_image", 2.5)),
              (D + T * (n - 1)) / n if n > 1 else D)

    cmd = ["-y"]
    filters = []
    for i, item in enumerate(items):
        if item["kind"] == "video":
            cmd += ["-stream_loop", "-1", "-t", f"{per:.2f}", "-i", item["path"]]
            filters.append(f"[{i}:v]scale={W2}:{H2}:force_original_aspect_ratio=increase,"
                           f"crop={W2}:{H2},fps={fps},setsar=1,format=yuv420p[v{i}]")
        else:
            cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{per:.2f}", "-i", item["path"]]
            frames = max(2, int(round(per * fps)))
            if cfg["visuals"].get("kenburns", True):
                z = (f"min(1+0.13*on/{frames},1.13)" if i % 2 == 0
                     else f"max(1.13-0.13*on/{frames},1.001)")
                zoom = (f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                        f"d=1:s={W}x{H}:fps={fps}")
            else:
                zoom = f"scale={W}:{H},fps={fps}"
            filters.append(f"[{i}:v]scale={W2}:{H2}:force_original_aspect_ratio=increase,"
                           f"crop={W2}:{H2},{zoom},setsar=1,format=yuv420p[v{i}]")

    last = "v0"
    for i in range(1, n):
        off = per * i - T * i
        filters.append(f"[{last}][v{i}]xfade=transition={cfg['visuals'].get('transition','fade')}:"
                       f"duration={T}:offset={max(0.1, off):.3f}[x{i}]")
        last = f"x{i}"

    if face_video and os.path.exists(face_video):
        fi = n
        cmd += ["-ss", f"{float(sec['start']):.2f}", "-t", f"{D:.2f}", "-i", face_video]
        layout = (cfg.get("face", {}) or {}).get("layout", "pip")
        if layout == "full":
            filters.append(f"[{fi}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                           f"fps={fps},tpad=stop_mode=clone:stop_duration=2,setsar=1,format=yuv420p[facev]")
            filters.append(f"[{last}][facev]overlay=0:0:shortest=0[composed]")
        else:
            pw = int(W * 0.32) // 2 * 2
            filters.append(f"[{fi}:v]scale={pw}:-2,fps={fps},tpad=stop_mode=clone:stop_duration=2,"
                           f"setsar=1,format=yuv420p[facev]")
            filters.append(f"[{last}][facev]overlay=W-w-56:H-h-56:shortest=0[composed]")
        last = "composed"

    tail = []
    if cfg["visuals"].get("scrim", True):
        tail.append("eq=saturation=0.9:brightness=-0.03:contrast=1.02")
        tail.append(f"drawbox=x=0:y=ih*0.66:w=iw:h=ih*0.34:color=black@0.34:t=fill")
    if ass_path and os.path.exists(ass_path):
        tail.append(f"ass=filename={util.ff_escape_path(ass_path)}:"
                    f"fontsdir={util.ff_escape_path(timeline_mod.font_dir(cfg))}")
    fade = 0.4
    tail.append(f"fade=t=in:st=0:d={fade}")
    tail.append(f"fade=t=out:st={max(0.0, D - fade):.2f}:d={fade}")
    tail.append("format=yuv420p")
    filters.append(f"[{last}]" + ",".join(tail) + "[vout]")

    out_path = f"{workdir}/clips/sec{index:02d}.mp4"
    util.ensure_dir(os.path.dirname(out_path))
    cmd += ["-filter_complex", ";\n".join(filters), "-map", "[vout]", "-t", f"{D:.2f}",
            "-r", str(fps), "-c:v", "libx264", "-preset", cfg["output"].get("preset", "veryfast"),
            "-crf", str(cfg["output"].get("crf", 19)), "-pix_fmt", "yuv420p",
            "-g", str(fps * 2), "-an", out_path]
    util.ffmpeg(cmd, timeout=3600)
    log(f"  clip {index}: {util.ffprobe_duration(out_path):.2f}s ({n} media, {per:.2f}s each)")
    return out_path


def concat_video(clips: list[str], workdir: str) -> str:
    listfile = f"{workdir}/clips/concat.txt"
    util.ensure_dir(os.path.dirname(listfile))
    with open(listfile, "w", encoding="utf-8") as f:
        for c in clips:
            f.write(f"file '{os.path.abspath(c).replace(chr(92), '/')}'\n")
    out = f"{workdir}/video_silent.mp4"
    util.ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", listfile, "-c", "copy", out])
    log(f"concat: {len(clips)} clips -> {util.ffprobe_duration(out):.2f}s")
    return out


def concat_voice(voice_sections: list[dict], timeline: dict, cfg, workdir: str) -> str:
    """Place each section's audio on the global timeline with gaps, mono 44.1k."""
    cmd = ["-y"]
    for sec in voice_sections:
        cmd += ["-i", sec["audio"]]
    parts = []
    for i, sec in enumerate(timeline["sections"]):
        delay = int(round(sec["start"] * 1000))
        parts.append(f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=mono,"
                     f"adelay={delay}|{delay}[a{i}]")
    mix_in = "".join(f"[a{i}]" for i in range(len(timeline["sections"])))
    parts.append(f"{mix_in}amix=inputs={len(timeline['sections'])}:normalize=0:duration=longest[aout]")
    gpath = f"{workdir}/voice_graph.txt"
    util.write_text(gpath, ";\n".join(parts))
    out = f"{workdir}/voice.wav"
    cmd += ["-filter_complex_script", gpath, "-map", "[aout]", "-t", f"{timeline['total']:.2f}",
            "-ar", "44100", "-ac", "1", out]
    util.ffmpeg(cmd, timeout=1800)
    return out


def mux(video: str, voice_wav: str, music_wav: str | None, cfg, workdir: str) -> str:
    cmd = ["-y", "-i", video, "-i", voice_wav]
    filters = [f"[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=mono,"
               f"volume={cfg.get('_voice_gain', 1.0):.3f}[voice]"]
    if music_wav and os.path.exists(music_wav):
        cmd += ["-i", music_wav]
        gain = float(cfg["music"].get("gain_db", -22))
        if cfg["music"].get("duck", True):
            filters.append(f"[2:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=mono,"
                           f"volume={gain}dB[music]")
            filters.append("[voice]asplit[vmain][vsc]")
            filters.append("[music][vsc]sidechaincompress=threshold=0.028:ratio=9:attack=8:release=420[duck]")
            filters.append("[vmain][duck]amix=inputs=2:normalize=0:duration=first[aout]")
        else:
            filters.append(f"[2:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=mono,"
                           f"volume={gain}dB[music]")
            filters.append("[voice][music]amix=inputs=2:normalize=0:duration=first[aout]")
    else:
        filters.append("[voice]anull[aout]")
    filters.append("[aout]alimiter=limit=0.95,aresample=44100[aout2]")
    gpath = f"{workdir}/mux_graph.txt"
    util.write_text(gpath, ";\n".join(filters))
    out = f"{workdir}/episode.mp4"
    cmd += ["-filter_complex_script", gpath, "-map", "0:v:0", "-map", "[aout2]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart", "-metadata", f"title={util.slug(cfg.get('_title',''), 'episode')}",
            out]
    util.ffmpeg(cmd, timeout=1800)
    return out


def measure_gain(path: str) -> float:
    """Static gain so the narration sits around -18 dB mean."""
    exe = os.environ.get("FFMPEG_BIN") or util.which("ffmpeg") or "ffmpeg"
    cp = util.run([exe, "-hide_banner", "-i", path, "-af", "volumedetect", "-f", "null", "-"], check=False)
    txt = (cp.stderr or b"").decode("utf-8", "replace")
    mean = None
    for line in txt.splitlines():
        if "mean_volume:" in line:
            try:
                mean = float(line.split("mean_volume:")[1].split("dB")[0].strip())
            except ValueError:
                mean = None
    if mean is None:
        return 1.0
    gain_db = max(-12.0, min(18.0, -18.0 - mean))
    return 10 ** (gain_db / 20.0)


def verify(path: str, timeline: dict, cfg) -> dict:
    exe = os.environ.get("FFPROBE_BIN") or util.which("ffprobe") or "ffprobe"
    cp = util.run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path])
    import json
    info = json.loads(cp.stdout.decode())
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    if not v or not a:
        raise PipelineError("final file is missing a video or audio stream")
    W, H = _dims(cfg)
    dur = float(info["format"]["duration"])
    report = {
        "path": path,
        "duration_seconds": round(dur, 2),
        "expected_seconds": round(float(timeline["total"]), 2),
        "duration_delta": round(abs(dur - float(timeline["total"])), 2),
        "size_mb": round(os.path.getsize(path) / 1e6, 1),
        "video": {"codec": v["codec_name"], "width": v["width"], "height": v["height"],
                  "fps": v.get("avg_frame_rate"), "pix_fmt": v.get("pix_fmt")},
        "audio": {"codec": a["codec_name"], "rate": a["sample_rate"], "channels": a["channels"]},
        "resolution_ok": (v["width"], v["height"]) == (W, H),
        "cues": len(timeline["cues"]),
    }
    if not report["resolution_ok"]:
        raise PipelineError(f"wrong resolution: {v['width']}x{v['height']}")
    if report["duration_delta"] > 1.0:
        util.warn(f"final duration {dur:.1f}s vs expected {timeline['total']:.1f}s")
    return report


def cover(video: str, workdir: str, at: float = 4.0) -> str:
    out = f"{workdir}/cover.jpg"
    util.ffmpeg(["-y", "-ss", f"{at:.2f}", "-i", video, "-frames:v", "1", "-q:v", "3", out])
    return out
