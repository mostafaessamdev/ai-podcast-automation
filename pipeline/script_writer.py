"""Stage 2 - script. LLM writer (Egyptian Arabic, sourced) with a deterministic
offline writer so the pipeline still produces an episode with zero keys, plus a
fact-check pass that flags anything the research does not support."""
from __future__ import annotations

import re

from . import llm, research as research_mod, util
from .util import log

SYSTEM = """انت كاتب سكريبت بودكاست محترف بتكتب بالمصري العامي (لهجة القاهرة) زي مذيع محترم بيتكلم ببساطة وثقة.
قواعد صارمة:
1) استخدم المعلومات الموجودة في المصادر بس. ممنوع تضيف رقم أو تاريخ أو اسم أو ادعاء مش موجود في المصادر.
2) لو المعلومة مش مؤكدة، متقولهاش. سيب مكانها جملة عامة آمنة.
3) كل فقرة لازم تشير للمصدر اللي جابت المعلومة بالشكل [S1] أو [S2] في آخر الجملة.
4) ممنوع أي كلام عن نفسك كذكاء اصطناعي، وممنوع تعليقات تقنية.
5) لغة طبيعية للسمع: جمل قصيرة، انتقالات سهلة، من غير رموز أو إيموجي أو تنسيق ماركداون.
6) اكتب الأرقام بالأرقام (1950، 12%) لأنها أوضح في السمع."""

USER_TEMPLATE = """اكتب سكريبت حلقة بودكاست عن: "{topic}"

مدة الحلقة المستهدفة: {minutes} دقيقة (حوالي {words} كلمة منطوقة).
عدد الفقرات: {sections} فقرة، كل فقرة عنوان قصير + نص من {per_section} كلمة تقريبًا.
الترتيب: مقدمة (ترحيب + ليه الموضوع مهم) ثم الفقرات ثم خاتمة قصيرة (تلخيص + سؤال للمستمع).
{style_hint}

المصادر المتاحة (استخدمها بس):
---
{facts}
---

رجّع JSON بالشكل ده بالظبط ومفيش أي كلام تاني:
{{
  "title": "عنوان الحلقة (٦ كلمات كحد أقصى)",
  "subtitle": "سطر واحد وصفي",
  "keywords_en": ["3-6 English keywords for stock footage search"],
  "sections": [
    {{"kind": "intro|body|outro", "heading": "عنوان قصير", "text": "نص منطوق", "sources": ["S1"], "search_terms": "2-4 english words for b-roll"}}
  ]
}}"""


def _target_words(cfg) -> int:
    return int(cfg["episode"]["target_minutes"] * 145)


def write(topic: str, research: dict, cfg, workdir: str) -> dict:
    n_sections = max(2, int(cfg["episode"]["sections"]))
    words = _target_words(cfg)
    per_section = max(60, int(words / n_sections))
    facts = research_mod.facts_block(research)
    provider = "offline"
    script = None

    if research["sources"]:
        prompt = USER_TEMPLATE.format(topic=topic, minutes=cfg["episode"]["target_minutes"],
                                      words=words, sections=n_sections, per_section=per_section,
                                      style_hint="خليها مناسبة للنشر على يوتيوب وتيك توك (بداية مشوقة).",
                                      facts=facts)
        try:
            data, provider = llm.chat_json([
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
            ], cfg)
            script = _normalize_llm(data, topic, research)
        except Exception as exc:  # noqa: BLE001
            util.warn(f"LLM script writer unavailable ({str(exc)[:140]}) - using offline writer")
            provider = "offline"

    if script is None:
        script = offline(topic, research, cfg)

    script["provider"] = provider
    script["topic"] = topic
    script = _postprocess(script)
    checks = fact_check(script, research, cfg)
    script["factcheck"] = checks
    if cfg["episode"].get("strict_facts"):
        script = _drop_unsupported(script, checks)

    util.write_json(f"{workdir}/script.json", script)
    util.write_text(f"{workdir}/script.md", render_markdown(script))
    util.write_json(f"{workdir}/factcheck.json", checks)
    log(f"script: {len(script['sections'])} sections, {util.word_count(script['full_text'])} words, writer={provider}")
    return script


