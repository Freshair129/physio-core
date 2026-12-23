"""Log helpers used by PhysioCore."""

import logging

logger = logging.getLogger("physio_core")


def warn(msg: str) -> None:
    """Report a problem the engine worked around. Python shows warnings on stderr even
    when the application has not configured logging."""
    logger.warning(msg)


def info(msg: str) -> None:
    """Report routine progress (startup, resumed state, bus signals) on the
    ``physio_core`` logger at INFO level. Silent unless the application enables it."""
    logger.info(msg)
