"""What the AI brains cost: tokens and dollars per model per day, a monthly cap per paid provider, a warning at 80%.

Every completion records its tokens here (the provider's own count when it sends one, otherwise an estimate from the
characters). Over a provider's cap, the brain stops using it until the month turns over (or the cap is raised)."""
import datetime as dt
import logging
import time

from .memory import MEMORY

log = logging.getLogger("jarvis.usage")

# US dollars per million tokens (input, output). Check your provider's price page; these are list prices.
PRICES = {
    ("gemini", "gemini-2.5-pro"): (1.25, 10.0),
    ("gemini", "gemini-pro-latest"): (1.25, 10.0),
    ("gemini", "gemini-flash-latest"): (0.30, 2.50),
    ("gemini", "gemini-2.5-flash"): (0.30, 2.50),
    ("gemini", "gemini-flash-lite-latest"): (0.10, 0.40),
    ("gemini", "gemini-2.5-flash-lite"): (0.10, 0.40),
}
FREE = {"groq", "ollama", "local", "github", "openrouter"}   # openrouter: only its :free models are in the lineup
# Dollars per calendar month; Settings > AI brain changes them.
#   vertex: Gemini on Google Cloud, paid from the Cloud credits (the trial credit covers the server too, so keep room)
#   gemini: the AI Studio key, which bills a card. $0 means it's only used while it's a free-tier key (gemini_key_free)
DEFAULT_CAPS = {"vertex": 60.0, "gemini": 0.0}


def voice_ok() -> bool:
    """The AI Studio key may run live voice and phone calls (his choice, Dec 14 2026: he put $10 of prepaid credit on
    it for exactly that). Everything else stays on Google Cloud and the free models while the key is paid."""
    return is_free("gemini") or MEMORY.get("gemini_voice", True) is not False


def is_free(provider: str) -> bool:
    return provider in FREE or (provider == "gemini" and bool(MEMORY.get("gemini_key_free")))
WARN_AT = 0.8

_SCHEMA = """CREATE TABLE IF NOT EXISTS usage (day TEXT, provider TEXT, model TEXT, calls INTEGER, tin INTEGER,
tout INTEGER, usd REAL, PRIMARY KEY (day, provider, model))"""
_ready = False


def _db():
    global _ready
    if not _ready:
        MEMORY._q(_SCHEMA)
        _ready = True


def price(provider: str, model: str) -> tuple[float, float]:
    if is_free(provider):
        return (0.0, 0.0)
    if provider == "vertex":   # same prices as the Gemini API
        provider, model = "gemini", model.removeprefix("google/")
    if (provider, model) in PRICES:
        return PRICES[(provider, model)]
    m = model.lower()
    if provider == "gemini" and "tts" in m:   # text-to-speech: text in, audio tokens out (core/voice_filler.py)
        return (1.0, 20.0) if "pro" in m else (0.50, 10.0)
    if provider == "gemini":   # unknown (newer) Gemini model: price it like its family, rounded up to stay safe
        if "lite" in m:
            return (0.10, 0.40)
        if "pro" in m:
            return (2.0, 12.0)
        return (0.75, 3.75) if dt.date.today() < dt.date(2027, 1, 1) else (1.50, 7.50)
    return (1.0, 4.0)   # some other paid provider: a cautious guess


def record(provider: str, model: str, tin: int, tout: int) -> float:
    _db()
    pi, po = price(provider, model)
    usd = (tin * pi + tout * po) / 1_000_000
    day = dt.date.today().isoformat()
    MEMORY._q("INSERT INTO usage(day, provider, model, calls, tin, tout, usd) VALUES (?,?,?,?,?,?,?) "
              "ON CONFLICT(day, provider, model) DO UPDATE SET calls=calls+1, tin=tin+excluded.tin, "
              "tout=tout+excluded.tout, usd=usd+excluded.usd", (day, provider, model, 1, int(tin), int(tout), usd))
    if usd:
        _check_cap(provider)
    return usd


def caps() -> dict:
    return {**DEFAULT_CAPS, **(MEMORY.get("usage_caps") or {})}


def set_cap(provider: str, dollars: float) -> dict:
    c = {**(MEMORY.get("usage_caps") or {}), provider: max(0.0, float(dollars))}
    MEMORY.set("usage_caps", c)
    MEMORY.set(f"usage_warned:{provider}:{_month()}", False)
    return caps()