def _normalize_llm(data: dict, topic: str, research: dict) -> dict | None:
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        return None
    sections = []
    for i, sec in enumerate(data["sections"]):
        text = util.clean_for_speech(str(sec.get("text", "")))
        if not text:
            continue
        kind = str(sec.get("kind", "")).lower()
        if kind not in ("intro", "body", "outro"):
            kind = "intro" if i == 0 else ("outro" if i == len(data["sections"]) - 1 else "body")
        sections.append({
            "kind": kind,
            "heading": str(sec.get("heading") or ("مقدمة" if kind == "intro" else "الخاتمة" if kind == "outro" else f"فقرة {i}")).strip(),
            "text": text,
            "sources": [s for s in (sec.get("sources") or []) if isinstance(s, str)],
            "search_terms": str(sec.get("search_terms") or ""),
        })
    if len(sections) < 2:
        return None
    return {
        "title": str(data.get("title") or topic).strip(),
        "subtitle": str(data.get("subtitle") or "").strip(),
        "keywords_en": [str(k) for k in (data.get("keywords_en") or [])],
        "sections": sections,
    }


CONNECTORS = ["وهنا تيجي النقطة المهمة.", "خلينا نبص على حاجة تانية.", "وده بيوصلنا لحاجة تستاهل الوقفة.",
              "في الحقيقة الموضوع أبسط من كده.", "والملاحظة دي مهمة."]


