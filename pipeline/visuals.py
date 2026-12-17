"""Stage 4 - visuals. Free stock media first (Openverse API needs no key, Wikimedia
Commons, optional Pexels key, optional local folder), and a generated cinematic
gradient fallback so the episode always has footage even with no internet."""
from __future__ import annotations

import os
import random
import re

from . import util
from .util import PipelineError, log

ALLOWED_LICENSES = {"cc0", "pdm", "by", "by-sa"}


def gather(script: dict, timeline: dict, research: dict, cfg, workdir: str) -> list[dict]:
    provider = (cfg["visuals"].get("provider") or "auto").lower()
    vdir = util.ensure_dir(f"{workdir}/visuals")
    per = max(1, int(cfg["visuals"]["images_per_section"]))
    used: set[str] = set()
    sections = []

    for i, sec in enumerate(timeline["sections"], start=1):
        query = sec.get("search_terms") or " ".join(research.get("keywords", [])[:3])
        query = _clean_query(query) or "abstract background"
        items: list[dict] = []
        if provider in ("auto", "local"):
            items = _from_local(cfg, i, per, used)
        if not items and provider in ("auto", "openverse"):
            items = _from_openverse(query, per, vdir, i, used)
        if not items and provider in ("auto", "pexels"):
            items = _from_pexels(query, per, vdir, i, used, cfg)
        if len(items) < per:
            filler = _generated(sec, vdir, i, per - len(items), cfg, start=len(items))
            items = items + filler
        sections.append({"index": i, "heading": sec["heading"], "query": query,
                         "duration": sec["duration"], "items": items})
        log(f"visuals {i}: {len(items)} clips for '{query}' ({items[0]['source']})")

    util.write_json(f"{workdir}/visuals.json", sections)
    credits = _credits(sections)
    util.write_text(f"{workdir}/credits.txt", render_credits(credits, research))
    return sections


def _clean_query(q: str) -> str:
    q = re.sub(r"[^\w\s-]", " ", q or "")
    q = re.sub(r"\s+", " ", q).strip()
    return " ".join(q.split()[:6])


# ------------------------------------------------------------------ sources
def _from_openverse(query: str, need: int, vdir: str, idx: int, used: set) -> list[dict]:
    try:
        data = util.http_json("https://api.openverse.org/v1/images/", params={
            "q": query, "page_size": max(8, need * 4), "license": ",".join(sorted(ALLOWED_LICENSES)),
            "mature": "false", "orientation": "landscape",
        }, retries=2, timeout=25)
    except Exception as exc:  # noqa: BLE001
        util.warn(f"openverse lookup failed: {str(exc)[:120]}")
        return []
    items = []
    for res in data.get("results", []):
        if len(items) >= need:
            break
        lic = (res.get("license") or "").lower()
        if lic not in ALLOWED_LICENSES:
            continue
        url = res.get("url")
        if not url or url in used:
            continue
        ext = os.path.splitext(url.split("?")[0])[1].lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp"):
            ext = ".jpg"
        w = int(res.get("width") or 0)
        h = int(res.get("height") or 0)
        if w and h and (w < 1400 or w / max(1, h) > 3.2 or h / max(1, w) > 2.0):
            continue
        dest = f"{vdir}/sec{idx:02d}_{len(items) + 1}{ext}"
        if util.download(url, dest, min_bytes=15000) and _usable_image(dest):
            used.add(url)
            items.append({"path": dest, "kind": "image", "source": "openverse",
                          "title": res.get("title") or query, "creator": res.get("creator") or "",
                          "license": f"{lic.upper()} {res.get('license_version','')}".strip(),
                          "license_url": res.get("license_url") or "",
                          "page": res.get("foreign_landing_url") or ""})
    return items


def _from_pexels(query: str, need: int, vdir: str, idx: int, used: set, cfg) -> list[dict]:
    key = cfg["visuals"].get("pexels_key") or ""
    if not key:
        return []
    try:
        data = util.http_json("https://api.pexels.com/v1/search", params={
            "query": query, "per_page": max(6, need * 3), "orientation": "landscape"},
            headers={"Authorization": key}, retries=2, timeout=25)
    except Exception as exc:  # noqa: BLE001
        util.warn(f"pexels lookup failed: {str(exc)[:120]}")
        return []
    items = []
    for photo in data.get("photos", []):
        if len(items) >= need:
            break
        src = (photo.get("src") or {}).get("large2x") or (photo.get("src") or {}).get("large")
        if not src or src in used:
            continue
        dest = f"{vdir}/sec{idx:02d}_{len(items) + 1}.jpg"
        if util.download(src, dest, min_bytes=15000) and _usable_image(dest):
            used.add(src)
            items.append({"path": dest, "kind": "image", "source": "pexels",
                          "title": photo.get("alt") or query, "creator": photo.get("photographer") or "",
                          "license": "Pexels License", "license_url": "https://www.pexels.com/license/",
                          "page": photo.get("url") or ""})
    return items


