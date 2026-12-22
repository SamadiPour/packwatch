"""Expressions, alert rules, event detection, configuration."""

from __future__ import annotations

import pytest

from packwatch.config import ConfigError, from_dict
from packwatch.core.alerts import AlertEngine, parse_duration
from packwatch.core.events import EventDetector, merge_settings, settings_diff
from packwatch.core.expr import ExprError, Expression
from packwatch.model import ProtectionCounters, Severity, Snapshot


def snap(**kw) -> Snapshot:
    base = dict(device_id="d", voltage=52.0, current=-10.0, soc=50.0, cells=[3300, 3310, 3290, 3305],
                charge_fet=True, discharge_fet=True, temps=[25.0, 26.0])
    base.update(kw)
    return Snapshot(**base)


@pytest.mark.parametrize("text,expected", [
    ("cell_spread > 15", True),
    ("cell_spread > 25", False),
    ("soc < 60 and current < 0", True),
    ("soc > 60 or temp_max >= 26", True),
    ("not discharge_fet", False),
    ("discharge_fet == true", True),
    ("cell[3] < 3295", True),
    ("cell3 == 3290", True),
    ("(cell_max - cell_min) == 20", True),
    ("status == \"unknown\"", True),
    ("faults", False),
    ("temp_mos > 50", False),  # missing value: false
    ("not temp_mos", False),  # missing value stays false even negated
    ("power < -500", True),
    ("-current > 5", True),
])
def test_expressions(text, expected):
    assert Expression(text).evaluate(snap().metric) is expected


@pytest.mark.parametrize("bad", ["soc >", "soc ** 2", "(soc > 1", "import os", "soc > 1 1"])
def test_expression_errors(bad):
    with pytest.raises(ExprError):
        Expression(bad)


def test_durations():
    assert parse_duration("90s") == 90 and parse_duration("2m") == 120 and parse_duration("1h30m") == 5400
    assert parse_duration("0") == 0 and parse_duration(5) == 5


def test_alert_for_repeat_resolve(make_config):
    cfg = make_config(alerts=[{"name": "spread", "when": "cell_spread > 50", "for": "60s", "repeat": "120s"}],
                      alerting={"builtin": False})
    eng = AlertEngine(cfg)
    bad = [3300, 3400, 3300, 3300]
    assert eng.evaluate(snap(ts=0, cells=bad)) == []
    assert eng.evaluate(snap(ts=30, cells=bad)) == []
    fired = eng.evaluate(snap(ts=61, cells=bad))
    assert len(fired) == 1 and fired[0][0].data["state"] == "firing"
    assert eng.evaluate(snap(ts=100, cells=bad)) == []
    assert eng.evaluate(snap(ts=190, cells=bad))[0][0].data["state"] == "repeat"
    resolved = eng.evaluate(snap(ts=200))
    assert resolved[0][0].data["state"] == "resolved" and resolved[0][0].severity == Severity.INFO


def test_builtin_rules(make_config):
    eng = AlertEngine(make_config())
    assert eng.evaluate(snap(ts=-5, faults=["full-charge protection"], alarms=["full-charge protection"])) == []
    fired = eng.evaluate(snap(ts=0, faults=["cell under-voltage", "full-charge protection"]))
    msg = next(e.message for e, _ in fired if "protection" in e.message)
    assert msg == "BMS protection active: cell under-voltage"  # names, not the rule text; benign flag left out
    fired = eng.evaluate(snap(ts=1, discharge_fet=False))
    fired += eng.evaluate(snap(ts=20, discharge_fet=False))
    assert any("Discharge switch off" in e.message for e, _ in fired)


def test_summary_never_clears_a_rule(make_config):
    """A summary has no alarms, protection bits or single cells: rules that read them stay active through it
    (a link that drops full readings is not a recovery) and clear on the next full reading."""
    eng = AlertEngine(make_config(alerts=[{"name": "alarm", "when": "serious_alarms"},
                                          {"name": "protection", "when": "serious_faults or protection_bits"},
                                          {"name": "cell", "when": "cell[2] > 3400"}],
                                  alerting={"builtin": False}))
    fired = eng.evaluate(snap(ts=0, alarms=["cell over-voltage"], protection_bits=4, cells=[3300, 3450, 3300, 3300]))
    assert [e.data["state"] for e, _ in fired] == ["firing"] * 3
    assert eng.evaluate(snap(ts=60, source="summary", cells=[], temps=[], fault_bits=0)) == []
    resolved = eng.evaluate(snap(ts=90))
    assert sorted(e.message for e, _ in resolved) == ["alarm: resolved", "cell: resolved", "protection: resolved"]


def test_summary_fires_on_what_it_carries(make_config):
    eng = AlertEngine(make_config(alerts=[{"name": "protection", "when": "serious_faults or protection_bits"},
                                          {"name": "no alarm", "when": "not alarms"}],
                                  alerting={"builtin": False}))
    fired = eng.evaluate(snap(ts=0, source="summary", cells=[], temps=[], faults=["cell over-voltage"]))
    assert [e.message for e, _ in fired] == ["protection: cell over-voltage"]  # missing alarms: not "no alarm"