def offline(topic: str, research: dict, cfg) -> dict:
    """Deterministic writer: stitches verified source sentences into narration.
    No AI, no keys. Shorter and plainer than the LLM writer, but it never invents."""
    n = max(2, int(cfg["episode"]["sections"]))
    srcs = [s for s in research["sources"] if s.get("lang") == "ar"] or research["sources"]
    sections = []

    intro = (f"أهلا بيكم في حلقة جديدة. النهارده هنتكلم عن {topic}. "
             f"الموضوع ده بيتكرر قدامنا كتير، ومعظمنا عنده فكرة عنه، بس قليل اللي يعرف تفاصيله. "
             f"خلينا في الدقايق الجاية نفهمه خطوة خطوة، بمعلومات موثقة من مصادر مكتوبة.")
    sections.append({"kind": "intro", "heading": "مقدمة", "text": intro,
                     "sources": [s["id"] for s in srcs[:1]],
                     "search_terms": " ".join(research.get("keywords", [])[:3])})

    body_slots = max(1, n - 2)
    per = max(1, len(srcs) // body_slots) if srcs else 1
    for i in range(body_slots):
        chunk = srcs[i * per:(i + 1) * per] or srcs[:1]
        if not chunk:
            sections.append({"kind": "body", "heading": f"نقطة {i+1}",
                             "text": f"من غير مصادر مؤكدة، مفيش تفاصيل دقيقة نقدر نقولها عن {topic} النهارده.",
                             "sources": [], "search_terms": " ".join(research.get("keywords", [])[:3])})
            continue
        sentences = []
        for src in chunk:
            picked = _pick_sentences(src["text"], 5)
            if picked:
                sentences.append(" ".join(picked) + f" [{src['id']}]")
        text = CONNECTORS[i % len(CONNECTORS)] + " " + " ".join(sentences)
        sections.append({"kind": "body", "heading": chunk[0]["title"][:40], "text": text,
                         "sources": [c["id"] for c in chunk],
                         "search_terms": " ".join(research.get("keywords", [])[i:i + 3]) or "abstract background"})

    outro = (f"كده خدنا فكرة واضحة عن {topic}. لو عجبك الموضوع، اكتبلي في التعليقات "
             f"إيه أكتر حاجة لفتت نظرك، وأشوفكم في حلقة جاية.")
    sections.append({"kind": "outro", "heading": "الخاتمة", "text": outro,
                     "sources": [s["id"] for s in srcs[-1:]], "search_terms": "sunset calm background"})

    return {"title": topic[:60], "subtitle": "حلقة جديدة", "keywords_en": research.get("keywords", [])[:6],
            "sections": sections}


def _pick_sentences(text: str, limit: int) -> list[str]:
    """Pick short, informative, Arabic sentences (numbers help, Latin soup does not)."""
    cands = []
    for s in util.sentences(text):
        s = s.strip()
        if not (40 <= len(s) <= 240):
            continue
        latin = len(re.findall(r"[A-Za-z]", s))
        if latin > len(s) * 0.25:
            continue
        if re.search(r"(IMDb|مراجع|وصلات خارجية|تصنيف:|ملف:|صورة:)", s):
            continue
        if not util.has_arabic(s):
            continue
        cands.append(s)
    scored = []
    for s in cands:
        score = 1.0
        if re.search(r"\d", s):
            score += 1.2
        if len(s) > 200:
            score -= 0.6
        if re.search(r"[A-Za-z]{6,}", s) and not util.has_arabic(s):
            score += 0.3
        scored.append((score, s))
    scored.sort(key=lambda kv: -kv[0])
    return [s for _, s in scored[:limit]]


def _postprocess(script: dict) -> dict:
    for sec in script["sections"]:
        sec["text"] = util.clean_for_speech(sec["text"])
    script["full_text"] = "\n\n".join(s["text"] for s in script["sections"])
    script["word_count"] = util.word_count(script["full_text"])
    return script


NUMBER_RE = re.compile(r"\b\d{1,4}(?:[.,]\d+)?\s?%?")
LATIN_RE = re.compile(r"\b[A-Z][A-Za-z-]{2,}\b")


def fact_check(script: dict, research: dict, cfg) -> dict:
    """Flag numbers and proper nouns in the script that do not appear in any source."""
    blob = " ".join(s.get("text", "") for s in research["sources"])
    blob_nums = set(re.findall(r"\d+(?:[.,]\d+)?", blob))
    blob_latin = {w.lower() for w in LATIN_RE.findall(blob)}
    findings = []
    for sec in script["sections"]:
        for sent in util.sentences(sec["text"]):
            nums = [n.rstrip("%") for n in NUMBER_RE.findall(sent)]
            bad_nums = [n for n in nums if n.replace(",", "") not in {b.replace(",", "") for b in blob_nums}]
            latin = [w for w in LATIN_RE.findall(sent) if w.lower() not in blob_latin]
            if bad_nums or latin:
                findings.append({"section": sec["heading"], "sentence": sent,
                                 "unsupported_numbers": bad_nums, "unsupported_names": latin})
    return {"checked_sources": len(research["sources"]),
            "sentences_with_unverified_details": len(findings),
            "findings": findings,
            "note": "الأرقام والأسماء اللي مش موجودة في المصادر بتتشال في الوضع الصارم."}


def _drop_unsupported(script: dict, checks: dict) -> dict:
    bad = {" ".join(f["sentence"].split()): f for f in checks.get("findings", [])}
    if not bad:
        return script
    removed = 0
    for sec in script["sections"]:
        keep = []
        for sent in util.sentences(sec["text"]):
            key = " ".join(sent.split())
            if key in bad:
                removed += 1
                continue
            keep.append(sent)
        if keep:
            sec["text"] = " ".join(keep)
    if removed:
        script["full_text"] = "\n\n".join(s["text"] for s in script["sections"])
        script["word_count"] = util.word_count(script["full_text"])
        script["removed_unverified_sentences"] = removed
        log(f"strict facts: removed {removed} sentence(s) with unsupported details")
    return script


def render_markdown(script: dict) -> str:
    lines = [f"# {script['title']}", ""]
    if script.get("subtitle"):
        lines += [f"_{script['subtitle']}_", ""]
    lines += [f"- كاتب السكريبت: {script.get('provider')}",
              f"- عدد الكلمات: {script.get('word_count')}",
              f"- المدة المتوقعة: {script.get('word_count', 0) / 145:.1f} دقيقة", ""]
    for sec in script["sections"]:
        lines += [f"## {sec['heading']}  ({sec['kind']})", "", sec["text"], ""]
    return "\n".join(lines)