def _from_local(cfg, idx: int, need: int, used: set) -> list[dict]:
    from .config import root_path
    folder = root_path(cfg["visuals"].get("local_dir") or "")
    if not folder or not os.path.isdir(folder):
        return []
    exts = {".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov", ".mkv", ".webm"}
    files = sorted(f for f in os.listdir(folder) if os.path.splitext(f)[1].lower() in exts)
    if not files:
        return []
    random.seed(idx * 7919)
    random.shuffle(files)
    items = []
    for name in files:
        if len(items) >= need:
            break
        path = os.path.join(folder, name)
        if path in used:
            continue
        kind = "video" if os.path.splitext(name)[1].lower() in (".mp4", ".mov", ".mkv", ".webm") else "image"
        used.add(path)
        items.append({"path": path, "kind": kind, "source": "local", "title": name,
                      "creator": "", "license": "user-provided", "license_url": "", "page": ""})
    return items


def _generated(sec: dict, vdir: str, idx: int, need: int, cfg, start: int = 0) -> list[dict]:
    """Cinematic gradient plates made by ffmpeg: always available, never licensed."""
    palette = cfg["visuals"].get("generated_palette") or ["0x0f2027", "0x203a43", "0x2c5364", "0x1a1a2e"]
    items = []
    for k in range(need):
        j = start + k
        c0 = palette[(idx + j) % len(palette)]
        c1 = palette[(idx + j + 1) % len(palette)]
        dest = f"{vdir}/sec{idx:02d}_gen{j + 1}.png"
        util.ffmpeg(["-y", "-f", "lavfi",
                     "-i", f"gradients=s=1920x1080:c0={c0}:c1={c1}:x0=0:y0=0:x1=1920:y1=1080:n=2:d=1",
                     "-frames:v", "1", dest])
        items.append({"path": dest, "kind": "image", "source": "generated",
                      "title": sec["heading"], "creator": "generated plate",
                      "license": "generated (no attribution needed)", "license_url": "", "page": ""})
    return items


def _usable_image(path: str) -> bool:
    try:
        exe = os.environ.get("FFPROBE_BIN") or util.which("ffprobe") or "ffprobe"
        cp = util.run([exe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                       "stream=width,height", "-of", "csv=p=0", path])
        w, h = cp.stdout.decode().strip().split(",")[:2]
        return int(w) >= 700 and int(h) >= 500
    except Exception:  # noqa: BLE001
        return False


def _credits(sections: list[dict]) -> list[dict]:
    seen, out = set(), []
    for sec in sections:
        for item in sec["items"]:
            key = (item["title"], item["creator"], item["license"])
            if key in seen or item["source"] == "generated":
                continue
            seen.add(key)
            out.append(item)
    return out


def render_credits(credits: list[dict], research: dict) -> str:
    lines = ["# الشكر والحقوق (Credits)", "", "## الصور والفيديو"]
    if not credits:
        lines.append("- كل الخلفيات مولّدة برمجيًا (ffmpeg gradients) - مفيش حقوق على حد.")
    for c in credits:
        who = f" - {c['creator']}" if c["creator"] else ""
        lines.append(f"- {c['title']}{who} | {c['license']} | {c['page'] or c['path']}")
    lines += ["", "## المصادر المكتوبة"]
    for src in research.get("sources", []):
        lines.append(f"- [{src['id']}] {src['title']} - {src['url']} ({src.get('license','')})")
    lines += ["", "## الموسيقى", "- موسيقى مولّدة برمجيًا (ffmpeg) - مجانية بالكامل.",
              "", "ملاحظة: صور Openverse بترخيص CC0/PDM/CC-BY. لو الترخيص CC-BY لازم اسم المؤلف يفضل مذكور هنا."]
    return "\n".join(lines)


def short_credit_lines(credits: list[dict]) -> list[str]:
    out = []
    for c in credits[:3]:
        who = f" - {c['creator']}" if c["creator"] else ""
        out.append(f"{c['title'][:40]}{who} / {c['license']}")
    if len(credits) > 3:
        out.append(f"+{len(credits) - 3} صور تانية في ملف credits.txt")
    return out
