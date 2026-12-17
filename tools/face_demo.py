"""tools/face_demo.py - يبني كليب talking-head قصير من صورة أو فيديو + نص عربي.

مثال:
    python tools/face_demo.py --base samples/my_face.mp4 --text "أهلا بيكم في حلقة جديدة" --out demo.mp4

بيقطع المسار كامل: نص -> صوت (edge-tts) -> Wav2Lip -> تركيب 1080p بترجمة عربية محروقة.
محتاج Wav2Lip متظبط: python tools/setup_wav2lip.py
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import config, timeline as tlmod, util  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="صورة أو فيديو الوش")
    ap.add_argument("--text", default="أهلا بيكم في حلقة جديدة من البودكاست.",
                    help="النص اللي الوش هيقوله")
    ap.add_argument("--voice", default=None, help="صوت edge (افتراضي من config)")
    ap.add_argument("--out", default="face_demo.mp4")
    ap.add_argument("--workdir", default="/tmp/face_demo")
    ap.add_argument("--max-base", type=int, default=512,
                    help="أقصى بُعد لأساس الوش. 512 آمن على 2GB رام، ارفعها لو عندك رام أكتر")
    args = ap.parse_args()

    cfg = config.load()
    if args.voice:
        cfg["voice"]["edge_voice"] = args.voice
    wd = util.ensure_dir(args.workdir)
    t_start = time.time()

    # 1) صوت + توقيتات
    import asyncio
    import edge_tts
    mp3 = f"{wd}/voice.mp3"
    words: list[dict] = []

    async def synth():
        comm = edge_tts.Communicate(args.text, cfg["voice"]["edge_voice"], boundary="WordBoundary")
        with open(mp3, "wb") as f:
            async for ch in comm.stream():
                if ch["type"] == "audio":
                    f.write(ch["data"])
                elif ch["type"] == "WordBoundary":
                    words.append({"w": ch["text"], "start": ch["offset"] / 1e7,
                                  "end": (ch["offset"] + ch["duration"]) / 1e7})

    for attempt in range(4):
        try:
            asyncio.run(synth())
            if os.path.getsize(mp3) > 1000:
                break
        except Exception as exc:  # noqa: BLE001
            print(f"edge-tts retry {attempt + 1}: {str(exc)[:120]}")
            time.sleep(8)
    dur = util.ffprobe_duration(mp3)
    print(f"[1/4] صوت: {dur:.2f}s، {len(words)} كلمة")
    util.ffmpeg(["-y", "-v", "error", "-i", mp3, "-ar", "16000", "-ac", "1", f"{wd}/voice16.wav"])

    # 2) أساس الوش مصغّر (Wav2Lip بيشتغل على 96x96 للبق، فالتصغير مش بيضيّع حاجة)
    is_img = os.path.splitext(args.base)[1].lower() in (".jpg", ".jpeg", ".png", ".webp")
    base_small = f"{wd}/base_small." + ("jpg" if is_img else "mp4")
    if is_img:
        util.ffmpeg(["-y", "-v", "error", "-i", args.base,
                     "-vf", f"scale='min({args.max_base},iw)':-2", base_small])
    else:
        util.ffmpeg(["-y", "-v", "error", "-i", args.base, "-t", f"{dur:.2f}",
                     "-vf", f"scale='min({args.max_base},iw)':-2", "-an", base_small])
    print(f"[2/4] أساس الوش: {base_small}")

    # 3) Wav2Lip
    w2l = config.root_path(cfg["face"]["wav2lip_dir"])
    ckpt = config.root_path(cfg["face"]["checkpoint"])
    if not os.path.exists(os.path.join(w2l, "inference.py")):
        raise SystemExit("Wav2Lip مش متظبط - شغّل: python tools/setup_wav2lip.py")
    head = f"{wd}/head.mp4"
    cmd = [sys.executable, "inference.py", "--checkpoint_path", ckpt, "--face", base_small,
           "--audio", f"{wd}/voice16.wav", "--outfile", head, "--pads", "0", "10", "0", "0",
           "--resize_factor", "1", "--nosmooth", "--wav2lip_batch_size", "4"]
    if is_img:
        cmd += ["--static", "True"]
    t0 = time.time()
    cp = subprocess.run(cmd, cwd=w2l, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    took = time.time() - t0
    if cp.returncode != 0 or not os.path.exists(head):
        print((cp.stdout or b"").decode("utf-8", "replace")[-1200:])
        raise SystemExit("Wav2Lip فشل")
    print(f"[3/4] Wav2Lip: {took:.0f} ثانية لـ {dur:.1f} ثانية فيديو ({took / max(dur, .1):.1f}x)")

    # 4) تركيب 1080p: خلفية متدرجة + الوش + ترجمة عربية
    cues = []
    for w in words:
        cues.append({"start": w["start"], "end": w["end"], "text": w["w"], "words": [w]})
    tl = {"sections": [{"kind": "body", "start": 0.0, "end": dur, "heading": args.text[:30],
                        "duration": dur}],
          "cues": cues, "total": dur, "title": args.text[:40], "subtitle": ""}
    ass = tlmod.write_ass(tl, cfg, f"{wd}/demo.ass")
    W, H = (int(x) for x in cfg["output"]["resolution"].split("x"))
    util.ffmpeg(["-y", "-v", "error", "-f", "lavfi", "-i",
                 f"gradients=s={W}x{H}:c0=0x0a0f1c:c1=0x14213d:n=2:speed=0.006:d={dur:.2f}:rate=25",
                 "-i", head, "-filter_complex",
                 f"[1:v]scale=-2:{int(H * 0.92)}:flags=lanczos[h];[0:v][h]overlay=(W-w)/2:(H-h)/2,"
                 f"ass=filename={util.ff_escape_path(ass)}:fontsdir={util.ff_escape_path(tlmod.font_dir(cfg))},"
                 f"format=yuv420p[v]", "-map", "[v]", "-map", "1:a", "-t", f"{dur:.2f}",
                 "-r", "25", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                 "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", args.out])
    print(f"[4/4] الناتج: {args.out} ({os.path.getsize(args.out) / 1e6:.1f} MB) "
          f"في {time.time() - t_start:.0f} ثانية إجمالي")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
