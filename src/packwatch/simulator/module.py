"""A simulated JBD Wi-Fi module: connects to an MQTT server as the real module does, logs in until
answered, publishes the BMS's summary every `summary_seconds`, and passes `9B 06` requests to a
simulated BMS. Like the real module it tags the BMS's next answer with the latest request ID."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from ..protocol import product_info
from ..protocol import wifi_frames as wf
from ..transports.wifi.mqtt import MqttClient
from .bms import SIM_FIRMWARE, SIM_MODEL, SIM_SERIAL, SimBms

log = logging.getLogger(__name__)

SIM_MAC = bytes.fromhex("020000000001")  # locally administered, not a real vendor address
SIM_CLIENT_ID = "000001SIMULATED"


class SimModule:
    def __init__(self, host: str, port: int, bms: SimBms | None = None, *, client_id: str = SIM_CLIENT_ID,
                 summary_seconds: float = 60.0, login_seconds: float = 7.0, username: str = "module",
                 password: str = "module-secret", reply_delay: float = 0.05) -> None:  # noqa: S107
        self.host, self.port = host, port
        self.bms = bms or SimBms()
        self.client_id = client_id
        self.prefix = f"/bms_wifi/{client_id}/"
        self.summary_seconds, self.login_seconds = summary_seconds, login_seconds
        self.username, self.password = username, password
        self.reply_delay = reply_delay
        self.client: MqttClient | None = None
        self.logged_in = asyncio.Event()
        self.serial = 0
        self.received: list[tuple[str, bytes]] = []
        self._tasks: list[asyncio.Task] = []

    def _next(self) -> int:
        self.serial = (self.serial + 1) & 0xFFFF
        return self.serial

    async def _pub(self, suffix: str, frame: bytes) -> None:
        assert self.client
        await self.client.publish(self.prefix + suffix, wf.to_text(frame))

    async def start(self) -> None:
        self.client = MqttClient(self.host, self.port, client_id=self.client_id, username=self.username,
                                 password=self.password, keepalive=120)
        self.client.on_message = self._on_message
        await self.client.connect()
        await self.client.subscribe([self.prefix + "device/login/reply", self.prefix + "plat/cmd",
                                     self.prefix + "plat/passthrough"])
        self._tasks = [asyncio.create_task(self._login_loop()), asyncio.create_task(self._summary_loop())]

    async def _login_loop(self) -> None:
        content = wf.build_login(SIM_MAC, "JBD.SIM.01.000", f"JBD-{SIM_MODEL}", "simulated-wifi")
        while not self.logged_in.is_set():
            await self._pub("device/login", wf.wrap_short(content, self._next(), wf.TYPE_LOGIN))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.logged_in.wait(), self.login_seconds)
        info = product_info.build_reply(SIM_MODEL, SIM_FIRMWARE, SIM_SERIAL)
        await self._pub("device/info", wf.wrap(info, self._next(), wf.TYPE_INFO))

    async def _summary_loop(self) -> None:
        await self.logged_in.wait()
        while True:
            await self._pub("device/passthrough", wf.wrap(self.bms.summary_frame(), self._next(), wf.TYPE_FORWARD))
            await asyncio.sleep(self.summary_seconds)

    async def _on_message(self, topic: str, payload: bytes) -> None:
        suffix = topic[len(self.prefix):]
        self.received.append((suffix, payload))
        m = wf.unwrap(wf.to_bytes(payload))
        if suffix == "device/login/reply":
            if m and m.kind == wf.TYPE_LOGIN:
                self.logged_in.set()
            return
        if suffix == "plat/passthrough" and m and m.kind == wf.TYPE_REQUEST and len(m.content) > 4:
            frame, rid = m.content[:-4], m.content[-4:]
            reply = self.bms.handle(frame)
            if reply is not None:
                await asyncio.sleep(self.reply_delay)
                await self._pub("plat/passthrough/reply", wf.wrap(reply + rid, self._next(), wf.TYPE_REQUEST))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        if self.client:
            await self.client.close()
