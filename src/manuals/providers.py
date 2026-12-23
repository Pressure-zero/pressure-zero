"""AI providers for Ask: Claude (native citations — ask.py) and ChatGPT / Gemini / Grok (engine.py).

Models and prices are the user's settings (settings.json "providers"): the model list comes from the provider itself
(Test fetches it), prices are editable. Suggested prices are only pre-filled for exact model ids found on the
providers' official pricing pages (date below) — always shown with a link to check.
"""
from __future__ import annotations

from . import keys

PRICES_AS_OF = "2026-12-22"
PROVIDERS = {
    "claude": {"label": "Claude (Anthropic)", "tested": True, "api": "anthropic", "base_url": None,
               "keys_page": "https://console.anthropic.com/settings/keys",
               "pricing_page": "https://www.anthropic.com/pricing#api"},
    "openai": {"label": "ChatGPT (OpenAI)", "tested": False, "api": "responses", "base_url": None,
               "keys_page": "https://platform.openai.com/api-keys",
               "pricing_page": "https://developers.openai.com/api/docs/pricing"},
    "gemini": {"label": "Gemini (Google)", "tested": False, "api": "chat",
               "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
               "keys_page": "https://aistudio.google.com/apikey",
               "pricing_page": "https://ai.google.dev/gemini-api/docs/pricing"},
    "xai": {"label": "Grok (xAI)", "tested": False, "api": "chat", "base_url": "https://api.x.ai/v1",
            "keys_page": "https://console.x.ai", "pricing_page": "https://docs.x.ai/developers/models"},
}
UNTESTED_NOTE = ("Not yet tried with the real service — only Claude has been tested with a real key. "
                 "Answers are still checked: every quote must be found in the manual before it is shown.")

# The Claude models offered by default (labels as in the app since 2026-12-21; USD per million tokens in / out).
CLAUDE_DEFAULT = [
    {"id": "claude-haiku-5-5", "label": "Haiku 5.5 (~0.2¢)", "in": 0.10, "out": 0.50, "effort": True},
    {"id": "claude-sonnet-5-5", "label": "Sonnet 5.5 (~3¢)", "in": 2.0, "out": 10.0, "effort": True},
    {"id": "claude-opus-5-5", "label": "Opus 5.5 (~5¢)", "in": 4.0, "out": 20.0, "effort": True},
]
# Exact ids seen on the official pricing pages on PRICES_AS_OF (standard tier, short prompts): (in, out) USD / 1M tokens.
SUGGESTED_PRICES = {
    "gpt-5.5": (5.00, 30.00), "gpt-5.4": (2.50, 15.00), "gpt-5.4-mini": (0.75, 4.50), "gpt-5.2": (1.75, 14.00),
    "gemini-3.1-pro-preview": (2.00, 12.00), "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-3.1-flash-lite": (0.25, 1.50), "gemini-3.8-flash": (1.50, 7.50),      # 3.8 Flash: price from 2027-01-01
    "grok-4.7": (2.00, 6.00), "grok-4.6": (2.00, 6.00), "grok-4.3": (1.25, 2.50),
}


def _settings() -> dict:
    from .ask import settings
    return settings()


def configured(pid: str) -> list[dict]:
    """The models the user offers for a provider (Claude: the defaults unless edited)."""
    got = (_settings().get("providers") or {}).get(pid, {}).get("models")
    if got is None and pid == "claude":
        return [dict(m) for m in CLAUDE_DEFAULT]
    return [dict(m) for m in (got or [])]


def save_models(pid: str, models: list[dict]) -> list[dict]:
    from .ask import save_settings, settings
    if pid not in PROVIDERS:
        raise ValueError("unknown provider")
    clean = []
    for m in models:
        mid = str(m.get("id") or "").strip()
        if not mid or len(mid) > 100:
            continue
        price = []
        for k in ("in", "out"):
            v = m.get(k)
            price.append(None if v in (None, "") else round(float(v), 4))
        if any(p is not None and p < 0 for p in price):
            raise ValueError("Prices cannot be negative.")
        clean.append({"id": mid, "label": str(m.get("label") or mid)[:60], "in": price[0], "out": price[1],
                      "effort": bool(m.get("effort"))})
    s = settings()
    s.setdefault("providers", {}).setdefault(pid, {})["models"] = clean
    save_settings(s)
    return clean


def available_models() -> list[dict]:
    """For the Ask menu: Claude's models always (as before), the others' only when their key is saved."""
    out = []
    for pid in PROVIDERS:
        if pid != "claude" and not keys.get(pid):
            continue
        for m in configured(pid):
            out.append({**m, "provider": pid, "priced": m.get("in") is not None and m.get("out") is not None})
    return out


def model_info(model_id: str | None) -> dict | None:
    for pid in PROVIDERS:
        for m in configured(pid):
            if m["id"] == model_id:
                return {**m, "provider": pid}
    return None


def price(model_id: str) -> tuple[float, float] | None:
    m = model_info(model_id)
    if not m or m.get("in") is None or m.get("out") is None:
        return None
    return m["in"], m["out"]


def _client(pid: str):
    key = keys.get(pid)
    if not key:
        raise RuntimeError("No API key saved for this provider.")
    if pid == "claude":
        import anthropic
        return anthropic.Anthropic(api_key=key, max_retries=2, timeout=30)
    from openai import OpenAI
    return OpenAI(api_key=key, base_url=PROVIDERS[pid]["base_url"], max_retries=2, timeout=30)


def _chat_model(pid: str, mid: str) -> bool:
    m = mid.lower().removeprefix("models/")
    if pid == "openai":
        return m.startswith(("gpt-", "o")) and not any(x in m for x in (
            "audio", "tts", "transcribe", "image", "realtime", "search", "embedding", "moderation", "dall", "whisper"))
    if pid == "gemini":
        return m.startswith("gemini") and not any(x in m for x in ("embedding", "image", "tts", "audio", "live"))
    if pid == "xai":
        return m.startswith("grok") and not any(x in m for x in ("image", "video", "imagine", "vision-beta"))
    return True


def test_key(pid: str) -> dict:
    """Check the saved key with the provider's model list — a free call, no tokens are spent."""
    if pid not in PROVIDERS:
        raise ValueError("unknown provider")
    try:
        c = _client(pid)
        ids = sorted({m.id for m in c.models.list()})
    except Exception as e:  # report, never raise to the page
        return {"ok": False, "detail": f"{type(e).__name__}: {str(e)[:300]}", "models": []}
    ids = [i for i in ids if _chat_model(pid, i)]
    have = {m["id"] for m in configured(pid)}
    return {"ok": True, "detail": f"Key accepted — {len(ids)} chat models offered.", "models": [
        {"id": i, "configured": i in have,
         "suggested": SUGGESTED_PRICES.get(i.removeprefix("models/"))} for i in ids]}


def overview() -> list[dict]:
    out = []
    for pid, p in PROVIDERS.items():
        out.append({"id": pid, **{k: v for k, v in p.items() if k != "base_url"}, "key": keys.hint(pid),
                    "models": configured(pid), "note": None if p["tested"] else UNTESTED_NOTE,
                    "prices_as_of": PRICES_AS_OF})
    return out
