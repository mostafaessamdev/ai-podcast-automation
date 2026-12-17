"""tools/doctor.py - هل الجهاز جاهز؟ بيشيك على كل حاجة المشروع محتاجها ويقولك
إيه الناقص وإزاي تجيبه. شغّله الأول قبل أي حلقة:

    python tools/doctor.py
"""
from __future__ import annotations

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import config, face, llm, util  # noqa: E402

OK, WARN, BAD = "[OK]  ", "[!!]  ", "[XX]  "


def line(status: str, title: str, detail: str = "") -> None:
    print(f"{status}{title}" + (f"  ->  {detail}" if detail else ""))


def main() -> int:
    cfg = config.load()
    problems = 0
    print("=" * 70)
    print("  AI Podcast Studio - فحص الجهاز")
    print("=" * 70)

    # python
    v = sys.version_info
    if v >= (3, 9):
        line(OK, "Python", f"{v.major}.{v.minor}.{v.micro}")
    else:
        problems += 1
        line(BAD, "Python", "محتاج 3.9 أو أحدث - نزّل من python.org وفعّل Add to PATH")

    # ffmpeg
    ff = shutil.which("ffmpeg")
    if not ff:
        problems += 1
        line(BAD, "ffmpeg", "مش موجود في PATH - winget install Gyan.FFmpeg وبعدها اقفل وافتح الترمنال")
    else:
        try:
            cp = util.run([ff, "-version"])
            ver = (cp.stdout or b"").decode().splitlines()[0]
            has_ass = "libass" in ver or "enable-libass" in ver
            line(OK if has_ass else WARN, "ffmpeg", ver[:60])
            if not has_ass:
                line(WARN, "libass", "نسخة ffmpeg دي مش فيها libass - الترجمة المحروقة مش هتشتغل")
        except Exception as exc:  # noqa: BLE001
            problems += 1
            line(BAD, "ffmpeg", str(exc)[:80])

    # font
    font = config.root_path(cfg["subtitles"]["font_file"])
    if os.path.exists(font):
        line(OK, "الخط العربي", os.path.basename(font))
    else:
        problems += 1
        line(BAD, "الخط العربي", "ناقص - شغّل: python tools/fetch_font.py")

    # libs
    for mod, hint in (("yaml", "pip install pyyaml"), ("requests", "pip install requests"),
                      ("edge_tts", "pip install edge-tts")):
        try:
            __import__(mod)
            line(OK, f"مكتبة {mod}")
        except ImportError:
            problems += 1
            line(BAD, f"مكتبة {mod}", hint)

    # network + sources
    try:
        util.http_json("https://ar.wikipedia.org/w/api.php",
                       params={"action": "query", "list": "search", "srsearch": "مصر", "format": "json"}, retries=1, timeout=8)
        line(OK, "ويكيبيديا", "متاحة")
    except Exception as exc:  # noqa: BLE001
        line(WARN, "ويكيبيديا", f"مش متاحة ({str(exc)[:60]}) - البحث هيبقى فاضي")

    # llm
    provider = llm.resolve_provider(cfg)
    if provider == "offline":
        line(WARN, "كاتب السكريبت", "مفيش LLM - هيكتب بـ offline writer (سكريبت أبسط بس موثق)")
        print("        عشان تكتب أفضل: نزّل Ollama (ollama.com) وشغّل: ollama pull qwen2.5:7b-instruct")
    else:
        line(OK, "كاتب السكريبت", provider)

    # voice
    engine = cfg["voice"]["engine"]
    if engine == "edge":
        try:
            import edge_tts  # noqa: F401
            line(OK, "الصوت", f"edge-tts / {cfg['voice']['edge_voice']}")
        except ImportError:
            problems += 1
            line(BAD, "الصوت", "pip install edge-tts")
    elif engine == "xtts":
        sample = config.root_path(cfg["voice"]["clone"].get("sample_path", ""))
        try:
            import TTS  # noqa: F401
            line(OK, "الصوت", "coqui XTTS مثبت")
        except ImportError:
            line(BAD, "الصوت", "pip install -r requirements-clone.txt")
        if sample and os.path.exists(sample):
            dur = util.ffprobe_duration(sample)
            line(OK, "عينة الصوت", f"{os.path.basename(sample)} - {dur:.0f} ثانية")
            if dur < 20:
                line(WARN, "عينة الصوت", "أقل من 20 ثانية - الجودة هتقل، الأفضل دقيقتين")
        else:
            line(WARN, "عينة الصوت", "مش موجودة - سجّل عينة وحط مسارها في config.yaml")

    # visuals
    try:
        util.http_json("https://api.openverse.org/v1/images/", params={"q": "test", "page_size": 1},
                       retries=1, timeout=10)
        line(OK, "مصادر الصور", "Openverse متاح (مجاني بدون مفتاح)")
    except Exception as exc:  # noqa: BLE001
        line(WARN, "مصادر الصور", f"Openverse مش متاح ({str(exc)[:50]}) - هيستخدم خلفيات مولّدة")

    # disk
    try:
        free_gb = shutil.disk_usage(config.root_path(cfg["output"]["workdir"]) if os.path.isdir(
            config.root_path(cfg["output"]["workdir"])) else os.getcwd()).free / 1e9
        line(OK if free_gb > 5 else WARN, "مساحة القرص", f"{free_gb:.1f} GB فاضية")
    except Exception:  # noqa: BLE001
        pass

    # face stage
    fp = face.preflight(cfg)
    if fp["mode"] == "none":
        line(OK, "الوش", "مقفول (mode: none) - الحلقة هتطلع b-roll")
    elif fp["ready"]:
        line(OK, "الوش", f"Wav2Lip جاهز - {fp['cpu_count']} أنوية CPU")
    else:
        line(WARN, "الوش", "مش جاهز - شغّل: python tools/setup_wav2lip.py")

    print("-" * 70)
    if problems:
        print(f"  فيه {problems} حاجة لازم تتظبط قبل التشغيل.")
    else:
        print("  كله تمام. شغّل: python podcast.py \"موضوع الحلقة\"")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