def test_full_charge_protection_is_info():
    d = EventDetector()
    d.snapshot(snap(ts=0))
    ev = d.snapshot(snap(ts=1, faults=["full-charge protection"]))
    assert ev[0].kind == "protection" and ev[0].severity == Severity.INFO


def test_event_detector():
    d = EventDetector()
    assert d.snapshot(snap(ts=0, charge_current_limit=100.0, cycles=5)) == []
    ev = d.snapshot(snap(ts=1, faults=["cell under-voltage"], discharge_fet=False, charge_current_limit=0.0,
                         discharge_current_limit=None, cycles=6))
    kinds = {e.kind for e in ev}
    assert {"protection", "switch", "limit", "cycles"} <= kinds
    assert any(e.severity == Severity.CRITICAL for e in ev)
    ev = d.snapshot(snap(ts=2, charge_current_limit=0.0, cycles=6))
    assert any(e.message.startswith("protection cleared") for e in ev)
    # a summary does not compare against a full reading
    assert d.snapshot(snap(ts=3, source="summary", cells=[], faults=[])) == []


def test_counter_events():
    d = EventDetector()
    changed, ev = d.counters_changed("d", ProtectionCounters({"cell under-voltage": 1}), 0)
    assert changed and ev == []
    changed, ev = d.counters_changed("d", ProtectionCounters({"cell under-voltage": 1}), 1)
    assert not changed
    changed, ev = d.counters_changed("d", ProtectionCounters({"cell under-voltage": 2}), 2)
    assert changed and ev[0].severity == Severity.CRITICAL and "1 -> 2" in ev[0].message


def test_settings_diff():
    assert settings_diff(None, {"a": 1}) == []
    assert settings_diff({"a": 1, "b": {"c": 2}}, {"a": 1, "b": {"c": 3}}) == ["b.c: 2 -> 3"]
    # a section one side lacks was not read then: neither its loss nor its return is a change
    assert settings_diff({"pack": {"c": 2}, "raw": "00"}, {"raw": "00"}) == []
    assert settings_diff({"raw": "00"}, {"pack": {"c": 2}, "raw": "01"}) == ["raw: 00 -> 01"]
    # measured values that share a block with settings have their own events
    assert settings_diff({"capacity": {"cycles": 3, "soh": 100, "rated_ah": 100}},
                         {"capacity": {"cycles": 4, "soh": 99, "rated_ah": 102}}) == ["capacity.rated_ah: 100 -> 102"]


def test_merge_settings_keeps_unread_sections():
    assert merge_settings(None, {"a": 1}) == {"a": 1}
    assert merge_settings({"pack": {"c": 2}, "raw": "00"}, {"raw": "01"}) == {"pack": {"c": 2}, "raw": "01"}
    # an undecodable reply never replaces a decoded one, but is kept when nothing better is known
    assert merge_settings({"pack": {"c": 2}}, {"pack_raw": "ff"}) == {"pack": {"c": 2}}
    assert merge_settings({"pack_raw": "ff"}, {"pack": {"c": 2}}) == {"pack": {"c": 2}}
    assert merge_settings(None, {"pack_raw": "ff"}) == {"pack_raw": "ff"}


def test_config_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("PW_SECRET", "s3cret")
    cfg = from_dict({"devices": [{"id": "a", "transport": "tcp", "address": "h:1"}],
                     "mqtt": {"password": "env:PW_SECRET"}})
    assert cfg.mqtt.password == "s3cret" and cfg.devices[0].name == "a"
    secret = tmp_path / "s"
    secret.write_text("filesecret\n")
    assert from_dict({"influxdb": {"token": f"file:{secret}"}}).influxdb.token == "filesecret"
    for bad in (
        {"devices": [{"id": "a", "transport": "pigeon", "address": "x"}]},
        {"devices": [{"id": "a", "transport": "tcp", "address": "nohostport"}]},
        {"devices": [{"id": "a b", "transport": "ble", "address": "x"}]},
        {"devices": [{"id": "a", "transport": "ble", "address": "x"}, {"id": "a", "transport": "ble", "address": "y"}]},
        {"wifi": {"cloud": "always"}},
        {"web": {"bogus": 1}},
        {"storage": {"retention_days": "ten"}},
        {"alerts": [{"name": "x", "when": "soc < 1", "notify": ["nobody"]}]},
    ):
        with pytest.raises(ConfigError):
            from_dict(bad)


def test_example_config_is_valid():
    import tomllib
    from importlib import resources
    data = tomllib.loads(resources.files("packwatch.cli").joinpath("example.toml").read_text(encoding="utf-8"))
    cfg = from_dict(data)
    assert cfg.devices[0].transport == "simulator"
