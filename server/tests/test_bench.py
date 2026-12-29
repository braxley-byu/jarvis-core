"""The bench: electronics maths for labs and builds, checked against values worked out by hand."""
import re

import pytest

from abilities import bench as b
from core import brain


@pytest.mark.parametrize("text,want", [
    ("4.7k", 4700), ("4k7", 4700), ("10M", 10e6), ("1meg", 1e6), ("100n", 1e-7), ("2.2uF", 2.2e-6),
    ("3V3", 3.3), ("330R", 330), ("4R7", 4.7), ("1.5mA", 1.5e-3), ("220", 220), ("15 kΩ", 15e3), ("2Ah", 2),
    (47, 47.0),
])
def test_parse_si(text, want):
    assert b.parse_si(text) == pytest.approx(want)


def test_parse_si_rejects_nonsense():
    with pytest.raises(ValueError):
        b.parse_si("banana")
    with pytest.raises(ValueError):
        b.parse_si("")


def test_milli_reads_bare_numbers_as_milli():
    assert b._milli("15") == pytest.approx(15)
    assert b._milli("15mA") == pytest.approx(15)
    assert b._milli("0.015A") == pytest.approx(15)
    assert b._milli("2.5Ah") == pytest.approx(2500)
    assert b._milli("2000mAh") == pytest.approx(2000)


def test_fmt_si():
    assert b.fmt_si(4700, "Ω") == "4.7 kΩ"
    assert b.fmt_si(1.5e-5, "A") == "15 µA"
    assert b.fmt_si(1e-12, "F") == "1 pF"
    assert b.fmt_si(0, "V") == "0 V"


def test_series_tables():
    assert len(b.series_values("E24", 1, 9.99)) == 24
    assert len(b.series_values("E96", 1, 9.99)) == 96
    assert 4.7 in b.series_values("E12", 1, 9.99)
    assert b.series_values("E24", 1e-12, 9.99e-12)  # picofarads are covered


def test_nearest_brackets_the_value():
    assert b.nearest(150, "E24") == (150, 150)
    assert b.nearest(1.59e-8, "E12") == pytest.approx((1.5e-8, 1.8e-8))
    lo, hi = b.nearest(5000, "E24")
    assert lo == 4700 and hi == 5100


def test_colour_code_both_ways():
    assert b.value_to_bands(4700) == ["yellow", "violet", "red"]
    assert b.value_to_bands(10) == ["brown", "black", "black"]
    assert b.value_to_bands(4.7) == ["yellow", "violet", "gold"]
    assert b.bands_to_value(["brown", "black", "orange", "gold"])[0] == 10e3
    assert b.bands_to_value(["brown", "black", "black", "red", "brown"])[0] == 10e3
    out = b.bench_resistor_colors(value="4.7k")
    assert "yellow violet red" in out
    with pytest.raises(ValueError):
        b.bench_resistor_colors(bands=["pink", "red", "red"])


def test_divider_hits_the_target():
    for vin, vout, series in ((5, 3.3, "E24"), (12, 3.3, "E96"), (3.3, 1.1, "E24")):
        best = b.best_dividers(vin, vout, series)
        assert best, (vin, vout)
        r1, r2 = best[0]["r1"], best[0]["r2"]
        got = vin * r2 / (r1 + r2)
        assert abs(got - vout) / vout < 0.01
        allowed = b.series_values(series, 1e3, 1e5)
        assert r1 in allowed and r2 in allowed
    assert "R1" in b.bench_divider("5", "3.3")


def test_led_resistor_rounds_up_to_a_safe_value():
    out = b.bench_led_resistor("5", "2", "20")
    assert "150 Ω" in out
    out = b.bench_led_resistor("3.3", "2", "15")  # 86.7 Ω isn't a standard value, so the next one up
    assert "91 Ω" in out


def test_ohms_law_any_two():
    assert "22.7 mA" in b.bench_ohms_law(volts="5", ohms="220")
    assert "220 Ω" in b.bench_ohms_law(volts="5", amps="22.7m")
    assert "1 W" in b.bench_ohms_law(volts="10", amps="0.1")


def test_rc():
    out = b.bench_rc(ohms="10k", farads="100n")
    assert "1 ms" in out and "159 Hz" in out
    out = b.bench_rc(ohms="10k", cutoff_hz="1k")
    assert "15.9 nF" in out


def test_battery_life():
    out = b.bench_battery_life("2000", "80")
    assert "21.2 hours" in out
    out = b.bench_battery_life("2Ah", "80mA")
    assert "21.2 hours" in out
    out = b.bench_battery_life("2000", "80", "0.01", "2")
    assert "days" in out


def test_bench_tools_are_in_the_maker_group_and_reachable():
    pats, _ = brain.TOOL_GROUPS["maker"]
    assert "bench_*" in pats
    assert "bench_*" in brain.LEAD_CORE_TOOLS
    hint = brain.GROUP_HINTS["maker"]
    for ask in ("what colour bands is a 4.7k resistor", "design a voltage divider for 3.3 V",
                "how long will my battery life be at 80 mA", "resistor for an LED on 5V"):
        assert re.search(hint, ask.lower()), ask
