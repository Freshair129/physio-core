"""Console output helper used by PhysioCore."""

import logging
import sys

logger = logging.getLogger("physio_core")


def safe_print(msg: str = "") -> None:
    """Print ``msg``; on a console that cannot encode it, replace the characters it
    cannot show instead of raising (some messages contain emoji)."""
    try:
        print(msg)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(str(msg).encode(encoding, errors="replace").decode(encoding))


def info(msg: str) -> None:
    """Report routine progress (startup, resumed state, bus signals) on the
    ``physio_core`` logger at INFO level. Silent unless the application enables it."""
    logger.info(msg)
