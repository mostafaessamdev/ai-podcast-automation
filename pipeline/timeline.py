"""Timeline + subtitles: turns per-section voice timings into one global timeline,
caption cues (Arabic, max 2 lines), ASS slices per section and an SRT."""
from __future__ import annotations

import os

from . import util
from .util import log

GAP = 0.35  # silence between sections, seconds


def build(voice_sections: list[dict], script: dict, cfg) -> dict:
    t = 0.0
    sections = []
    for sec in voice_sections:
        start = t
        end = start + sec["duration"]
        sections.append({**sec, "start": round(start, 3), "end": round(end, 3)})
        t = end + GAP
    total = max(0.0, t - GAP)

    cues = []
    for sec in sections:
        local = [{"w": w["w"], "start": sec["start"] + w["start"], "end": sec["start"] + w["end"]}
                 for w in sec["words"]]
        cues.extend(build_cues(local, cfg))
    cues = _no_overlap(cues)
    tl = {"sections": sections, "total": round(total, 3), "cues": cues, "gap": GAP,
          "title": script.get("title", ""), "subtitle": script.get("subtitle", "")}
    log(f"timeline: {len(sections)} sections, {total:.1f}s, {len(cues)} caption cues")
    return tl


def build_cues(words: list[dict], cfg) -> list[dict]:
    sc = cfg["subtitles"]
    max_line = int(sc["max_chars_per_line"])
    max_cue = max_line * int(sc["max_lines"])
    max_dur, min_dur = 6.0, 0.6
    cues: list[dict] = []
    cur: list[dict] = []

    def flush():
        nonlocal cur
        if not cur:
            return
        start = cur[0]["start"]
        end = max(cur[-1]["end"], start + min_dur)
        cues.append({"start": round(start, 3), "end": round(end, 3),
                     "text": " ".join(w["w"] for w in cur).strip(),
                     "words": [{"w": w["w"], "start": w["start"], "end": w["end"]} for w in cur]})
        cur = []

    for w in words:
        if not w["w"].strip():
            continue
        candidate = " ".join([x["w"] for x in cur] + [w["w"]]).strip()
        if cur and (len(candidate) > max_cue or (w["end"] - cur[0]["start"]) > max_dur):
            flush()
        cur.append(w)
        if w["w"].strip().endswith((".", "؟", "!", "…", ":")) and len(" ".join(x["w"] for x in cur)) > max_cue * 0.5:
            flush()
    flush()
    return cues


def _no_overlap(cues: list[dict]) -> list[dict]:
    for i in range(len(cues) - 1):
        if cues[i]["end"] > cues[i + 1]["start"]:
            cues[i]["end"] = max(cues[i]["start"] + 0.4, cues[i + 1]["start"] - 0.02)
    return cues


# ------------------------------------------------------------------ ASS
ASS_HEADER = """[Script Info]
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


def _ts(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_escape(text: str) -> str:
    return (text or "").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def _split_two_lines(text: str, max_line: int) -> str:
    if len(text) <= max_line:
        return text
    words = text.split()
    best, best_diff = None, 10 ** 9
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        diff = abs(len(a) - len(b)) + (0 if max(len(a), len(b)) <= max_line else 40)
        if diff < best_diff:
            best, best_diff = (a, b), diff
    return (best[0] + "\\N" + best[1]) if best else text


def _styles(cfg) -> str:
    sc = cfg["subtitles"]
    font = sc.get("font_name", "Cairo")
    bold = -1 if sc.get("bold", True) else 0
    return "\n".join([
        f"Style: Caption,{font},{sc['font_size']},{sc['primary_color']},&H000000FF,{sc['outline_color']},&H80000000,"
        f"{bold},0,0,0,100,100,0,0,1,3,0,2,80,80,{sc['margin_v']},1",
        f"Style: Heading,{font},{sc['heading_size']},{sc['heading_color']},&H000000FF,&H00101010,&H80000000,"
        f"{bold},0,0,0,100,100,0,0,1,3,0,7,90,90,70,1",
        f"Style: Title,{font},{int(sc['heading_size'] * 1.55)},{sc['primary_color']},&H000000FF,&H00101010,&H80000000,"
        f"{bold},0,0,0,100,100,0,0,1,4,0,5,60,60,0,1",
        f"Style: Small,{font},{max(24, int(sc['font_size'] * 0.58))},&H00E0E0E0,&H000000FF,&H00101010,&H80000000,"
        f"0,0,0,0,100,100,0,0,1,2,0,8,60,60,60,1",
    ])


def _events(timeline: dict, cfg, credits: list[str] | None) -> list[tuple[float, float, int, str, str]]:
    """(start, end, layer, style, text) in global timeline seconds."""
    sc = cfg["subtitles"]
    ev: list[tuple[float, float, int, str, str]] = []
    secs = timeline["sections"]
    if secs and timeline.get("title"):
        ev.append((0.3, min(secs[0]["end"], 3.4), 3, "Title", _ass_escape(timeline["title"])))
    for i, sec in enumerate(secs):
        if sec["kind"] == "outro":
            continue
        start = sec["start"] + (3.4 if i == 0 else 0.0)
        end = min(sec["end"], start + 3.4)
        if end > start:
            ev.append((start, end, 2, "Heading", _ass_escape(sec["heading"])))
    for cue in timeline["cues"]:
        ev.append((cue["start"], cue["end"], 1, "Caption",
                   _ass_escape(_split_two_lines(cue["text"], int(sc["max_chars_per_line"])))))
    if credits:
        start = max(0.0, timeline["total"] - 4.5)
        ev.append((start, timeline["total"], 0, "Small", "\\N".join(_ass_escape(c) for c in credits[:3])))
    return ev


def write_ass(timeline: dict, cfg, path: str, credits: list[str] | None = None,
              window: tuple[float, float] | None = None) -> str:
    """window=(start,end) writes a slice with times relative to window start (for per-clip burn)."""
    w, h = (int(x) for x in cfg["output"]["resolution"].split("x"))
    off = 0.0
    lo, hi = 0.0, float(timeline["total"])
    if window:
        lo, hi = window
        off = lo
    lines = []
    for start, end, layer, style, text in _events(timeline, cfg, credits):
        s, e = start - off, end - off
        if e <= 0 or s >= (hi - lo):
            continue
        s, e = max(0.0, s), min(hi - lo, e)
        if e - s < 0.15:
            continue
        lines.append(f"Dialogue: {layer},{_ts(s)},{_ts(e)},{style},,0,0,0,,{text}")
    content = ASS_HEADER.format(title=_ass_escape(timeline.get("title", "")), w=w, h=h,
                                styles=_styles(cfg), events="\n".join(lines))
    util.write_text(path, content)
    return path


def write_srt(timeline: dict, path: str) -> str:
    def ts(sec: float) -> str:
        ms = int(round(sec * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    out = []
    for i, cue in enumerate(timeline["cues"], start=1):
        out.append(f"{i}\n{ts(cue['start'])} --> {ts(cue['end'])}\n{cue['text']}\n")
    util.write_text(path, "\n".join(out))
    return path


def write_transcript(timeline: dict, script: dict, path: str) -> str:
    lines = [f"# {script.get('title','')}", ""]
    for sec in timeline["sections"]:
        lines += [f"## [{_ts(sec['start'])}] {sec['heading']}", sec["text"], ""]
    util.write_text(path, "\n".join(lines))
    return path


def font_dir(cfg) -> str:
    from .config import root_path
    return os.path.dirname(root_path(cfg["subtitles"]["font_file"]))
