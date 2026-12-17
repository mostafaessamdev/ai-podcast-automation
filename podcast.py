"""AI Podcast Studio - one command, topic in, finished MP4 out.

    python podcast.py "الموضوع بتاع الحلقة"

Stages: research -> script -> voice -> timeline/subtitles -> visuals -> music
        -> (optional face/lip-sync) -> assembly -> verify

Every stage writes its result into the episode folder, so a long render can be
resumed or run stage by stage:
    python podcast.py "الموضوع" --to script        # وقف بعد السكريبت
    python podcast.py "الموضوع" --out output/x --from voice
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import traceback

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

from pipeline import (assemble, config, face, music, research, script_writer,
                      timeline as timeline_mod, tts, util, visuals)

STAGES = ["research", "script", "voice", "timeline", "visuals", "music", "face", "assemble"]


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="podcast.py", description="حوّل موضوع لحلقة بودكاست MP4 كاملة")
    p.add_argument("topic", nargs="*", help="موضوع الحلقة (بين علامات تنصيص)")
    p.add_argument("--config", default=None, help="مسار ملف إعدادات تاني")
    p.add_argument("--minutes", type=float, help="مدة الحلقة بالدقايق (افتراضي 4)")
    p.add_argument("--sections", type=int, help="عدد الفقرات")
    p.add_argument("--engine", choices=["edge", "xtts", "piper"], help="محرك الصوت")
    p.add_argument("--voice", help="اسم صوت edge مثل ar-EG-ShakirNeural")
    p.add_argument("--sample", help="مسار عينة صوتك لاستنساخ الصوت")
    p.add_argument("--images", type=int, help="عدد الصور لكل فقرة")
    p.add_argument("--visuals", choices=["auto", "openverse", "pexels", "local", "generated"])
    p.add_argument("--face", choices=["none", "wav2lip"], help="مرحلة الوش / lip-sync")
    p.add_argument("--base-video", help="فيديو أو صورة وشك الأساسية")
    p.add_argument("--layout", choices=["full", "pip"])
    p.add_argument("--out", help="مجلد الحلقة (افتراضي output/<slug>-<timestamp>)")
    p.add_argument("--from", dest="from_stage", choices=STAGES, help="ابدأ من مرحلة معينة (بعد ما تكون اتعملت)")
    p.add_argument("--to", dest="to_stage", choices=STAGES, help="وقّف بعد مرحلة معينة")
    p.add_argument("--force", action="store_true", help="أعد تنفيذ المراحل حتى لو نتايجها موجودة")
    p.add_argument("--script-only", action="store_true", help="اختصار لـ --to script")
    p.add_argument("--preset", help="سرعة الترميز: ultrafast | veryfast | medium (أجود)")
    p.add_argument("--crf", type=int, help="جودة الصورة (18-23، أقل = أجود)")
    p.add_argument("--no-music", action="store_true")
    p.add_argument("--no-subs", action="store_true")
    return p.parse_args(argv)


def apply_overrides(cfg, args) -> dict:
    if args.minutes:
        cfg["episode"]["target_minutes"] = args.minutes
    if args.sections:
        cfg["episode"]["sections"] = args.sections
    if args.engine:
        cfg["voice"]["engine"] = args.engine
    if args.voice:
        cfg["voice"]["edge_voice"] = args.voice
    if args.sample:
        cfg["voice"]["clone"]["sample_path"] = args.sample
    if args.images:
        cfg["visuals"]["images_per_section"] = args.images
    if args.visuals:
        cfg["visuals"]["provider"] = args.visuals
    if args.face:
        cfg["face"]["mode"] = args.face
    if args.base_video:
        cfg["face"]["base_video"] = args.base_video
    if args.layout:
        cfg["face"]["layout"] = args.layout
    if args.preset:
        cfg["output"]["preset"] = args.preset
    if args.crf:
        cfg["output"]["crf"] = args.crf
    if args.no_music:
        cfg["music"]["enabled"] = False
    if args.no_subs:
        cfg["subtitles"]["enabled"] = False
    return cfg


def make_workdir(topic: str, out: str | None) -> str:
    if out:
        return util.ensure_dir(os.path.abspath(out))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    base = config.root_path(config.load()["output"]["workdir"])
    return util.ensure_dir(os.path.join(base, f"{util.slug(topic)}-{stamp}"))


def _partial(workdir: str, topic: str, stage: str, **extra) -> dict:
    data = {"topic": topic, "workdir": workdir, "stopped_after": stage, **extra}
    util.write_json(f"{workdir}/episode.partial.json", data)
    util.banner(f"وقفت بعد مرحلة: {stage}")
    print(f"  مجلد الحلقة: {workdir}")
    return data


def _load(path: str):
    return util.read_json(path) if os.path.exists(path) else None


def run(topic: str, args) -> dict:
    cfg = apply_overrides(config.load(args.config), args)
    workdir = make_workdir(topic, args.out)
    start_i = STAGES.index(args.from_stage) if args.from_stage else 0
    end_i = STAGES.index(args.to_stage) if args.to_stage else len(STAGES) - 1
    if args.script_only:
        end_i = STAGES.index("script")
    todo = STAGES[start_i:end_i + 1]
    util.banner(f"AI Podcast Studio - {topic}")
    util.log(f"episode folder: {workdir}")
    util.log(f"stages: {' -> '.join(todo)}")

    def finished(stage: str) -> bool:
        return STAGES.index(stage) >= end_i

    res = script = tl = vis = None
    voice_sections = []
    voice_wav = face_video = music_path = None
    ass_path = f"{workdir}/captions.ass"

    if "research" in todo:
        util.banner("1/8  بحث ومصادر")
        res = research.collect(topic, cfg, workdir)
    else:
        res = _load(f"{workdir}/research.json")
    if res is None:
        raise util.PipelineError("research.json مش موجود - ابدأ من --from research")
    if finished("research"):
        return _partial(workdir, topic, "research", sources=len(res.get("sources", [])))

    if "script" in todo:
        util.banner("2/8  كتابة السكريبت")
        script = script_writer.write(topic, res, cfg, workdir)
    else:
        script = _load(f"{workdir}/script.json")
    if script is None:
        raise util.PipelineError("script.json مش موجود - ابدأ من --from script")
    if finished("script"):
        return _partial(workdir, topic, "script", title=script.get("title"),
                        words=script.get("word_count"), writer=script.get("provider"))

    if "voice" in todo:
        util.banner("3/8  توليد الصوت")
        voice_sections = tts.synthesize_sections(script, cfg, workdir)
    else:
        voice_sections = _load(f"{workdir}/voice.json") or []
    if not voice_sections:
        raise util.PipelineError("voice.json مش موجود - ابدأ من --from voice")
    if finished("voice"):
        return _partial(workdir, topic, "voice", sections=len(voice_sections),
                        seconds=round(sum(s["duration"] for s in voice_sections), 1))

    util.banner("4/8  التوقيتات والترجمة")
    tl = timeline_mod.build(voice_sections, script, cfg)
    credits_for_ass = []
    ass_path = timeline_mod.write_ass(tl, cfg, ass_path, credits=credits_for_ass)
    timeline_mod.write_srt(tl, f"{workdir}/subtitles.srt")
    timeline_mod.write_transcript(tl, script, f"{workdir}/transcript.md")

    if "visuals" in todo:
        util.banner("5/8  الصور والمشاهد")
        vis = visuals.gather(script, tl, res, cfg, workdir)
    else:
        vis = _load(f"{workdir}/visuals.json")
    if not vis:
        raise util.PipelineError("visuals.json مش موجود - ابدأ من --from visuals")
    if finished("visuals"):
        return _partial(workdir, topic, "visuals",
                        clips=sum(len(v["items"]) for v in vis), total=round(tl["total"], 1))
    credits = visuals._credits(vis)
    if credits:
        timeline_mod.write_ass(tl, cfg, ass_path, credits=visuals.short_credit_lines(credits))

    util.banner("6/8  الموسيقى")
    music_path = music.make(tl["total"], cfg, workdir)

    util.banner("7/8  الصوت المجمّع" + (" + الوش" if cfg["face"]["mode"] != "none" else ""))
    voice_wav = assemble.concat_voice(voice_sections, tl, cfg, workdir)
    if cfg["face"]["mode"] != "none":
        face_video = face.build(voice_wav, tl, cfg, workdir)

    if finished("face"):
        return _partial(workdir, topic, "face", face_video=face_video or "",
                        voice_wav=voice_wav, seconds=round(tl["total"], 1))

    util.banner("8/8  المونتاج النهائي")
    clips = []
    n_sec = len(tl["sections"])
    for i, (sec, section_vis) in enumerate(zip(tl["sections"], vis), start=1):
        clip = f"{workdir}/clips/sec{i:02d}.mp4"
        if os.path.exists(clip) and not args.force:
            clips.append(clip)
            continue
        ass_slice = f"{workdir}/clips/sec{i:02d}.ass"
        timeline_mod.write_ass(tl, cfg, ass_slice,
                               credits=(credits if (credits and i == n_sec) else None),
                               window=(sec["start"], sec["end"]))
        clips.append(assemble.build_section_clip(sec, section_vis, cfg, workdir, i,
                                                ass_slice, face_video))
    silent = assemble.concat_video(clips, workdir)
    cfg["_voice_gain"] = assemble.measure_gain(voice_wav)
    cfg["_title"] = script.get("title", "")
    final = assemble.mux(silent, voice_wav, music_path, cfg, workdir)
    report = assemble.verify(final, tl, cfg)
    cover = assemble.cover(final, workdir)

    manifest = {
        "topic": topic,
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "title": script.get("title"),
        "writer": script.get("provider"),
        "voice_engine": cfg["voice"]["engine"],
        "face_mode": cfg["face"]["mode"],
        "sources": [{"id": s["id"], "title": s["title"], "url": s["url"]} for s in res["sources"]],
        "factcheck": script.get("factcheck", {}),
        "video": report,
        "files": {
            "episode": final, "cover": cover, "voice": voice_wav, "music": music_path,
            "captions_ass": ass_path, "subtitles_srt": f"{workdir}/subtitles.srt",
            "script_md": f"{workdir}/script.md", "script_json": f"{workdir}/script.json",
            "research_md": f"{workdir}/research.md", "credits": f"{workdir}/credits.txt",
            "transcript": f"{workdir}/transcript.md", "face_video": face_video or "",
        },
    }
    util.write_json(f"{workdir}/episode.json", manifest)

    util.banner("تم")
    print(f"  الملف: {final}")
    print(f"  المدة: {report['duration_seconds']} ثانية | الحجم: {report['size_mb']} ميجا | "
          f"{report['video']['width']}x{report['video']['height']} @ {report['video']['fps']}fps")
    print(f"  السكريبت: {workdir}/script.md")
    print(f"  المصادر: {workdir}/research.md")
    print(f"  ملف الحلقة كامل: {workdir}/episode.json")
    return manifest


def main(argv=None) -> int:
    args = parse_args(argv)
    cfg_probe = config.load(args.config)
    topic = " ".join(args.topic).strip() or (cfg_probe.get("branding", {}).get("title") or "").strip()
    if not topic:
        print('اكتب الموضوع: python podcast.py "الموضوع بتاع الحلقة"')
        return 2
    try:
        run(topic, args)
        return 0
    except Exception as exc:  # noqa: BLE001
        util.banner("فشل")
        print(f"  {type(exc).__name__}: {exc}")
        if os.environ.get("PODCAST_DEBUG"):
            traceback.print_exc()
        else:
            print("  (شغّل بـ PODCAST_DEBUG=1 لتفاصيل أكتر)")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
