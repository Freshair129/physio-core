"""Signed receptor activation for a catalog trigger.

The other golden-conversation tests read emotion labels from a separate psychological
layer that is not part of this package; see NOTES.md.
"""
import contextlib
import io
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.bus import LocalBus
from physio_core.physio_core import PhysioCore

CONFIG = str(ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml")
T0 = datetime(2026, 12, 7, 14, 0, 0)


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def _body():
    tmp = Path(tempfile.mkdtemp())
    physio = _quiet(PhysioCore, config_path=CONFIG, bus=LocalBus(), base_path=tmp)
    _quiet(physio.step_turn, [{}], {"active": 0.5}, 0, now=T0)
    return physio


def test_a_lowered_signal_reads_as_negative_activation():
    physio = _body()
    out = _quiet(physio.step_turn, [{"defeat_loss": 0.7}], {"active": 0.5}, 15.0, now=T0 + timedelta(seconds=15))
    act = physio.compute_receptor_activation(out["signals"])
    assert act["ESC_N02_DOPAMINE"] < -0.05 and act["ESC_N04_ENDORPHIN"] < -0.05
