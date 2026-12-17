"""Small helpers shared by every stage: shell, ffmpeg, http, text, logging."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata

START = time.time()
_STAGE = ["start"]


def log(msg: str, stage: str | None = None) -> None:
    if stage:
        _STAGE[0] = stage
    t = time.time() - START
    print(f"[{t:7.1f}s] [{_STAGE[0]:<9}] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[warn] {msg}", flush=True)


class PipelineError(RuntimeError):
    pass


# ---------------------------------------------------------------- shell / ffmpeg
def run(cmd: list[str], quiet: bool = True, check: bool = True, timeout: int | None = None) -> subprocess.CompletedProcess:
    """Run a command. On failure raise PipelineError with the tail of stderr."""
    if quiet:
        cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    else:
        cp = subprocess.run(cmd, timeout=timeout)
    if check and cp.returncode != 0:
        err = (cp.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        tail = "\n".join(err[-12:])
        raise PipelineError(f"command failed ({cp.returncode}): {' '.join(str(c) for c in cmd[:6])} ...\n{tail}")
    return cp


def which(name: str) -> str | None:
    return shutil.which(name)


def ffmpeg(args: list[str], timeout: int | None = None) -> None:
    exe = os.environ.get("FFMPEG_BIN") or which("ffmpeg") or "ffmpeg"
    run([exe] + args, timeout=timeout)


def ffprobe_duration(path: str) -> float:
    exe = os.environ.get("FFPROBE_BIN") or which("ffprobe") or "ffprobe"
    cp = run([exe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path])
    raw = cp.stdout.decode().strip().splitlines()[0]
    return float(raw)


def ff_escape_path(path: str) -> str:
    """Make a path safe inside an ffmpeg filter argument (Windows drive colons, quotes)."""
    p = os.path.abspath(path).replace("\\", "/")
    p = p.replace(":", "\\:").replace("'", "\\'")
    return p


# ---------------------------------------------------------------- files
def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def read_json(path: str, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# ---------------------------------------------------------------- text
ARABIC_RE = re.compile(r"[\u0600-\u06FF]")


def has_arabic(text: str) -> bool:
    return bool(ARABIC_RE.search(text or ""))


def slug(text: str, fallback: str = "episode") -> str:
    s = (text or "").strip()
    s = re.sub(r"[^\w\u0600-\u06FF\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s+", "-", s).strip("-")
    s = s[:60]
    if not s:
        return fallback
    return s


def clean_for_speech(text: str) -> str:
    """Strip markdown/emoji/URLs so the TTS reads clean Arabic prose."""
    t = text or ""
    t = re.sub(r"```.*?```", " ", t, flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"[*_#>`|]+", " ", t)
    t = re.sub(r"^\s*[-•]\s*", "", t, flags=re.M)
    t = re.sub(r"\[S\d+\]", " ", t)
    out = []
    for ch in t:
        if unicodedata.category(ch) in ("So", "Cs", "Co", "Cn"):
            continue
        out.append(ch)
    t = "".join(out)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{2,}", "\n", t)
    return t.strip()


SENT_SPLIT = re.compile(r"(?<=[.!?؟…])\s+")


def sentences(text: str) -> list[str]:
    parts = [p.strip() for p in SENT_SPLIT.split(text or "") if p.strip()]
    return parts


def word_count(text: str) -> int:
    return len([w for w in re.split(r"\s+", (text or "").strip()) if w])


def truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", "؟ ", "! ", "\n"):
        i = cut.rfind(sep)
        if i > limit * 0.6:
            return cut[: i + 1].strip()
    return cut.strip() + "…"


# ---------------------------------------------------------------- http
def http_json(url: str, params: dict | None = None, headers: dict | None = None,
              retries: int = 3, timeout: int = 30, data=None, method: str | None = None):
    import requests

    h = {"User-Agent": "ai-podcast-studio/1.0 (+https://github.com/mostafaessamdev)"}
    if headers:
        h.update(headers)
    last = None
    for attempt in range(retries):
        try:
            if data is not None:
                r = requests.post(url, params=params, headers=h, json=data, timeout=timeout)
            else:
                r = requests.request(method or "GET", url, params=params, headers=h, timeout=timeout)
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                time.sleep(2 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
            time.sleep(1.5 * (attempt + 1))
    raise PipelineError(f"request failed: {url} ({last})")


def download(url: str, dest: str, timeout: int = 60, min_bytes: int = 2000) -> bool:
    import requests

    try:
        with requests.get(url, stream=True, timeout=timeout,
                          headers={"User-Agent": "ai-podcast-studio/1.0"}) as r:
            r.raise_for_status()
            ctype = r.headers.get("Content-Type", "")
            if not ctype.startswith(("image/", "video/", "audio/")):
                return False
            n = 0
            with open(dest, "wb") as f:
                for chunk in r.iter_content(65536):
                    f.write(chunk)
                    n += len(chunk)
                    if n > 40 * 1024 * 1024:
                        break
        if n < min_bytes:
            os.path.exists(dest) and os.remove(dest)
            return False
        return True
    except Exception:  # noqa: BLE001
        if os.path.exists(dest):
            try:
                os.remove(dest)
            except OSError:
                pass
        return False


def banner(title: str) -> None:
    print("\n" + "=" * 68)
    print(f"  {title}")
    print("=" * 68, flush=True)
