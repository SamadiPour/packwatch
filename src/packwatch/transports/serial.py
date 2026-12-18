"""Serial link (USB-UART or USB-RS485 adapter on the BMS's UART/RS485 port). Needs `pyserial`
(`pip install packwatch[serial]`). Classic boards use the UART at 9600 8N1; UP boards answer UP
frames on RS485/RS232 at 9600 (some firmware 19200)."""

from __future__ import annotations

import asyncio
import contextlib
import threading

from .base import LinkError, StreamLink


class SerialLink(StreamLink):
    kind = "serial"

    def __init__(self, port: str, baudrate: int = 9600, name: str = "") -> None:
        super().__init__(name or port)
        self.port, self.baudrate = port, baudrate
        self._ser = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def connected(self) -> bool:
        return self._ser is not None and self._ser.is_open

    async def connect(self) -> None:
        try:
            import serial
        except ImportError as e:
            raise LinkError("serial support needs pyserial: pip install 'packwatch[serial]'") from e
        self._loop = asyncio.get_running_loop()
        try:
            self._ser = await asyncio.to_thread(serial.Serial, self.port, self.baudrate, timeout=0.2)
        except Exception as e:
            raise LinkError(f"cannot open {self.port}: {e}") from e
        self._stop.clear()
        self._thread = threading.Thread(target=self._reader, name=f"serial-{self.port}", daemon=True)
        self._thread.start()

    def _reader(self) -> None:
        ser, loop = self._ser, self._loop
        assert ser is not None and loop is not None
        while not self._stop.is_set():
            try:
                data = ser.read(256)
            except Exception:
                break
            if data:
                loop.call_soon_threadsafe(self._on_bytes, bytes(data))

    async def _write(self, data: bytes) -> None:
        if not self._ser:
            raise LinkError("not connected")
        await asyncio.to_thread(self._ser.write, data)

    async def close(self) -> None:
        self._stop.set()
        if self._thread:
            await asyncio.to_thread(self._thread.join, 1.0)
        if self._ser:
            with contextlib.suppress(Exception):
                self._ser.close()
        self._ser = None
