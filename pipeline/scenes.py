"""Designed faceless look - no stock media, no licensing, always available.

Per section clip: animated gradient background + grain + vignette, a live waveform
driven by the actual voice track, a progress bar, kinetic Arabic captions where the
word being spoken lights up (ASS karaoke), a title card and a card per section.

This is the style most Arabic faceless channels use, and it renders from nothing
but the voice file, so it cannot fail because an image API is down.
"""
from __future__ import annotations

import os

from . import timeline as timeline_mod
from . import util
from .util import log

HEADER = """[Script Info]
Title: {title}
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: {w}
PlayResY: {h}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
{events}
"""


def _styles(cfg) -> str:
    sc = cfg["subtitles"]
    font = sc.get("font_name", "Cairo")
    accent = cfg["visuals"].get("accent_color", "&H00FF8C2A")      # ASS = &HAABBGGRR
    white = "&H00FFFFFF"
    dim = "&H00C9D3E0"
    return "\n".join([
        # karaoke: SecondaryColour = not yet spoken, PrimaryColour = spoken
        f"Style: Kine,{font},{sc.get('kinetic_size', 66)},{accent},{white},&H00101010,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,4,1,2,120,120,{sc.get('kinetic_margin_v', 330)},1",
        f"Style: Card,{font},{sc.get('card_size', 104)},{white},&H000000FF,&H00101010,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,4,0,5,80,80,0,1",
        f"Style: CardSub,{font},{int(sc.get('card_size', 104) * 0.42)},{accent},&H000000FF,&H00101010,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,2,0,5,80,80,0,1",
        f"Style: Brand,{font},{max(22, int(sc.get('kinetic_size', 66) * 0.38))},{dim},&H000000FF,&H00101010,&H80000000,"
        f"0,0,0,0,100,100,1,0,1,2,0,7,60,60,44,1",
    ])


def _ts(sec: float) -> str:
    sec = max(0.0, sec)
    return f"{int(sec // 3600)}:{int(sec % 3600 // 60):02d}:{sec % 60:05.2f}"


def _esc(t: str) -> str:
    return (t or "").replace("{", "(").replace("}", ")").replace("\n", " ")


def karaoke_line(words: list[dict], offset: float, cue_end: float) -> str:
    """{\\kNN} per word: the word lights up as it is spoken."""
    parts = []
    prev_end = None
    for w in words:
        start = max(offset, w["start"] - offset)
        if prev_end is not None and start > prev_end + 0.02:
            gap = int(round((start - prev_end) * 100))
            if gap > 0:
                parts.append(f"{{\\k{gap}}}")
        dur = max(8, int(round((min(w["end"], cue_end + offset) - w["start"]) * 100)))
        parts.append(f"{{\\k{dur}}}{_esc(w['w'])} ")
        prev_end = min(w["end"], cue_end + offset)
    return "".join(parts).strip()


def write_ass_slice(timeline: dict, cfg, path: str, window: tuple[float, float],
                    first: bool = False, brand: str = "") -> str:
    w, h = (int(x) for x in cfg["output"]["resolution"].split("x"))
    lo, hi = window
    dur = hi - lo
    ev: list[str] = []
    # brand strip, always on
    if brand:
        ev.append(f"Dialogue: 3,{_ts(0)},{_ts(dur)},Brand,,0,0,0,,{_esc(brand)}")
    # title card on the first clip
    if first and timeline.get("title"):
        ev.append(f"Dialogue: 2,{_ts(0.4)},{_ts(min(4.2, dur))},Card,,0,0,0,,"
                  f"{{\\fad(350,400)}}{_esc(timeline['title'])}")
        if timeline.get("subtitle"):
            ev.append(f"Dialogue: 2,{_ts(0.9)},{_ts(min(4.2, dur))},CardSub,,0,0,0,,"
                      f"{{\\fad(350,400)}}{_esc(timeline['subtitle'])}")
    # section card
    for i, sec in enumerate(timeline["sections"]):
        if sec["start"] < lo - 0.01 or sec["start"] >= hi:
            continue
        s = max(0.0, sec["start"] - lo) + (4.4 if (first and i == 0) else 0.0)
        e = min(dur, s + 2.6)
        if e - s < 0.5:
            continue
        ev.append(f"Dialogue: 2,{_ts(s)},{_ts(e)},Card,,0,0,0,,{{\\fad(300,350)}}{_esc(sec['heading'])}")
    # kinetic captions
    for cue in timeline["cues"]:
        if cue["end"] <= lo or cue["start"] >= hi:
            continue
        s = max(0.0, cue["start"] - lo)
        e = min(dur, cue["end"] - lo)
        if e - s < 0.2:
            continue
        words = cue.get("words") or [{"w": cue["text"], "start": cue["start"], "end": cue["end"]}]
        body = karaoke_line(words, lo, cue["end"] - lo)
        ev.append(f"Dialogue: 1,{_ts(s)},{_ts(e)},Kine,,0,0,0,,{body}")
    util.write_text(path, HEADER.format(title=_esc(timeline.get("title", "")), w=w, h=h,
                                       styles=_styles(cfg), events="\n".join(ev)))
    return path


