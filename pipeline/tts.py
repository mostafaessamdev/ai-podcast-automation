"""Stage 3 - voice. Three engines behind one interface:
  edge  : Microsoft Edge neural TTS (free, no key, needs internet) + real word timings
  xtts  : Coqui XTTS-v2 zero-shot voice cloning from a sample WAV (local, CPU ok, slow)
  piper : offline local neural TTS (no internet at all, needs a downloaded voice model)
Each section is synthesised separately so section timings are exact."""
from __future__ import annotations

import asyncio
import os

from . import util
from .config import root_path
from .util import PipelineError, log


def synthesize_sections(script: dict, cfg, workdir: str) -> list[dict]:
    engine = (cfg["voice"].get("engine") or "edge").lower()
    audio_dir = util.ensure_dir(f"{workdir}/audio")
    results = []
    for i, sec in enumerate(script["sections"], start=1):
        text = sec["text"].strip()
        if not text:
            continue
        out = f"{audio_dir}/sec{i:02d}.mp3" if engine == "edge" else f"{audio_dir}/sec{i:02d}.wav"
        log(f"TTS {engine}: section {i}/{len(script['sections'])} ({util.word_count(text)} words)")
        if engine == "edge":
            words = _edge(text, out, cfg)
        elif engine == "xtts":
            words = _xtts(text, out, cfg)
        elif engine == "piper":
            words = _piper(text, out, cfg)
        else:
            raise PipelineError(f"unknown voice engine '{engine}' (edge|xtts|piper)")
        dur = util.ffprobe_duration(out)
        if not words:
            words = estimate_words(text, dur)
        results.append({"index": i, "kind": sec["kind"], "heading": sec["heading"],
                        "text": text, "audio": out, "duration": dur, "words": words,
                        "engine": engine})
        log(f"  -> {dur:.1f}s, {len(words)} word timings")
    if not results:
        raise PipelineError("no audio was produced - script is empty?")
    util.write_json(f"{workdir}/voice.json", results)
    total = sum(r["duration"] for r in results)
    log(f"voice: {len(results)} sections, {total:.1f}s total, engine={engine}")
    return results


# ------------------------------------------------------------------ edge-tts
def _edge(text: str, out_path: str, cfg) -> list[dict]:
    import edge_tts

    voice = cfg["voice"]["edge_voice"]
    rate = cfg["voice"].get("edge_rate") or "+0%"
    pitch = cfg["voice"].get("edge_pitch") or "+0Hz"
    retries = int(cfg["voice"].get("edge_retries", 4))
    last = None
    for attempt in range(retries):
        try:
            words = asyncio.run(_edge_stream(text, out_path, voice, rate, pitch))
            if os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
                return words
            last = "empty audio file"
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:200]
        import time
        time.sleep(2 + attempt * 3)
        log(f"  edge-tts retry {attempt + 1}/{retries} ({last})")
    raise PipelineError(f"edge-tts failed after {retries} attempts: {last}")


async def _edge_stream(text: str, out_path: str, voice: str, rate: str, pitch: str) -> list[dict]:
    import edge_tts

    comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    words = []
    with open(out_path, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append({"w": chunk["text"],
                              "start": chunk["offset"] / 1e7,
                              "end": (chunk["offset"] + chunk["duration"]) / 1e7})
    return words


# ------------------------------------------------------------------ XTTS clone
def _xtts(text: str, out_path: str, cfg) -> list[dict]:
    sample = cfg["voice"]["clone"].get("sample_path") or ""
    sample = root_path(sample)
    if not sample or not os.path.exists(sample):
        raise PipelineError("voice.clone.sample_path is not set or the file is missing - "
                            "record 2-3 minutes of clean speech first")
    try:
        from TTS.api import TTS  # coqui-tts
    except ImportError as exc:
        raise PipelineError("coqui-tts is not installed: pip install -r requirements-clone.txt") from exc

    model_name = cfg["voice"]["clone"]["xtts_model"]
    device = cfg["voice"]["clone"].get("device", "cpu")
    speed = float(cfg["voice"]["clone"].get("speed", 1.0))
    log(f"  loading XTTS ({model_name}) on {device}; first run downloads ~1.9 GB")
    tts = TTS(model_name).to(device)
    chunks = _split_for_clone(text) if cfg["voice"]["clone"].get("split_sentences", True) else [text]
    parts, offset = [], 0.0
    tmp_dir = os.path.dirname(out_path)
    for i, chunk in enumerate(chunks):
        part = f"{tmp_dir}/_xtts_{os.path.basename(out_path)}_{i}.wav"
        tts.tts_to_file(text=chunk, speaker_wav=sample, language="ar", file_path=part, speed=speed)
        parts.append(part)
    _concat_audio(parts, out_path)
    for p in parts:
        try:
            os.remove(p)
        except OSError:
            pass
    return []  # XTTS gives no word timings; caller estimates or whisper aligns


def _split_for_clone(text: str, limit: int = 220) -> list[str]:
    out, cur = [], ""
    for sent in util.sentences(text):
        if len(cur) + len(sent) + 1 <= limit:
            cur = (cur + " " + sent).strip()
        else:
            if cur:
                out.append(cur)
            cur = sent if len(sent) <= limit else sent[:limit]
    if cur:
        out.append(cur)
    return out or [text[:limit]]


def _concat_audio(parts: list[str], out_path: str) -> None:
    listfile = os.path.join(os.path.dirname(out_path), "_concat.txt")
    with open(listfile, "w", encoding="utf-8") as f:
        for p in parts:
            f.write(f"file '{os.path.abspath(p).replace(chr(92), '/')}'\n")
    util.ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", listfile,
                 "-ar", "44100", "-ac", "1", out_path])
    os.remove(listfile)


# ------------------------------------------------------------------ piper
def _piper(text: str, out_path: str, cfg) -> list[dict]:
    exe = cfg["voice"]["piper"].get("exe") or "piper"
    model = cfg["voice"]["piper"].get("model") or ""
    model = root_path(model)
    if not model or not os.path.exists(model):
        raise PipelineError("voice.piper.model is not set - download an Arabic piper voice first")
    cmd = [exe, "--model", model, "--output_file", out_path]
    if cfg["voice"]["piper"].get("speaker"):
        cmd += ["--speaker", str(cfg["voice"]["piper"]["speaker"])]
    import subprocess
    cp = subprocess.run(cmd, input=text.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if cp.returncode != 0:
        raise PipelineError("piper failed: " + cp.stderr.decode("utf-8", "replace")[-300:])
    return []


# ------------------------------------------------------------------ fallback timing
def estimate_words(text: str, duration: float) -> list[dict]:
    """Proportional word timing when the engine gives none (XTTS/piper without ASR)."""
    words = [w for w in text.split() if w]
    if not words:
        return []
    weights = [max(2, len(w)) for w in words]
    total = sum(weights)
    out, t = [], 0.0
    for w, wt in zip(words, weights):
        d = duration * wt / total
        out.append({"w": w, "start": round(t, 3), "end": round(t + d, 3), "estimated": True})
        t += d
    return out
