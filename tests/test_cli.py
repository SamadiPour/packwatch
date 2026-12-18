"""Command line."""

from __future__ import annotations

import json

from packwatch.cli.main import main, parse_time
from packwatch.protocol import classic
from packwatch.simulator import SimBms


def test_version(capsys):
    try:
        main(["--version"])
    except SystemExit as e:
        assert e.code == 0
    assert "packwatch" in capsys.readouterr().out


def test_decode(capsys):
    frame = SimBms().handle(classic.read_request(4))
    assert main(["decode", frame.hex()]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["type"] == "classic reply" and len(out["cells_mv"]) == 16


def test_read_simulator_json(capsys):
    assert main(["read", "--simulator", "--what", "all", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["protocol"] == "up" and len(out["status"]["cells"]) == 16 and out["settings"]["pack"]


def test_config_init_check(tmp_path, capsys):
    p = tmp_path / "pw.toml"
    assert main(["config", "init", str(p)]) == 0
    assert main(["config", "check", str(p)]) == 0
    assert "ok:" in capsys.readouterr().out


def test_export_empty_db(tmp_path, capsys):
    db = tmp_path / "x.db"
    assert main(["export", "--db", str(db), "--format", "csv"]) == 0
    assert capsys.readouterr().out.startswith("time,ts,device_id")
    assert main(["db", "info", "--db", str(db)]) == 0


def test_parse_time():
    assert parse_time("2026-01-31") > 1.7e9
    assert abs(parse_time("1h") - (parse_time("now") - 3600)) < 2
    assert parse_time(None, 5) == 5
