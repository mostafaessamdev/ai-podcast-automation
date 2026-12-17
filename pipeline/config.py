"""Config loading: config.yaml + environment overrides, with sane free-first defaults."""
from __future__ import annotations

import copy
import os

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "output": {
        "workdir": "output",
        "resolution": "1920x1080",
        "fps": 30,
        "preset": "veryfast",     # veryfast أسرع، medium أجود وأبطأ
        "crf": 19,
        "keep_temp": True,
    },
    "episode": {
        "language": "ar-EG",
        "target_minutes": 4,
        "sections": 4,
        "strict_facts": True,
    },
    "llm": {
        "provider": "auto",          # auto | ollama | groq | gemini | openai | pollinations | offline
        "model": "",
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b-instruct",
        "groq_model": "llama-3.3-70b-versatile",
        "gemini_model": "gemini-2.0-flash",
        "openai_base": "https://api.openai.com/v1",
        "openai_model": "gpt-4o-mini",
        "temperature": 0.7,
        "max_tokens": 3000,
        "timeout": 180,
        "api_keys": {"groq": "", "gemini": "", "openai": "", "pollinations": ""},
    },
    "research": {
        "provider": "auto",          # auto | wikipedia | none
        "wikipedia_langs": ["ar", "en"],
        "max_pages": 4,
        "chars_per_page": 3500,
    },
    "voice": {
        "engine": "edge",            # edge | xtts | piper
        "edge_voice": "ar-EG-ShakirNeural",
        "edge_rate": "+0%",
        "edge_pitch": "+0Hz",
        "edge_retries": 4,
        "clone": {
            "sample_path": "",
            "xtts_model": "tts_models/multilingual/multi-dataset/xtts_v2",
            "device": "cpu",
            "speed": 1.0,
            "split_sentences": True,
        },
        "piper": {"exe": "piper", "model": "", "speaker": ""},
    },
    "visuals": {
        "style": "designed",         # designed (مولّد بالكامل) | stock (صور/فيديو)
        "bg_palette": ["0x0a0f1c", "0x14213d", "0x1f3b6e", "0x2b1b3d"],
        "wave_color": "0x3FA9FF",
        "waveform": True,            # شريط موجة حي بيتراقص مع الصوت
        "accent_color": "&H002A8CFF",
        "provider": "auto",          # auto | openverse | pexels | local | generated
        "pexels_key": "",
        "local_dir": "",
        "images_per_section": 3,
        "min_seconds_per_image": 2.5,
        "kenburns": True,
        "transition": "fade",
        "transition_seconds": 0.7,
        "generated_palette": ["0x0f2027", "0x203a43", "0x2c5364", "0x1a1a2e"],
        "credits_card": True,
        "scrim": True,             # طبقة غامقة تحت عشان الترجمة تتقري على أي صورة
    },
    "subtitles": {
        "enabled": True,
        "font_file": "assets/fonts/Cairo-Variable.ttf",
        "font_name": "Cairo",
        "font_size": 54,
        "max_chars_per_line": 30,
        "max_lines": 2,
        "margin_v": 90,
        "primary_color": "&H00FFFFFF",
        "outline_color": "&H00141414",
        "heading_color": "&H002A8CFF",
        "heading_size": 62,
        "bold": True,
        "kinetic_size": 66,
        "kinetic_margin_v": 330,
        "card_size": 104,
    },
    "music": {
        "enabled": True,
        "path": "",
        "gain_db": -22,
        "duck": True,
        "fade_seconds": 3,
    },
    "face": {
        "mode": "none",              # none | wav2lip
        "base_video": "",            # your recorded clip, or a still photo
        "layout": "pip",             # pip (small window over b-roll) | full
        "wav2lip_dir": "tools/Wav2Lip",
        "checkpoint": "tools/Wav2Lip/checkpoints/wav2lip_gan.pth",
        "pads": "0 10 0 0",
        "resize_factor": 1,
        "wav2lip_batch_size": 32,
    },
    "branding": {
        "title": "",
        "channel": "",
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: str | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    candidates = [path] if path else [os.path.join(ROOT, "config.yaml"), os.path.join(ROOT, "config.example.yaml")]
    for cand in candidates:
        if cand and os.path.exists(cand):
            if yaml is None:
                raise SystemExit("pyyaml is missing: pip install pyyaml")
            with open(cand, encoding="utf-8") as f:
                user = yaml.safe_load(f) or {}
            cfg = _deep_merge(cfg, user)
            cfg["_config_path"] = os.path.abspath(cand)
            break
    # environment wins for secrets
    keys = cfg["llm"]["api_keys"]
    for name, env in (("groq", "GROQ_API_KEY"), ("gemini", "GEMINI_API_KEY"),
                      ("openai", "OPENAI_API_KEY"), ("pollinations", "POLLINATIONS_TOKEN")):
        if os.environ.get(env):
            keys[name] = os.environ[env]
    if os.environ.get("PEXELS_API_KEY"):
        cfg["visuals"]["pexels_key"] = os.environ["PEXELS_API_KEY"]
    if os.environ.get("PODCAST_VOICE_SAMPLE"):
        cfg["voice"]["clone"]["sample_path"] = os.environ["PODCAST_VOICE_SAMPLE"]
    if os.environ.get("FFMPEG_BIN"):
        cfg["_ffmpeg"] = os.environ["FFMPEG_BIN"]
    return cfg


def root_path(rel: str) -> str:
    """Resolve a config-relative path against the project root."""
    if not rel:
        return ""
    if os.path.isabs(rel):
        return rel
    return os.path.join(ROOT, rel)
