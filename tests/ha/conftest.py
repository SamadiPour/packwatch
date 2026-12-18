"""Fixtures for the Home Assistant integration tests.

These run only where Home Assistant and pytest-homeassistant-custom-component are installed (a
separate virtualenv, see docs/home-assistant.md); elsewhere the directory is skipped.
All data comes from packwatch's simulator.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

try:
    import pytest_homeassistant_custom_component  # noqa: F401
except ImportError:
    collect_ignore_glob = ["test_*.py"]
else:
    ROOT = Path(__file__).resolve().parents[2]
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))  # makes custom_components importable

    from homeassistant.core import HomeAssistant

    from packwatch.simulator import SimTcpServer

    @pytest.fixture(autouse=True)
    def auto_enable_custom_integrations(enable_custom_integrations: None) -> Iterator[None]:
        yield

    @pytest.fixture(autouse=True)
    def local_sockets(socket_enabled: None) -> Iterator[None]:
        """The simulator and the embedded server listen on 127.0.0.1."""
        yield

    @pytest.fixture(autouse=True)
    def no_bluetooth_stack(hass: HomeAssistant) -> Iterator[None]:
        """The manifest depends on bluetooth_adapters; the tests use TCP and Wi-Fi only."""
        hass.config.components.add("bluetooth_adapters")
        yield

    @pytest.fixture
    async def sim_bms() -> AsyncIterator[SimTcpServer]:
        """A simulated UP-series BMS behind a TCP port, like a serial-to-network bridge."""
        server = SimTcpServer()
        await server.start()
        yield server
        await server.close()
