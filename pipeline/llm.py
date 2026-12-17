"""LLM access with a provider chain. Every provider is optional; the pipeline never
requires a paid key. Order for `provider: auto`:
  ollama (local, free) -> groq (free tier) -> gemini (free tier) -> openai (if key)
  -> pollinations (no key public endpoint) -> none (caller falls back to offline writer)
"""
from __future__ import annotations

import json
import re

from . import util
from .util import PipelineError, log


class LLMUnavailable(PipelineError):
    pass


def _extract_json(text: str):
    """Pull the first JSON object/array out of a model reply."""
    if not text:
        return None
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    for start_ch, end_ch in (("{", "}"), ("[", "]")):
        start = text.find(start_ch)
        if start == -1:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == start_ch:
                depth += 1
            elif ch == end_ch:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
    return None


# ------------------------------------------------------------------ providers
def _ollama(messages, cfg):
    host = cfg["llm"]["ollama_host"].rstrip("/")
    model = cfg["llm"].get("ollama_model")
    data = util.http_json(f"{host}/api/chat", data={
        "model": model, "messages": messages, "stream": False,
        "options": {"temperature": cfg["llm"]["temperature"], "num_predict": cfg["llm"]["max_tokens"]},
    }, timeout=cfg["llm"]["timeout"], retries=1)
    return data["message"]["content"]


def _openai_like(url, key, model, messages, cfg, extra_headers=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if extra_headers:
        headers.update(extra_headers)
    data = util.http_json(url, headers=headers, data={
        "model": model, "messages": messages,
        "temperature": cfg["llm"]["temperature"], "max_tokens": cfg["llm"]["max_tokens"],
    }, timeout=cfg["llm"]["timeout"], retries=2)
    return data["choices"][0]["message"]["content"]


def _groq(messages, cfg):
    return _openai_like("https://api.groq.com/openai/v1/chat/completions",
                        cfg["llm"]["api_keys"]["groq"], cfg["llm"]["groq_model"], messages, cfg)


def _openai(messages, cfg):
    base = cfg["llm"]["openai_base"].rstrip("/")
    return _openai_like(f"{base}/chat/completions", cfg["llm"]["api_keys"]["openai"],
                        cfg["llm"]["openai_model"], messages, cfg)


def _gemini(messages, cfg):
    key = cfg["llm"]["api_keys"]["gemini"]
    model = cfg["llm"]["gemini_model"]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    user = "\n\n".join(m["content"] for m in messages if m["role"] != "system")
    payload = {"contents": [{"role": "user", "parts": [{"text": (system + "\n\n" + user).strip()}]}],
               "generationConfig": {"temperature": cfg["llm"]["temperature"],
                                    "maxOutputTokens": cfg["llm"]["max_tokens"]}}
    data = util.http_json(url, params={"key": key}, headers={"Content-Type": "application/json"},
                          data=payload, timeout=cfg["llm"]["timeout"], retries=2)
    return data["candidates"][0]["content"]["parts"][0]["text"]


def _pollinations(messages, cfg):
    """Free public endpoint, rate limited to about one reply per 45s per network.
    It rejects max_tokens/temperature, so only model+messages are sent."""
    import time as _t
    headers = {"Content-Type": "application/json"}
    token = cfg["llm"]["api_keys"].get("pollinations")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last = None
    for attempt in range(3):
        try:
            data = util.http_json("https://text.pollinations.ai/openai", headers=headers, data={
                "model": "openai", "messages": messages,
            }, timeout=cfg["llm"]["timeout"], retries=1)
            return data["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001
            last = exc
            if "402" in str(exc) or "429" in str(exc):
                util.log(f"  pollinations free limit hit, waiting 50s (attempt {attempt + 1}/3)")
                _t.sleep(50)
                continue
            raise
    raise PipelineError(f"pollinations: {last}")


PROVIDERS = {
    "ollama": _ollama,
    "groq": _groq,
    "gemini": _gemini,
    "openai": _openai,
    "pollinations": _pollinations,
}


def _usable(name: str, cfg) -> bool:
    keys = cfg["llm"]["api_keys"]
    if name == "ollama":
        try:
            util.http_json(cfg["llm"]["ollama_host"].rstrip("/") + "/api/tags", retries=1, timeout=3)
            return True
        except Exception:  # noqa: BLE001
            return False
    if name == "pollinations":
        return True
    return bool(keys.get(name))


def resolve_provider(cfg) -> str:
    want = (cfg["llm"].get("provider") or "auto").lower()
    if want != "auto":
        if want == "offline":
            return "offline"
        if not _usable(want, cfg):
            util.warn(f"llm provider '{want}' is not usable (no key / not running); falling back to auto chain")
        else:
            return want
    for name in ("ollama", "groq", "gemini", "openai", "pollinations"):
        if _usable(name, cfg):
            return name
    return "offline"


def chat(messages, cfg, json_mode: bool = False):
    """Send messages, return raw text. Tries the resolved provider then the rest of the chain."""
    provider = resolve_provider(cfg)
    if provider == "offline":
        raise LLMUnavailable("no LLM provider available (no ollama, no free key)")
    chain = [provider] + [p for p in ("ollama", "groq", "gemini", "openai", "pollinations") if p != provider]
    errors = []
    for name in chain:
        if not _usable(name, cfg):
            continue
        try:
            log(f"LLM provider: {name}")
            text = PROVIDERS[name](messages, cfg)
            if text and text.strip():
                return text, name
            errors.append(f"{name}: empty reply")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {str(exc)[:160]}")
            util.warn(f"LLM provider {name} failed: {str(exc)[:160]}")
    raise LLMUnavailable("all LLM providers failed: " + " | ".join(errors))


def chat_json(messages, cfg):
    """Ask for JSON; retry once with a repair instruction if parsing fails."""
    text, provider = chat(messages, cfg, json_mode=True)
    data = _extract_json(text)
    if data is not None:
        return data, provider
    repair = messages + [
        {"role": "assistant", "content": text[:4000]},
        {"role": "user", "content": "الرد السابق مش JSON صالح. رجّع نفس المحتوى كـ JSON صحيح بس، من غير أي كلام قبله أو بعده."},
    ]
    text2, provider2 = chat(repair, cfg)
    data = _extract_json(text2)
    if data is None:
        raise PipelineError("LLM did not return parsable JSON")
    return data, provider2
