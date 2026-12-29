"""Free web abilities: search (DuckDuckGo), read a page, weather (Open-Meteo)."""
import httpx
import trafilatura

from core.config import CFG
from core.tools import tool
from core.ttlcache import cached

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/130.0 Safari/537.36"}


@tool("Search the web. Returns titles, links and snippets.", query="What to search for",
      max_results="How many results", news="True for recent news articles")
def web_search(query: str, max_results: int = 6, news: bool = False) -> str:
    from ddgs import DDGS

    try:
        with DDGS() as d:
            results = list(d.news(query, max_results=max_results) if news else d.text(query, max_results=max_results))
    except Exception as e:
        if "No results" in str(e) or type(e).__name__ == "DDGSException":
            return "No results."
        raise
    if not results:
        return "No results."
    out = []
    for r in results:
        title = r.get("title", "")
        link = r.get("href") or r.get("url", "")
        body = r.get("body", "")
        date = f" ({r['date'][:10]})" if r.get("date") else ""
        out.append(f"- {title}{date}\n  {link}\n  {body}")
    return "\n".join(out)


@tool("Read the main text of a web page (fast; for pages that need logins or clicking, use the browser tools).",
      url="Full URL")
def read_webpage(url: str) -> str:
    r = httpx.get(url, headers=UA, follow_redirects=True, timeout=30)
    r.raise_for_status()
    text = trafilatura.extract(r.text, include_links=False, include_tables=True) or ""
    if len(text) < 200:  # fall back to raw-ish text
        text = trafilatura.html2txt(r.text)
    return text[:15000] or "The page had no readable text. Try the browser tools."


_CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
          51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
          66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
          80: "rain showers", 81: "rain showers", 82: "violent showers", 85: "snow showers", 86: "snow showers",
          95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail"}


@tool("Current weather and forecast.", place="City; leave empty for the user's home city", days="Days of forecast (1-10)")
@cached(240)
def weather_data(place: str = "", days: int = 3) -> dict:
    """Structured weather for the live desktop."""
    place = place or CFG.get_path("owner.home_city", "Denver, Colorado")
    g = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                  params={"name": place.split(",")[0], "count": 5}, timeout=20).json()
    hint = place.split(",")[-1].strip().lower() if "," in place else ""
    loc = next((x for x in g.get("results", []) if hint and hint in (x.get("admin1", "") + x.get("country", "")).lower()),
               (g.get("results") or [None])[0])
    if not loc:
        return {}
    w = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=20, params={
        "latitude": loc["latitude"], "longitude": loc["longitude"], "timezone": "auto",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "forecast_days": days,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"}).json()
    c, d = w["current"], w["daily"]
    from datetime import date
    return {"place": loc["name"], "temp": round(c["temperature_2m"]), "feels": round(c["apparent_temperature"]),
            "cond": _CODES.get(c["weather_code"], "?"), "code": c["weather_code"], "wind": round(c["wind_speed_10m"]),
            "is_day": c.get("is_day", 1),
            "days": [{"day": date.fromisoformat(d["time"][i]).strftime("%a"), "cond": _CODES.get(d["weather_code"][i], "?"),
                      "code": d["weather_code"][i], "lo": round(d["temperature_2m_min"][i]),
                      "hi": round(d["temperature_2m_max"][i]), "rain": d["precipitation_probability_max"][i]}
                     for i in range(len(d["time"]))]}


def get_weather(place: str = "", days: int = 3) -> str:
    place = place or CFG.get_path("owner.home_city", "Denver, Colorado")
    g = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                  params={"name": place.split(",")[0], "count": 5}, timeout=20).json()
    if not g.get("results"):
        return f"Couldn't find {place}."
    hint = place.split(",")[-1].strip().lower() if "," in place else ""
    loc = next((x for x in g["results"] if hint and hint in (x.get("admin1", "") + x.get("country", "")).lower()),
               g["results"][0])
    w = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=20, params={
        "latitude": loc["latitude"], "longitude": loc["longitude"], "timezone": "auto",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "forecast_days": max(1, min(days, 10)),
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    }).json()
    c = w["current"]
    lines = [f"{loc['name']}, {loc.get('admin1', '')}: now {c['temperature_2m']:.0f}°F "
             f"(feels {c['apparent_temperature']:.0f}°F), {_CODES.get(c['weather_code'], '?')}, "
             f"wind {c['wind_speed_10m']:.0f} mph"]
    d = w["daily"]
    for i, day in enumerate(d["time"]):
        lines.append(f"{day}: {_CODES.get(d['weather_code'][i], '?')}, {d['temperature_2m_min'][i]:.0f}-"
                     f"{d['temperature_2m_max'][i]:.0f}°F, {d['precipitation_probability_max'][i]}% precip")
    return "\n".join(lines)
