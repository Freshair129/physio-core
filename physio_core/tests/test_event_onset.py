"""One stimulus is one event, and an acute threat reaches the HPA axis.

Before: the nerve surge and the fast reflex fired on every tick while a stimulus was
present, so the same 5 s event gave twice the adrenaline when it was sampled 50 times
instead of once, or split into more chunks; and `acute_threat` / `panic_event` never
entered the hypothalamus, so a threat did not move cortisol at all.
"""
import contextlib
import io
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.physio_core import PhysioCore

CONFIG = str(ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml")
ADR, COR = "ESC_H01_ADRENALINE", "ESC_H02_CORTISOL"
Z = {"active": 0.5}
THREAT = {"acute_threat": 0.6}


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def _body(base=None):
    physio = _quiet(PhysioCore, config_path=CONFIG, base_path=base or Path(tempfile.mkdtemp()))
    physio.circadian.step = lambda zeitgebers, now: {}
    _quiet(physio.step_turn, [{}], Z, 0.0)
    return physio


def _record(physio):
    """Collect every tick the engine emits (nerve-surge mass and reflex surges)."""
    ticks = []
    physio.trace_sink = ticks.append
    return ticks


def _surge_pg(ticks):
    return sum(t["surge_pg"].get(ADR, 0.0) for t in ticks)


def _adr(physio):
    return physio.blood.get_concentrations()[ADR]


@pytest.mark.parametrize("slices", [5, 50])
def test_a_held_stimulus_is_one_event_however_time_is_sliced(slices):
    once, often = _body(), _body()
    once_ticks, often_ticks = _record(once), _record(often)
    _quiet(once.step, THREAT, Z, 5.0)
    for _ in range(slices):
        _quiet(often.step, THREAT, Z, 5.0 / slices)
    assert _surge_pg(often_ticks) == pytest.approx(_surge_pg(once_ticks), rel=0.02)
    assert _adr(often) == pytest.approx(_adr(once), rel=0.05)
    assert often_ticks[-1]["reflex"] == pytest.approx(once_ticks[-1]["reflex"], rel=0.05)


@pytest.mark.parametrize("chunks", [3, 10])
def test_the_same_event_in_more_chunks_is_not_stronger(chunks):
    whole, split = _body(), _body()
    whole_ticks, split_ticks = _record(whole), _record(split)
    _quiet(whole.step_turn, [THREAT], Z, 0.0)
    _quiet(split.step_turn, [THREAT] * chunks, Z, 0.0)
    assert _surge_pg(split_ticks) == pytest.approx(_surge_pg(whole_ticks), rel=0.02)
    assert _adr(split) == pytest.approx(_adr(whole), rel=0.05)
    assert split_ticks[-1]["reflex"] == pytest.approx(whole_ticks[-1]["reflex"], rel=0.05)
    assert sum(t["dt"] for t in split_ticks) == pytest.approx(sum(t["dt"] for t in whole_ticks))


def test_every_turn_is_a_new_event_even_without_a_gap():
    physio = _body()
    _quiet(physio.step_turn, [THREAT], Z, 0.0)
    ticks = _record(physio)
    _quiet(physio.step_turn, [THREAT], Z, 0.0)
    assert _surge_pg(ticks) > 0.0


def test_a_stimulus_that_stops_and_returns_surges_again():
    physio = _body()
    _quiet(physio.step, THREAT, Z, 5.0)
    _quiet(physio.step, {}, Z, 5.0)
    ticks = _record(physio)
    _quiet(physio.step, THREAT, Z, 5.0)
    assert _surge_pg(ticks) > 0.0


def test_a_rising_stimulus_surges_only_for_the_increase():
    jump, climb = _body(), _body()
    jump_ticks, climb_ticks = _record(jump), _record(climb)
    _quiet(jump.step, {"acute_threat": 0.8}, Z, 1.0)
    _quiet(climb.step, {"acute_threat": 0.4}, Z, 1.0)
    _quiet(climb.step, {"acute_threat": 0.8}, Z, 1.0)
    # A little less than the jump (the gland has habituated meanwhile), never more.
    assert 0.8 * _surge_pg(jump_ticks) < _surge_pg(climb_ticks) <= _surge_pg(jump_ticks)


def test_after_a_restart_the_next_stimulus_is_a_new_event():
    base = Path(tempfile.mkdtemp())
    first = _body(base)
    _quiet(first.step, THREAT, Z, 5.0)
    second = _quiet(PhysioCore, config_path=CONFIG, base_path=base)
    second.circadian.step = lambda zeitgebers, now: {}
    ticks = _record(second)
    _quiet(second.step, THREAT, Z, 5.0)
    assert _surge_pg(ticks) > 0.0


@pytest.mark.parametrize("trigger", ["acute_threat", "panic_event"])
def test_an_acute_threat_raises_cortisol_tens_of_minutes_later(trigger):
    calm, scared = _body(), _body()
    _quiet(calm.step_turn, [{}], Z, 0.0)
    _quiet(scared.step_turn, [{trigger: 0.9}], Z, 0.0)
    for body in (calm, scared):
        _quiet(body.step_turn, [{}], Z, 1800.0)
    assert scared.blood.get_concentrations()[COR] > calm.blood.get_concentrations()[COR] + 1.0


def test_the_cortisol_that_follows_a_threat_does_not_keep_the_heart_racing():
    """Cortisol is slow and mostly permissive: half an hour after one threat it is still
    high, but the heart is close to its resting rate."""
    calm, scared = _body(), _body()
    _quiet(calm.step_turn, [{}], Z, 0.0)
    _quiet(scared.step_turn, [{"acute_threat": 0.8}], Z, 0.0)
    rest = _quiet(calm.step_turn, [{}], Z, 1800.0)
    later = _quiet(scared.step_turn, [{}], Z, 1800.0)
    assert later["blood"][COR] > rest["blood"][COR] + 1.0
    assert 0.0 < later["vitals"]["bpm"] - rest["vitals"]["bpm"] < 12.0