def _month() -> str:
    return dt.date.today().strftime("%Y-%m")


def month_spend(provider: str | None = None) -> float:
    _db()
    sql, args = "SELECT COALESCE(SUM(usd),0) FROM usage WHERE day LIKE ?", [_month() + "%"]
    if provider:
        sql += " AND provider=?"
        args.append(provider)
    return float(MEMORY._q(sql, tuple(args)).fetchone()[0] or 0)


def over_cap(provider: str) -> bool:
    if is_free(provider):
        return False
    cap = caps().get(provider)
    if cap is not None and cap <= 0:
        return True
    return cap is not None and month_spend(provider) >= cap


def room(provider: str) -> float:
    """Fraction of the month's cap still left (1.0 with no cap)."""
    cap = caps().get(provider)
    if not cap:
        return 1.0 if cap is None else 0.0
    return max(0.0, 1 - month_spend(provider) / cap)


def _check_cap(provider: str):
    cap = caps().get(provider)
    if not cap:
        return
    spent = month_spend(provider)
    key = f"usage_warned:{provider}:{_month()}"
    level = 2 if spent >= cap else 1 if spent >= WARN_AT * cap else 0
    if level <= int(MEMORY.get(key) or 0):
        return
    MEMORY.set(key, level)
    text = (f"{provider.title()} spend this month is ${spent:,.2f} of the ${cap:,.0f} cap. "
            + ("Jarvis has switched to the free models until the month turns over or you raise the cap in "
               "Settings > AI brain." if level == 2 else "At the cap, Jarvis switches to the free models."))
    try:
        import asyncio
        from . import sentinel
        asyncio.get_running_loop().create_task(sentinel.raise_alert(
            "usage", "AI spending" + (" cap reached" if level == 2 else " at 80%"), text, key=key + str(level)))
    except Exception as e:
        log.info("usage warning not sent: %s", e)


def summary(days: int = 30) -> dict:
    _db()
    since = (dt.date.today() - dt.timedelta(days=days - 1)).isoformat()
    rows = MEMORY._q("SELECT day, provider, model, calls, tin, tout, usd FROM usage WHERE day >= ? ORDER BY day DESC",
                     (since,)).fetchall()
    out = [dict(zip(("day", "provider", "model", "calls", "tin", "tout", "usd"), r)) for r in rows]
    today = dt.date.today().isoformat()
    provs = sorted({r["provider"] for r in out} | set(caps()))
    return {
        "month": _month(),
        "providers": [{"provider": p, "month_usd": round(month_spend(p), 4), "cap": caps().get(p),
                       "today_usd": round(sum(r["usd"] for r in out if r["provider"] == p and r["day"] == today), 4)}
                      for p in provs],
        "rows": out,
    }


def report(days: int = 7) -> str:
    s = summary(days)
    lines = []
    for p in s["providers"]:
        cap = f" of ${p['cap']:,.0f} cap" if p["cap"] else ""
        lines.append(f"{p['provider']}: ${p['month_usd']:,.2f} this month{cap}, ${p['today_usd']:,.2f} today")
    by = {}
    for r in s["rows"]:
        k = f"{r['provider']}/{r['model']}"
        a = by.setdefault(k, [0, 0, 0, 0.0])
        a[0] += r["calls"]
        a[1] += r["tin"]
        a[2] += r["tout"]
        a[3] += r["usd"]
    for k, (c, ti, to, usd) in sorted(by.items(), key=lambda x: -x[1][3])[:8]:
        lines.append(f"  {k}: {c} calls, {ti / 1000:,.0f}k in / {to / 1000:,.0f}k out, ${usd:,.2f} (last {days} days)")
    return "\n".join(lines) or "No AI usage recorded yet."


def estimate_tokens(chars: int) -> int:
    return max(1, chars // 4)


_last_cleanup = 0.0


def cleanup():
    """Keep 400 days of rows."""
    global _last_cleanup
    if time.time() - _last_cleanup < 86400:
        return
    _last_cleanup = time.time()
    _db()
    MEMORY._q("DELETE FROM usage WHERE day < ?", ((dt.date.today() - dt.timedelta(days=400)).isoformat(),))
