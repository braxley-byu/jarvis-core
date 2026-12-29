"""Free live data without keys: stock quotes (Stooq) and air quality (Open-Meteo)."""
import csv
import io

import httpx

from core.config import CFG
from core.tools import tool

AQI = [(50, "good"), (100, "moderate"), (150, "unhealthy for sensitive groups"), (200, "unhealthy"),
       (300, "very unhealthy"), (10_000, "hazardous")]


def aqi_word(v: float) -> str:
    return next(w for top, w in AQI if v <= top)


def _yahoo_symbol(s: str) -> str:
    s = s.strip().lower().lstrip("$")
    if s in ("btc", "bitcoin"):
        return "BTC-USD"
    if s in ("eth", "ethereum"):
        return "ETH-USD"
    if s in ("sp500", "s&p", "s&p 500", "spx"):
        return "^GSPC"
    if s.endswith("usd") and len(s) > 3:
        return s[:-3].upper() + "-USD"
    if "." in s:
        return s.upper().replace(".", "-")
    return s.upper()


@tool("Latest stock, ETF, index or crypto price (delayed about 15 minutes). Several at once is fine.",
      symbols="Tickers separated by commas, e.g. 'AAPL, NVDA, VOO, BTC'")
def stock_quote(symbols: str) -> str:
    syms = [x for x in (symbols or "").replace(";", ",").split(",") if x.strip()][:10]
    if not syms:
        return "Which ticker?"
    out = []
    for raw in syms:
        y_sym = _yahoo_symbol(raw)
        try:
            r = httpx.get(f"https://query2.finance.yahoo.com/v8/finance/chart/{y_sym}", 
                          headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            data = r.json()
            if r.status_code != 200 or data.get("chart", {}).get("error"):
                out.append(f"{raw.strip().upper()}: no quote found (check the ticker)")
                continue
            meta = data["chart"]["result"][0]["meta"]
            close = meta.get("regularMarketPrice")
            if close is None:
                out.append(f"{raw.strip().upper()}: no quote found (check the ticker)")
                continue
            ch = meta.get("regularMarketChangePercent", 0.0)
            out.append(f"{raw.strip().upper()}: ${float(close):,.2f} ({ch:+.2f}% since previous close)")
        except Exception:
            out.append(f"{raw.strip().upper()}: error fetching quote")
    return "\n".join(out)


@tool("Current air quality (US AQI, PM2.5, ozone) and today's worst hour, for a place.",
      place="City, e.g. 'Denver, Colorado' (empty = home)")
def air_quality(place: str = "") -> str:
    place = place or CFG.get_path("owner.home_city", "Denver, Colorado")
    g = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                  params={"name": place.split(",")[0], "count": 5}, timeout=20).json()
    if not g.get("results"):
        return f"Couldn't find {place}."
    hint = place.split(",")[-1].strip().lower() if "," in place else ""
    loc = next((x for x in g["results"] if hint and hint in (x.get("admin1", "") + x.get("country", "")).lower()),
               g["results"][0])
    a = httpx.get("https://air-quality-api.open-meteo.com/v1/air-quality", timeout=20, params={
        "latitude": loc["latitude"], "longitude": loc["longitude"], "timezone": "auto", "forecast_days": 1,
        "current": "us_aqi,pm2_5,ozone", "hourly": "us_aqi"}).json()
    c = a["current"]
    hours = [v for v in a.get("hourly", {}).get("us_aqi", []) if v is not None]
    worst = max(hours) if hours else c["us_aqi"]
    return (f"{loc['name']}: AQI {c['us_aqi']:.0f} ({aqi_word(c['us_aqi'])}), PM2.5 {c['pm2_5']:.1f} µg/m³, "
            f"ozone {c['ozone']:.0f} µg/m³. Worst today: AQI {worst:.0f} ({aqi_word(worst)}).")
