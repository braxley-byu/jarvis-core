"""The bench: electronics maths for his labs and builds, worked out exactly instead of guessed.

Language models are shaky at this kind of arithmetic (which E24 pair gives 3.3 V from 5 V, what a 4-band
yellow-violet-red is), so these tools do it in code. Values take SI shorthand: 4.7k, 4k7, 10M, 100n, 2.2uF,
330R, 1.5mA, 3V3.
"""
from __future__ import annotations

import itertools
import math
import re

from core.tools import tool

# ---------------- numbers ----------------

_PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6,
           "meg": 1e6, "MEG": 1e6, "G": 1e9}
_UNITS = {"", "ohm", "ohms", "ω", "r", "f", "h", "a", "ah", "v", "w", "hz", "s"}


def parse_si(text) -> float:
    """'4.7k' -> 4700, '4k7' -> 4700, '100n' -> 1e-7, '2.2uF' -> 2.2e-6, '3V3' -> 3.3, '330R' -> 330."""
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip().replace(" ", "").replace(",", "").replace("Ω", "Ω")
    if not s:
        raise ValueError("empty value")
    m = re.fullmatch(r"(\d+)([pnuµμmrRkKMGvV])(\d+)([a-zA-ZΩ]*)", s)   # 4k7, 3V3, 4R7
    if m and m.group(4).lower() in _UNITS:
        whole, pre, frac = m.group(1), m.group(2), m.group(3)
        return float(f"{whole}.{frac}") * (1.0 if pre in "rRvV" else _PREFIX[pre])
    m = re.fullmatch(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(meg|MEG|[pnuµμmkKMG])?([a-zA-ZΩ]*)", s)
    if m and m.group(3).lower() in _UNITS:
        return float(m.group(1)) * (_PREFIX[m.group(2)] if m.group(2) else 1.0)
    raise ValueError(f"couldn't read '{text}' as a value (try 4.7k, 4k7, 100n, 2.2uF)")


def _milli(text) -> float:
    """A number meant in milli-units ('15' mA), unless it carries its own unit ('0.015A', '15mA')."""
    t = str(text).strip()
    return parse_si(t) * 1000 if re.search(r"[aA]h?$", t) else parse_si(t)


def fmt_si(x: float, unit: str = "", digits: int = 3) -> str:
    """4700 -> '4.7 kΩ' style text."""
    if x == 0:
        return f"0 {unit}".strip()
    if not math.isfinite(x):
        return f"{x} {unit}".strip()
    for p, mult in (("G", 1e9), ("M", 1e6), ("k", 1e3), ("", 1.0), ("m", 1e-3), ("µ", 1e-6), ("n", 1e-9),
                    ("p", 1e-12)):
        if abs(x) >= mult * 0.9995:
            v = x / mult
            return f"{float(f'{v:.{digits}g}'):g} {p}{unit}".strip()
    return f"{x:.{digits}g} {unit}".strip()


# ---------------- standard values ----------------

_E = {
    "E3": [1.0, 2.2, 4.7],
    "E6": [1.0, 1.5, 2.2, 3.3, 4.7, 6.8],
    "E12": [1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2],
    "E24": [1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2,
            6.8, 7.5, 8.2, 9.1],
}
_E["E96"] = [1.00, 1.02, 1.05, 1.07, 1.10, 1.13, 1.15, 1.18, 1.21, 1.24, 1.27, 1.30, 1.33, 1.37, 1.40, 1.43, 1.47,
             1.50, 1.54, 1.58, 1.62, 1.65, 1.69, 1.74, 1.78, 1.82, 1.87, 1.91, 1.96, 2.00, 2.05, 2.10, 2.15, 2.21,
             2.26, 2.32, 2.37, 2.43, 2.49, 2.55, 2.61, 2.67, 2.74, 2.80, 2.87, 2.94, 3.01, 3.09, 3.16, 3.24, 3.32,
             3.40, 3.48, 3.57, 3.65, 3.74, 3.83, 3.92, 4.02, 4.12, 4.22, 4.32, 4.42, 4.53, 4.64, 4.75, 4.87, 4.99,
             5.11, 5.23, 5.36, 5.49, 5.62, 5.76, 5.90, 6.04, 6.19, 6.34, 6.49, 6.65, 6.81, 6.98, 7.15, 7.32, 7.50,
             7.68, 7.87, 8.06, 8.25, 8.45, 8.66, 8.87, 9.09, 9.31, 9.53, 9.76]
_E["E48"] = _E["E96"][::2]
_TOL = {"E3": "±40%", "E6": "±20%", "E12": "±10%", "E24": "±5%", "E48": "±2%", "E96": "±1%"}


def series_values(series: str, lo: float = 1.0, hi: float = 10e6) -> list[float]:
    """Every value of an E series between lo and hi."""
    base = _E.get(series.upper())
    if not base:
        raise ValueError(f"unknown series {series}; use E6, E12, E24, E48 or E96")
    out = []
    for dec in range(-13, 10):   # picofarads to gigaohms
        for b in base:
            v = float(f"{b * 10 ** dec:.6g}")
            if lo <= v <= hi:
                out.append(v)
    return out


def nearest(value: float, series: str = "E24") -> tuple[float, float]:
    """The standard values just below and just above value (equal if it is one)."""
    vals = series_values(series, value / 20, value * 20)
    below = max((v for v in vals if v <= value * (1 + 1e-9)), default=vals[0])
    above = min((v for v in vals if v >= value * (1 - 1e-9)), default=vals[-1])
    return below, above


# ---------------- colour code ----------------

COLORS = ["black", "brown", "red", "orange", "yellow", "green", "blue", "violet", "grey", "white"]
_ALIASES = {"gray": "grey", "purple": "violet", "blk": "black", "brn": "brown", "org": "orange", "yel": "yellow",
            "grn": "green", "blu": "blue", "vio": "violet", "gry": "grey", "wht": "white", "gld": "gold",
            "slv": "silver"}
_MULT = {**{c: 10 ** i for i, c in enumerate(COLORS)}, "gold": 0.1, "silver": 0.01}
_TOLC = {"brown": "±1%", "red": "±2%", "green": "±0.5%", "blue": "±0.25%", "violet": "±0.1%", "grey": "±0.05%",
         "gold": "±5%", "silver": "±10%", "none": "±20%"}


def bands_to_value(bands: list[str]) -> tuple[float, str]:
    b = [_ALIASES.get(x.strip().lower(), x.strip().lower()) for x in bands if x.strip()]
    if len(b) not in (3, 4, 5, 6):
        raise ValueError("give 3 to 6 bands, first band first")
    n_digits = 2 if len(b) <= 4 else 3
    digits, mult = b[:n_digits], b[n_digits]
    for d in digits:
        if d not in COLORS:
            raise ValueError(f"'{d}' isn't a digit colour")
    if mult not in _MULT:
        raise ValueError(f"'{mult}' isn't a multiplier colour")
    value = int("".join(str(COLORS.index(d)) for d in digits)) * _MULT[mult]
    tol = _TOLC.get(b[n_digits + 1], "?") if len(b) > n_digits + 1 else "±20%"
    return round(value, 6), tol


def value_to_bands(value: float, five_band: bool = False) -> list[str]:
    n = 3 if five_band else 2
    if value <= 0:
        raise ValueError("value must be above zero")
    exp = math.floor(math.log10(value)) - (n - 1)
    sig = round(value / 10 ** exp)
    if sig >= 10 ** n:   # rounding carried over (e.g. 9.99k)
        sig //= 10
        exp += 1
    if exp < -2 or exp > 9:
        raise ValueError("out of the colour code's range (0.1 Ω to 999 GΩ)")
    digits = [COLORS[int(c)] for c in str(sig).zfill(n)]
    mult = {-2: "silver", -1: "gold"}.get(exp, COLORS[exp] if exp >= 0 else "")
    return digits + [mult]


# ---------------- tools ----------------

@tool("Resistor colour code, either way: give a value (like 4.7k) to get its bands, or the bands (first band "
      "first) to get the value and tolerance.",
      value="Resistance, e.g. 4.7k, 220, 1M (leave empty when giving bands)",
      bands="Colours in order, e.g. ['yellow', 'violet', 'red', 'gold']",
      five_band="True for 5-band (1% precision) resistors")
def bench_resistor_colors(value: str = "", bands: list[str] | None = None, five_band: bool = False) -> str:
    if bands:
        v, tol = bands_to_value(bands)
        return f"{' '.join(bands)} = {fmt_si(v, 'Ω')} {tol}"
    if not value:
        return "Give a value (like 4.7k) or the bands."
    v = parse_si(value)
    b = value_to_bands(v, five_band)
    tol = "brown (±1%)" if five_band else "gold (±5%)"
    lo, hi = nearest(v, "E96" if five_band else "E24")
    note = "" if math.isclose(lo, v, rel_tol=1e-6) else (
        f" Not a standard {'E96' if five_band else 'E24'} value; nearest are {fmt_si(lo, 'Ω')} and {fmt_si(hi, 'Ω')}.")
    return f"{fmt_si(v, 'Ω')}: {' '.join(b)}, then {tol}.{note}"


@tool("Nearest standard resistor (or capacitor) values to a number you calculated, in an E series.",
      value="The value, e.g. 3.6k or 47n", series="E6, E12, E24 (5%, default), E48 or E96 (1%)")
def bench_standard_value(value: str, series: str = "E24") -> str:
    v = parse_si(value)
    lo, hi = nearest(v, series)
    if math.isclose(lo, v, rel_tol=1e-6):
        return f"{fmt_si(v)} is a standard {series.upper()} value."
    pick = lo if abs(lo - v) <= abs(hi - v) else hi
    return (f"{series.upper()} ({_TOL.get(series.upper(), '')}): {fmt_si(lo)} ({(lo - v) / v:+.1%}) or "
            f"{fmt_si(hi)} ({(hi - v) / v:+.1%}). Closest: {fmt_si(pick)}.")


def best_dividers(vin: float, vout: float, series: str = "E24", lo: float = 1e3, hi: float = 1e5,
                  load: float = 0.0, top: int = 3) -> list[dict]:
    if not 0 < vout < vin:
        raise ValueError("Vout must be between 0 and Vin")
    vals = series_values(series, lo, hi)
    found = []
    for r1, r2 in itertools.product(vals, vals):
        r2e = r2 * load / (r2 + load) if load else r2
        out = vin * r2e / (r1 + r2e)
        err = (out - vout) / vout
        found.append({"r1": r1, "r2": r2, "vout": out, "err": err, "current": vin / (r1 + r2e)})
    # most accurate first; among near-ties, the larger pair (less current wasted)
    found.sort(key=lambda d: (round(abs(d["err"]), 4), -(d["r1"] + d["r2"])))
    out, seen = [], set()
    for d in found:
        key = round(d["r2"] / d["r1"], 6)
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
        if len(out) == top:
            break
    return out


@tool("Design a voltage divider from standard resistors: the best R1 (top) / R2 (bottom) pairs for a target "
      "output, with the real output, error and current. For an ADC input, a level shift or a feedback network.",
      vin="Input voltage, e.g. 5 or 12", vout="Wanted output voltage, e.g. 3.3",
      series="E12, E24 (default) or E96", min_ohms="Smallest resistor to use (default 1k)",
      max_ohms="Largest resistor to use (default 100k)", load_ohms="Load on the output, if any (0 = none)")
def bench_divider(vin: str, vout: str, series: str = "E24", min_ohms: str = "1k", max_ohms: str = "100k",
                  load_ohms: str = "0") -> str:
    vi, vo = parse_si(vin), parse_si(vout)
    res = best_dividers(vi, vo, series, parse_si(min_ohms), parse_si(max_ohms), parse_si(load_ohms))
    lines = [f"{fmt_si(vi, 'V')} -> {fmt_si(vo, 'V')} with {series.upper()} resistors (Vout = Vin·R2/(R1+R2)):"]
    for i, d in enumerate(res, 1):
        lines.append(f"{i}. R1 {fmt_si(d['r1'], 'Ω')}, R2 {fmt_si(d['r2'], 'Ω')}: {d['vout']:.4g} V "
                     f"({d['err']:+.2%}), draws {fmt_si(d['current'], 'A')}")
    return "\n".join(lines)


@tool("Series resistor for an LED: the value, the nearest standard one above it, the real current and the "
      "resistor's power (and whether a 1/4 W part is enough).",
      supply="Supply voltage, e.g. 5 or 3V3", led_v="LED forward voltage (red ~2, green/blue/white ~3)",
      led_ma="LED current in mA (often 10 to 20)", count="LEDs in series on this resistor (default 1)")
def bench_led_resistor(supply: str, led_v: str = "2", led_ma: str = "15", count: int = 1) -> str:
    vs, vf, i = parse_si(supply), parse_si(led_v) * max(1, int(count)), _milli(led_ma) / 1000
    if i <= 0:
        return "LED current must be above zero."
    drop = vs - vf
    if drop <= 0:
        return f"{fmt_si(vs, 'V')} isn't enough to light {count} LED(s) at {fmt_si(vf, 'V')}; you need a higher supply."
    r = drop / i
    _, std = nearest(r, "E24")
    real_i = drop / std
    p = drop * real_i
    rating = "1/4 W is fine" if p < 0.125 else ("use a 1/2 W part" if p < 0.25 else "use a 1 W part or more")
    return (f"R = ({fmt_si(vs, 'V')} − {fmt_si(vf, 'V')}) / {fmt_si(i, 'A')} = {fmt_si(r, 'Ω')}. "
            f"Use {fmt_si(std, 'Ω')} (E24): {real_i * 1000:.3g} mA, the resistor burns {fmt_si(p, 'W')} ({rating}).")


@tool("Ohm's law and power: give any two of voltage, current, resistance and power, get the other two.",
      volts="Voltage, e.g. 12", amps="Current, e.g. 20m or 1.5", ohms="Resistance, e.g. 4.7k", watts="Power, e.g. 0.25")
def bench_ohms_law(volts: str = "", amps: str = "", ohms: str = "", watts: str = "") -> str:
    given = {k: parse_si(v) for k, v in (("V", volts), ("I", amps), ("R", ohms), ("P", watts)) if str(v).strip()}
    if len(given) != 2:
        return "Give exactly two of volts, amps, ohms and watts."
    V, I, R, P = given.get("V"), given.get("I"), given.get("R"), given.get("P")
    try:
        if V is not None and I is not None:
            R, P = V / I, V * I
        elif V is not None and R is not None:
            I = V / R
            P = V * I
        elif V is not None and P is not None:
            I = P / V
            R = V / I
        elif I is not None and R is not None:
            V = I * R
            P = V * I
        elif I is not None and P is not None:
            V = P / I
            R = V / I
        else:
            V = math.sqrt(P * R)
            I = V / R
    except ZeroDivisionError:
        return "One of those is zero, so the others can't be worked out."
    return f"V = {fmt_si(V, 'V')}, I = {fmt_si(I, 'A')}, R = {fmt_si(R, 'Ω')}, P = {fmt_si(P, 'W')}"


@tool("RC circuit numbers: time constant, -3 dB cutoff of an RC filter, and how long to charge to a level. "
      "Give R and C; or R or C plus a target cutoff frequency to get the missing part.",
      ohms="R, e.g. 10k", farads="C, e.g. 100n or 4.7u", cutoff_hz="Target cutoff frequency, e.g. 1k (optional)")
def bench_rc(ohms: str = "", farads: str = "", cutoff_hz: str = "") -> str:
    R = parse_si(ohms) if str(ohms).strip() else None
    C = parse_si(farads) if str(farads).strip() else None
    fc = parse_si(cutoff_hz) if str(cutoff_hz).strip() else None
    if fc and (R is None) != (C is None):
        if R is None:
            R = 1 / (2 * math.pi * fc * C)
            _, std = nearest(R, "E24")
            return (f"R = 1/(2π·f·C) = {fmt_si(R, 'Ω')}; nearest E24 above is {fmt_si(std, 'Ω')}, giving "
                    f"{fmt_si(1 / (2 * math.pi * std * C), 'Hz')}.")
        C = 1 / (2 * math.pi * fc * R)
        lo, hi = nearest(C, "E12")
        pick = lo if abs(lo - C) <= abs(hi - C) else hi
        return (f"C = 1/(2π·f·R) = {fmt_si(C, 'F')}; nearest E12 is {fmt_si(pick, 'F')}, giving "
                f"{fmt_si(1 / (2 * math.pi * R * pick), 'Hz')}.")
    if R is None or C is None:
        return "Give R and C, or one of them plus cutoff_hz."
    tau = R * C
    return (f"τ = RC = {fmt_si(tau, 's')}; cutoff fc = 1/(2πRC) = {fmt_si(1 / (2 * math.pi * tau), 'Hz')}. "
            f"Charging: 63% at 1τ, 90% at {fmt_si(2.303 * tau, 's')}, 99% at {fmt_si(4.605 * tau, 's')}.")


@tool("How long a battery lasts: capacity, the active draw, and optionally a sleep draw and how much of the time "
      "it's active (for an ESP32 or Arduino project that sleeps between readings).",
      capacity_mah="Battery capacity in mAh, e.g. 2000", active_ma="Current while running in mA, e.g. 80",
      sleep_ma="Current while asleep in mA, e.g. 0.01 (default 0)", active_percent="Percent of time awake (default 100)",
      derate_percent="Usable share of the rated capacity (default 85)")
def bench_battery_life(capacity_mah: str, active_ma: str, sleep_ma: str = "0", active_percent: str = "100",
                       derate_percent: str = "85") -> str:
    cap = _milli(capacity_mah) * parse_si(derate_percent) / 100
    duty = min(max(parse_si(active_percent) / 100, 0.0), 1.0)
    avg = _milli(active_ma) * duty + _milli(sleep_ma) * (1 - duty)
    if avg <= 0:
        return "Average draw is zero, so it would last forever; check the numbers."
    hours = cap / avg
    span = (f"{hours:.3g} hours" if hours < 48 else f"{hours / 24:.3g} days" if hours < 24 * 90
            else f"{hours / 24 / 30.4:.3g} months")
    return (f"Average draw {avg:.4g} mA; {cap:.4g} mAh usable -> about {span}. "
            f"(Self-discharge and regulator losses aren't counted.)")
