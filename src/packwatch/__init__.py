"""packwatch: local, read-only logger for JBD battery management systems."""

__version__ = "0.1.0"

from .model import DeviceInfo, Event, ProtectionCounters, Severity, Snapshot

__all__ = ["DeviceInfo", "Event", "ProtectionCounters", "Severity", "Snapshot", "__version__"]
