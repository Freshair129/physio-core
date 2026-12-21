"""Minimal in-process publish/subscribe bus and the channel names PhysioCore uses.

PhysioCore only needs two things from a bus: ``subscribe(channel, callback)`` and
``publish(channel, payload)``. Any object with those two methods works (both also
receive an optional ``system_id`` keyword naming the caller). ``LocalBus`` is a small
implementation for standalone use and for the tests.
"""

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

# Channel PhysioCore listens on for stimuli and publishes its state to.
BUS_PHYSICAL = "bus:physical"
# Identifier PhysioCore passes as ``system_id`` when it subscribes and publishes.
SYSTEM_PHYSIO = "PhysioCore"


class LocalBus:
    """Synchronous pub/sub: ``publish`` calls every subscriber of the channel in order.

    With ``strict=True`` (the default) an exception raised by a subscriber propagates
    to the publisher. With ``strict=False`` it is recorded in ``errors`` and the other
    subscribers still run.
    """

    def __init__(self, strict: bool = True):
        self.strict = strict
        self.channels: Dict[str, List[Callable[[Dict[str, Any]], None]]] = {}
        self.errors: List[Dict[str, Any]] = []

    def subscribe(self, channel: str, callback: Callable[[Dict[str, Any]], None],
                  system_id: Optional[str] = None) -> None:
        self.channels.setdefault(channel, []).append(callback)

    def publish(self, channel: str, payload: Dict[str, Any],
                system_id: Optional[str] = None) -> None:
        payload["__metadata__"] = {
            "timestamp": datetime.now().isoformat(),
            "channel": channel,
            "publisher": system_id,
        }
        for callback in list(self.channels.get(channel, [])):
            try:
                callback(payload)
            except Exception as exc:
                if self.strict:
                    raise
                self.errors.append({
                    "channel": channel,
                    "subscriber": getattr(callback, "__qualname__", repr(callback)),
                    "error": f"{type(exc).__name__}: {exc}",
                })
