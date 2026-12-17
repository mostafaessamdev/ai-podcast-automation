"""Stage 1 - research. Free, keyless sources: Wikipedia API (ar + en), optional
DuckDuckGo (ddgs package), optional page text via trafilatura. Every fact the
script writer is allowed to use must appear here with a source id."""
from __future__ import annotations

import re

from . import util
from .util import PipelineError, log


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    text = text.replace("&quot;", '"').replace("&amp;", "&").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", text).strip()


def wikipedia_search(query: str, lang: str, limit: int = 3) -> list[dict]:
    api = f"https://{lang}.wikipedia.org/w/api.php"
    data = util.http_json(api, params={
        "action": "query", "list": "search", "srsearch": query, "format": "json",
        "srlimit": limit, "srprop": "snippet|wordcount",
    })
    out = []
    for item in data.get("query", {}).get("search", []):
        out.append({"title": item["title"], "lang": lang,
                    "snippet": _strip_html(item.get("snippet", "")),
                    "wordcount": item.get("wordcount", 0)})
    return out


MEDIA_TITLE_RE = re.compile(r"\((مسلسل|فيلم|رواية|ألبوم|لعبة|مسرحية|قصة قصيرة|أغنية|برنامج)"
                            r"|(film|album|novel|song|TV series|video game|miniseries)", re.I)

JUNK_MARKERS = ["\nمراجع", "\nالمصادر", "\nوصلات خارجية", "\nانظر أيضا", "\nاقرأ أيضا",
                "\nExternal links", "\nReferences", "\nSee also", "\nFurther reading",
                "\nمصادر خارجية", "\nملاحظات"]


def clean_extract(text: str) -> str:
    """Cut the bibliography/tail sections Wikipedia appends, and obvious list noise."""
    text = text or ""
    cut = len(text)
    for marker in JUNK_MARKERS:
        i = text.find(marker)
        if i != -1:
            cut = min(cut, i)
    text = text[:cut]
    lines = []
    for line in text.splitlines():
        t = line.strip()
        if not t:
            continue
        if t.startswith("==") or t.startswith("--"):
            continue
        lines.append(t)
    return "\n".join(lines).strip()


def _norm_ar(text: str) -> str:
    t = re.sub(r"[\u064B-\u065F\u0670]", "", text or "")   # حركات
    t = re.sub(r"[إأآا]", "ا", t)
    t = re.sub(r"\bال", "", t)
    t = re.sub(r"[^\w\s\u0600-\u06FF]", " ", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def wikipedia_extract(title: str, lang: str, max_chars: int, intro_only: bool = False) -> dict | None:
    api = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query", "prop": "extracts", "explaintext": 1,
        "titles": title, "format": "json", "redirects": 1, "exsectionformat": "plain",
    }
    if intro_only:
        params["exintro"] = 1
    data = util.http_json(api, params=params)
    pages = data.get("query", {}).get("pages", {})
    for _, page in pages.items():
        text = clean_extract((page.get("extract") or "").strip())
        if len(text) < 120:
            continue
        url = f"https://{lang}.wikipedia.org/wiki/" + page.get("title", title).replace(" ", "_")
        return {"title": page.get("title", title), "url": url, "lang": lang,
                "text": util.truncate(text, max_chars), "license": "CC BY-SA 4.0 (Wikipedia)"}
    return None


def english_title(title: str, lang: str) -> str | None:
    """English Wikipedia title for an article in another language - gives stock-image
    search usable English keywords for an Arabic topic."""
    try:
        data = util.http_json(f"https://{lang}.wikipedia.org/w/api.php", params={
            "action": "query", "titles": title, "prop": "langlinks", "lllang": "en",
            "format": "json", "redirects": 1})
        for _, page in data.get("query", {}).get("pages", {}).items():
            links = page.get("langlinks") or []
            if links:
                return links[0].get("*")
    except Exception:  # noqa: BLE001
        return None
    return None


def duckduckgo(query: str, limit: int = 5) -> list[dict]:
    """Optional: needs `pip install ddgs` (free, no key)."""
    try:
        try:
            from ddgs import DDGS  # new package name
        except ImportError:
            from duckduckgo_search import DDGS  # older name
    except ImportError:
        return []
    out = []
    try:
        with DDGS() as ddgs:
            for hit in ddgs.text(query, max_results=limit):
                out.append({"title": hit.get("title", ""), "url": hit.get("href", ""),
                            "text": hit.get("body", ""), "lang": "web",
                            "license": "web snippet"})
    except Exception as exc:  # noqa: BLE001
        util.warn(f"DuckDuckGo lookup skipped: {str(exc)[:120]}")
    return out


