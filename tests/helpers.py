"""Test helpers."""

from __future__ import annotations

import asyncio


async def wait_for(predicate, timeout: float = 10.0, step: float = 0.05):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if predicate():
            return True
        await asyncio.sleep(step)
    raise AssertionError("condition not met in time")
