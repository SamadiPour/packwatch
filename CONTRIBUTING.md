# Contributing

Thanks for helping. Quick start:

```bash
git clone https://github.com/SamadiPour/packwatch && cd packwatch
uv venv && uv pip install -e ".[dev,ble]"     # or: python -m venv .venv && pip install -e ".[dev,ble]"
pytest                                        # about 10 s, no hardware needed
ruff check src tests custom_components && mypy
packwatch demo                                # dashboard with simulated batteries
```

Ground rules:

- **Read-only, always.** No code may build or send a frame that changes a BMS. `tests/test_safety.py`
  enforces this; changes to `protocol/safety.py` need a test for every new frame they allow.
- **No real identifiers in the repository.** Test data comes from the simulator or hand-built frames.
  Never commit captured frames that contain serial numbers, MAC addresses, module IDs, Wi-Fi names or IPs.
- **Standard library in the core.** New dependencies go into an extra (`ble`, `serial`, `parquet`, …).
- **Protocol facts need a source.** Cite where an offset comes from and whether it was verified on a board
  (`docs/protocol/`).
- Keep the protocol layer sans-I/O and covered by byte-level tests.

New board? Run `packwatch read --what all --json`, remove the serial, and open a "New board" issue with
raw frames from the dashboard's BMS page.

Home Assistant integration tests need Home Assistant itself; see [docs/development.md](docs/development.md).
