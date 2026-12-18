# Development

| Task | Command |
|---|---|
| Set up | `uv venv && uv pip install -e ".[dev,ble]"` |
| Tests | `pytest` (Home Assistant tests are skipped here) |
| Lint, types | `ruff check src tests custom_components && mypy` |
| Coverage | `coverage run -m pytest && coverage report` |
| Dashboard with fake data | `packwatch demo --port 8080` |
| Static demo (GitHub Pages) | `python scripts/build_pages.py` writes `site/`; serve it with `python -m http.server -d site`. The `Demo` workflow publishes it on every change to `src/packwatch/` |
| Simulated hardware | `packwatch simulate tcp --listen 127.0.0.1:8899` then `packwatch read --tcp 127.0.0.1:8899`; `packwatch simulate module --server 127.0.0.1:1883` against `packwatch wifi` |
| Decode a frame | `packwatch decode 01781000...` |
| Home Assistant tests | `uv venv --python 3.13 .havenv && uv pip install --python .havenv -e . pytest-homeassistant-custom-component`, then `.havenv/bin/python -m pytest -o addopts="" tests/ha` |
| Build | `uv build` |
| Release | Tag `vX.Y.Z`; the release workflow publishes to PyPI (trusted publishing) and GHCR |

## Layout

```
src/packwatch/
  protocol/     sans-I/O frames: classic, up, product_info, wifi_frames, assembler, safety, checksum
  transports/   ble, serial, tcp, wifi/ (mqtt codec, link, server, cloud relay, broker, dns)
  drivers/      JbdDriver
  core/         app, device runner, bus, events, alerts, expr, analytics
  storage/      db (SQLite), schema, rollup, export
  sinks/        mqtt (+ HA discovery), influx, prometheus
  web/          HTTP server, API, static dashboard
  simulator/    battery model, BMS, Wi-Fi module, TCP bridge, in-process link
  cli/          command line
custom_components/packwatch/   Home Assistant integration
tests/                         pytest (asyncio), synthetic data only
scripts/build_pages.py         static dashboard demo (GitHub Pages)
```

## Testing against hardware without risk

Every frame goes through `protocol.safety.check_read_only`. To see exactly what is sent, enable raw
frame storage (`storage.raw_retention_days`) and look at the BMS page or `/api/v1/devices/<id>/raw`.