def collect(topic: str, cfg, workdir: str) -> dict:
    """Return {'topic', 'sources':[{id,title,url,text,license,lang}], 'keywords':[...]}"""
    provider = (cfg["research"].get("provider") or "auto").lower()
    sources: list[dict] = []
    if provider != "none":
        langs = cfg["research"]["wikipedia_langs"]
        per_lang = max(1, cfg["research"]["max_pages"] // max(1, len(langs)))
        for lang in langs:
            try:
                hits = wikipedia_search(topic, lang, limit=per_lang + 1)
            except Exception as exc:  # noqa: BLE001
                util.warn(f"wikipedia({lang}) search failed: {str(exc)[:120]}")
                continue
            log(f"wikipedia({lang}): {len(hits)} hits for '{topic}'")
            topic_norm = _norm_ar(topic) if lang == "ar" else topic.lower()
            hits.sort(key=lambda h: (0 if topic_norm in (_norm_ar(h["title"]) if lang == "ar" else h["title"].lower()) else 1,
                                     -int(h.get("wordcount") or 0)))
            kept = 0
            for hit in hits:
                if kept >= per_lang:
                    break
                try:
                    page = wikipedia_extract(hit["title"], lang, cfg["research"]["chars_per_page"],
                                             intro_only=(kept == 0))
                except Exception as exc:  # noqa: BLE001
                    util.warn(f"wikipedia({lang}) extract failed for {hit['title']}: {str(exc)[:100]}")
                    page = None
                if not page:
                    continue
                if MEDIA_TITLE_RE.search(page["title"]):
                    util.warn(f"  skipped '{page['title']}' (film/series/album article)")
                    continue
                head = page["text"][:400]
                hay = _norm_ar(head) if lang == "ar" else head.lower()
                if topic_norm.split()[0] not in hay:
                    util.warn(f"  skipped '{page['title']}' (off-topic)")
                    continue
                sources.append(page)
                kept += 1
        if provider in ("auto", "web"):
            sources.extend(duckduckgo(topic, limit=4))

    for i, src in enumerate(sources, start=1):
        src["id"] = f"S{i}"

    if not sources:
        util.warn("research found no sources - script will be generic and fact-checking is disabled")

    keywords = _english_keywords(topic, sources)
    if not keywords:
        for src in sources[:2]:
            en = english_title(src["title"], src.get("lang", "ar"))
            if en:
                log(f"english title for '{src['title']}': {en}")
                keywords.append(en)
        keywords = keywords or []
    result = {"topic": topic, "sources": sources, "keywords": keywords}
    util.write_json(f"{workdir}/research.json", result)
    util.write_text(f"{workdir}/research.md", render_markdown(result))
    log(f"research: {len(sources)} sources, keywords={keywords}")
    return result


def _english_keywords(topic: str, sources: list[dict]) -> list[str]:
    """English search terms for stock-image lookup (image indexes are English-heavy)."""
    words: list[str] = []
    for src in sources:
        if src.get("lang") == "en":
            words.append(src["title"])
    blob = " ".join(src.get("text", "") for src in sources if src.get("lang") == "en")
    stop = set("""the a an and or of in on for to from with by as at is are was were be been
    it its this that these those which who whom whose what when where how why not no nor but
    also such than then there their they them he she his her you your we our can could may
    might will would shall should do does did done have has had more most other some any
    into over under about between during after before above below out up down off again
    further once here all both each few other own same so only very s t just don now""".split())
    freq: dict[str, int] = {}
    for w in re.findall(r"[A-Za-z][A-Za-z-]{3,}", blob.lower()):
        if w in stop:
            continue
        freq[w] = freq.get(w, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: -kv[1])[:8]
    words.extend(w for w, _ in ranked)
    if not words and topic:
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z-]{2,}", topic)]
    return words[:10]


def render_markdown(research: dict) -> str:
    lines = [f"# مصادر حلقة: {research['topic']}", ""]
    if not research["sources"]:
        lines.append("_مفيش مصادر اتجابت. السكريبت هيبقى عام ومن غير حقائق محددة._")
    for src in research["sources"]:
        lines.append(f"## [{src['id']}] {src['title']}")
        lines.append(f"- الرابط: {src['url']}")
        lines.append(f"- الترخيص: {src.get('license','')}")
        lines.append("")
        lines.append(src["text"])
        lines.append("")
    return "\n".join(lines)


def facts_block(research: dict, max_chars: int = 9000) -> str:
    """Compact source digest for the script prompt."""
    chunks = []
    for src in research["sources"]:
        chunks.append(f"[{src['id']}] {src['title']} ({src['url']})\n{src['text']}")
    blob = "\n\n".join(chunks)
    return blob[:max_chars]
