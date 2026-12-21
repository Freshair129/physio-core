"""Recover-then-event time model (review P1-A, golden tests).

Before: a turn's stimulus was applied across the whole elapsed gap, so the same event
after 1 s and after 1 h gave different bodies, gaps beyond 3600 s were truncated, and
the event was back-dated to the start of the gap.
"""
import contextlib
import io
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.physio_core import PhysioCore

CONFIG = str(ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml")
ADR = "ESC_H01_ADRENALINE"


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def _body():
    physio = _quiet(PhysioCore, config_path=CONFIG, base_path=Path(tempfile.mkdtemp()))
    physio.circadian.step = lambda zeitgebers, now: {}
    _quiet(physio.step_turn, [{}], {"active": 0.5}, 0.0)
    return physio


def _adr(physio):
    return physio.blood.get_concentrations()[ADR]


def test_same_event_gives_same_body_after_any_gap():
    levels = []
    for gap in (1, 15, 300, 3600, 86400):
        physio = _body()
        _quiet(physio.step_turn, [{"acute_threat": 0.9}], {"active": 0.5}, gap)
        levels.append(_adr(physio))
    assert max(levels) - min(levels) < 0.02 * max(levels)
    assert min(levels) > 15.0


def test_adrenaline_excess_halves_in_minutes_whether_sampled_once_or_often():
    once, often = _body(), _body()
    for b in (once, often):
        _quiet(b.step_turn, [{"acute_threat": 0.9}], {"active": 0.5}, 1.0)
    rest = 10.0
    peak = _adr(once) - rest
    # 12 turns of (15 s gap + 5 s reaction window) = 240 s of elapsed time.
    _quiet(once.step_turn, [{}], {"active": 0.5}, 235.0)
    for _ in range(12):
        _quiet(often.step_turn, [{}], {"active": 0.5}, 15.0)
    assert _adr(once) - rest < 0.6 * peak
    assert _adr(once) == pytest.approx(_adr(often), abs=0.4)


def test_long_gap_is_not_truncated_and_glands_refill():
    physio = _body()
    _quiet(physio.step_turn, [{"acute_threat": 1.0}], {"active": 0.5}, 1.0)
    inv = lambda: physio.endocrine.get_gland_state(ADR)["inventory"]
    drained = inv()
    _quiet(physio.step_turn, [{}], {"active": 0.5}, 86400.0)
    assert inv() > drained
    assert inv() == pytest.approx(physio.endocrine.glands[ADR].inventory_max, rel=0.02)
    assert _adr(physio) == pytest.approx(10.0, abs=0.3)


def test_first_turn_does_not_smear_the_event_over_a_default_gap():
    physio = _quiet(PhysioCore, config_path=CONFIG, base_path=Path(tempfile.mkdtemp()))
    physio.circadian.step = lambda zeitgebers, now: {}
    assert physio._elapsed_since_last_tick() == 0.0
    assert physio._elapsed_since_last_tick() < 5.0


def test_other_callers_own_their_time():
    physio = _body()
    before = physio._last_tick_at
    _quiet(physio.step, [{}], {"active": 0.5}, 1.0)
    assert physio._last_tick_at is not None and physio._last_tick_at >= (before or datetime.min)