def build_clip(sec: dict, cfg, workdir: str, index: int, ass_path: str,
               audio_path: str, face_video: str | None = None) -> str:
    fps = int(cfg["output"]["fps"])
    W, H = (int(x) for x in cfg["output"]["resolution"].split("x"))
    D = max(1.5, float(sec["duration"]))
    vcfg = cfg["visuals"]
    pal = vcfg.get("bg_palette") or ["0x0a0f1c", "0x14213d", "0x1f3b6e"]
    accent = vcfg.get("wave_color", "0x2A8CFF")
    wave_h = int(H * 0.17)
    wave_y = H - wave_h - int(H * 0.055)
    cmd = ["-y",
           "-f", "lavfi", "-i",
           f"gradients=s={W}x{H}:c0={pal[0]}:c1={pal[(index) % len(pal)]}:c2={pal[(index + 1) % len(pal)]}"
           f":n=3:speed=0.006:d={D:.2f}:rate={fps}",
           "-i", audio_path]
    filters = [f"[0:v]noise=alls=5,vignette=PI/4.6,format=yuv420p[bg]"]
    if vcfg.get("waveform", True):
        filters += [
            f"[1:a]showwaves=s={W - 2 * 120}x{wave_h}:mode=p2p:rate={fps}:"
            f"colors={accent}:scale=sqrt:draw=full[wave]",
            f"[wave]pad={W}:{H}:120:{wave_y}:color=black[wavepad]",
            f"[bg][wavepad]blend=all_mode=lighten:shortest=0[comp]",
        ]
    else:
        filters.append("[bg]null[comp]")
    filters.append(f"[comp]drawbox=x=0:y=ih-6:w=iw*t/{D:.2f}:h=6:color={accent}@0.85:t=fill[bar]")
    last = "bar"
    if face_video and os.path.exists(face_video):
        fi = 2
        cmd += ["-ss", f"{float(sec['start']):.2f}", "-t", f"{D:.2f}", "-i", face_video]
        pw = int(W * 0.26) // 2 * 2
        filters.append(f"[{fi}:v]scale={pw}:-2,fps={fps},tpad=stop_mode=clone:stop_duration=2,"
                       f"setsar=1,format=yuv420p[facev]")
        filters.append(f"[{last}][facev]overlay=W-w-56:56:shortest=0[withface]")
        last = "withface"
    filters.append(f"[{last}]ass=filename={util.ff_escape_path(ass_path)}:"
                   f"fontsdir={util.ff_escape_path(timeline_mod.font_dir(cfg))}"
                   f",fade=t=in:st=0:d=0.35,fade=t=out:st={max(0.0, D - 0.35):.2f}:d=0.35,format=yuv420p[vout]")
    out = f"{workdir}/clips/sec{index:02d}.mp4"
    util.ensure_dir(os.path.dirname(out))
    cmd += ["-filter_complex", ";\n".join(filters), "-map", "[vout]", "-t", f"{D:.2f}",
            "-r", str(fps), "-c:v", "libx264", "-preset", cfg["output"].get("preset", "veryfast"),
            "-crf", str(cfg["output"].get("crf", 20)), "-pix_fmt", "yuv420p",
            "-g", str(fps * 2), "-an", out]
    util.ffmpeg(cmd, timeout=3600)
    log(f"  scene {index}: {util.ffprobe_duration(out):.2f}s")
    return out
