"""Splits a byte stream (Bluetooth notifications, serial, TCP) into complete BMS frames.

Bluetooth delivers replies in chunks of about 20 bytes, serial lines may carry noise: the
assembler buffers bytes, recognises the start of classic (DD ..), UP (<addr> <fc> ..) and
product-info (3B 3C) frames, waits until the declared length is in, checks the checksum, and
drops one byte to resynchronise when something does not validate.
"""

from __future__ import annotations

from collections.abc import Iterator

from . import classic, product_info, up

MAX_BUFFER = 4096


class FrameAssembler:
    def __init__(self) -> None:
        self.buf = bytearray()
        self.dropped = 0

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        if len(self.buf) > MAX_BUFFER:
            self.dropped += len(self.buf) - MAX_BUFFER
            del self.buf[:-MAX_BUFFER]
        return list(self._frames())

    def _frames(self) -> Iterator[bytes]:
        while self.buf:
            n = self._candidate_length()
            if n == -1:  # not a frame start here
                del self.buf[0]
                self.dropped += 1
                continue
            if n is None or len(self.buf) < n:
                return  # wait for more
            frame = bytes(self.buf[:n])
            if self._valid(frame):
                del self.buf[:n]
                yield frame
            else:
                del self.buf[0]
                self.dropped += 1

    def _candidate_length(self) -> int | None:
        b = self.buf
        if b[0] == classic.START:
            if len(b) >= 2 and b[1] not in classic.READ_REGISTERS and b[1] != classic.READ:
                return -1
            return classic.frame_length(bytes(b[:4]))
        if b[0] == 0x3B:
            if len(b) >= 2 and b[1] != 0x3C:
                return -1
            return product_info.frame_length(bytes(b[:12]))
        if 0x01 <= b[0] <= 0x10 or b[0] == 0xFF:
            if len(b) >= 2 and b[1] not in up.KNOWN_FUNCTIONS:
                return -1
            n = up.frame_length(bytes(b[:8]))
            if n is not None and n > 1024:
                return -1
            return n
        return -1

    @staticmethod
    def _valid(frame: bytes) -> bool:
        if frame[0] == classic.START:
            return classic.parse_reply(frame) is not None
        if frame[0] == 0x3B:
            return product_info.is_frame(frame)
        return up.parse(frame) is not None
