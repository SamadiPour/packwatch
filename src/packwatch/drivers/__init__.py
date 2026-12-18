"""BMS drivers. Add a family by subclassing BmsDriver and registering it in DRIVERS."""

from .base import BmsDriver
from .jbd import JbdDriver

DRIVERS: dict[str, type[BmsDriver]] = {"jbd": JbdDriver}

__all__ = ["DRIVERS", "BmsDriver", "JbdDriver"]
